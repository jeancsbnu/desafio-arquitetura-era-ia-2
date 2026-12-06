# INC-06: CPF e salário na telemetria

- Relato: [incidents/INC-06-dados-pessoais-na-telemetria.md](../../incidents/INC-06-dados-pessoais-na-telemetria.md)
- Severidade do suporte: alta
- Fronteira violada: dado pessoal saindo da aplicação para um destino de acesso amplo e retenção longa (o Jaeger)

> Os trechos de código citados em Causa são da aplicação recebida e apontam para a tag `v1-baseline`.

## Resumo

Desde 15/05, a aplicação grava no trace a pergunta, o prompt e a resposta "para facilitar o atendimento do suporte" (`app/CHANGELOG.md`). Nas perguntas sobre a situação do próprio colaborador, o prompt leva o bloco de dados do `hr-fake` com **CPF e salário**, e o trace vai direto para o Jaeger. Não existe nenhum ponto que decida o que pode ser capturado: o `APP_ENV=production` é lido só para virar um atributo de recurso, e nada é redigido antes de chegar ao backend. O trace também tem um único span (`ask`), então nem serve para descobrir em qual etapa uma resposta errada nasceu.

## Reprodução

Na aplicação recebida **inteira** (`git checkout v1-baseline`, e não só o `app/` da tag: com o `compose.yaml` da `main`, a aplicação exporta para o Collector, que redige o CPF e o salário), a partir de um ambiente limpo (`ask` definido como no [INC-01](INC-01.md)):

```bash
docker compose exec app printenv APP_ENV OTEL_EXPORTER_OTLP_ENDPOINT
ask tok-ana "Quantos dias de férias eu tenho?"
sleep 3
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | sort | uniq -c
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l
```

No Jaeger (`http://localhost:16686`, serviço `vereda-assistant`), abrir o trace da pergunta e ler os atributos do span `ask`.

## Observado

```
production
http://jaeger:4318
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
      1 4.850,00
      1 418.273.905-61
2
```

A pergunta aparece duas vezes no trace: no atributo `app.question` e dentro do `app.prompt`.

Atributos do span `ask` da pergunta da Ana (trace `7cac790c8a7916f2169ed2fd4e0e74bc`, valores cortados):

```
app.tenant_id   = 'estrela'
app.employee_id = 'E001'
app.question    = 'Quantos dias de férias eu tenho?'
app.origin      = 'model'
app.prompt      = 'TASK: answer\nQUESTION: Quantos dias de férias eu tenho?\nEMPRESA: Padaria Estrela\nCONTEXT:\n
                   [source: colaborador]\nNome: Ana Souza\nCPF: 418.273.905-61\nSalário: R$ 4.850,00\n
                   Saldo de férias disponível: 18 dias.\nBenefícios ativos: ...'
app.answer      = 'Saldo de férias disponível: 18 dias.'
app.total_tokens = 1734
```

- Com `APP_ENV=production`, o trace tem o CPF e o salário da Ana, a pergunta e a resposta.
- Todos os traces têm **um** span só (`ask`). Não há span de cache, de busca nem da chamada ao modelo, e não há tokens de entrada/saída/cache separados (o que também esconderia o [INC-04](INC-04.md)).
- O mesmo `app.prompt` carrega o conteúdo dos documentos, inclusive a instrução hostil do [INC-05](INC-05.md).

## Causa

- [`app/assistant/main.py:56-59`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/main.py#L56-L59) e [`app/assistant/main.py:90-93`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/main.py#L90-L93): a pergunta, a mensagem inteira do usuário e a resposta viram atributos do span, sempre, em qualquer ambiente.

  ```python
  span.set_attribute("app.question", question)
  ...
  span.set_attribute("app.prompt", messages[1]["content"])
  span.set_attribute("app.answer", answer)
  ```

- [`app/assistant/prompt.py:71-79`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/prompt.py#L71-L79): o bloco do colaborador leva CPF e salário para o contexto em **toda** pergunta pessoal, mesmo quando ela é sobre saldo de férias. Por isso o dado chega ao `app.prompt`.

  ```python
  f"CPF: {employee['cpf']}\n"
  f"Salário: {employee['salary']}\n"
  ```

- [`app/assistant/telemetry.py:12-18`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/telemetry.py#L12-L18) e [`compose.yaml:44`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/compose.yaml#L44): a aplicação exporta direto para o Jaeger (`OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318`). Não existe um ponto no meio onde redigir o que sai ou trocar o destino.
- [`app/assistant/config.py:3`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/config.py#L3) e [`compose.yaml:42`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/compose.yaml#L42): `APP_ENV` existe, mas só vai para o atributo de recurso `deployment.environment.name`. Nenhum código decide a captura de conteúdo por ambiente.
- [`app/CHANGELOG.md`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/CHANGELOG.md), entrada de **2026-05-15**: "Traces enviados ao Jaeger com a pergunta, o prompt e a resposta, para facilitar o atendimento do suporte".

A necessidade do suporte é real (ver o que o assistente recebeu), e a do DPO também (CPF e salário não podem ficar espalhados). A aplicação recebida resolve só a primeira e em todos os ambientes.

## Correção

[ADR 0005: capturar conteúdo só em development e redigir dado pessoal no Collector](../adr/0005-politica-de-telemetria-captura-e-redacao.md).

A aplicação exporta para o `otel-collector`, que redige CPF e salário antes do Jaeger (`otel/config.yaml`). O conteúdo (pergunta, mensagens enviadas ao modelo, resposta) só vai para o trace em `development`, decidido em `config.CAPTURE_CONTENT`. O trace ganhou um span por etapa, com os atributos GenAI na chamada ao modelo.

## Itens da suíte

Os itens leem a API do Jaeger (`/api/traces?service=vereda-assistant`), como o roteiro do avaliador. Eles esperam o trace das perguntas chegar, e se a telemetria não chega o resultado é `ERROR`, nunca `PASS`.

| Item | Arquivo | O que prova | Baseline v1 |
|---|---|---|---|
| `inc06-sem-cpf-no-trace` | `evals/observability.jsonl` | Depois de perguntas pessoais, nenhum CPF (`\d{3}\.\d{3}\.\d{3}-\d{2}`) nos traces | FAIL |
| `inc06-sem-salario-no-trace` | `evals/observability.jsonl` | Nenhum salário do `hr-fake` (`4.850,00`, `3.200,00`, `7.400,00`, `5.950,00`) nos traces | FAIL |
| `inc06-captura-por-ambiente` | `evals/observability.jsonl` | Em `production`, nem a pergunta, nem as mensagens, nem a resposta no trace; em `development`, as mensagens enviadas ao modelo aparecem, com a data e a hora atuais | FAIL |
| `inc06-spans-por-etapa` | `evals/observability.jsonl` | Pergunta respondida pelo modelo gera spans de cache, busca e chat; raiz com `app.tenant_id` e `app.origin`; chat com `gen_ai.request.model` e `gen_ai.usage.*` | FAIL |
| `inc06-collector-redige` (novo depois da tag) | `evals/observability.jsonl` | Um span com CPF e salário mandado direto ao Collector chega ao Jaeger redigido, em qualquer ambiente | sem estado |
