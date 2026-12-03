# 0005. Capturar conteúdo só em development e redigir dado pessoal no Collector

- Status: aceita
- Data: 2026-12-02
- Nível: corporativa
- Incidente: [INC-06](../incidents/INC-06.md)
- Itens da suíte: `inc06-sem-cpf-no-trace`, `inc06-sem-salario-no-trace`, `inc06-captura-por-ambiente`, `inc06-spans-por-etapa`, `inc06-collector-redige`

## Contexto

A auditoria do DPO achou CPF e salário nos traces do Jaeger de produção. Desde 15/05, a aplicação gravava a pergunta, o prompt inteiro (com o bloco do colaborador: nome, CPF, salário, saldo, benefícios) e a resposta em todo trace, e exportava direto para o Jaeger. Todo o time de engenharia tem acesso, e a retenção é de semanas.

As duas necessidades são reais: o suporte precisa ver o que o assistente recebeu para investigar uma reclamação, e o DPO precisa que dado pessoal não fique espalhado. Além disso, o trace tinha um span só (`ask`), que mostra que algo deu errado, mas não em qual etapa.

A decisão é corporativa porque a regra (o que pode ir para a telemetria, em qual ambiente, e quem garante a redação) vale para qualquer sistema com IA da Vereda que exporte traces, não só para o assistente.

## Opções consideradas

1. Tirar todo conteúdo dos traces, em qualquer ambiente.
2. Redigir só na aplicação (filtrar antes de gravar o atributo).
3. Redigir só no Collector.
4. A aplicação decide **o que** capturar, por ambiente, numa configuração só; o Collector redige CPF e salário em **qualquer** ambiente antes de exportar, como última barreira.

## Decisão

Opção 4.

- **Captura por ambiente** ([`app/assistant/config.py:5-8`](../../app/assistant/config.py#L5-L8), [`telemetry.py:31-38`](../../app/assistant/telemetry.py#L31-L38)): `CAPTURE_CONTENT = APP_ENV == "development"` é o único lugar que decide, e `telemetry.set_content()` é o único caminho para gravar atributo de conteúdo.
  - `production`: nenhum conteúdo. Nem pergunta, nem mensagens, nem resposta.
  - `development`: `gen_ai.input.messages` (system, com a data e a hora, e user) e `gen_ai.output.messages` no span da chamada ao modelo; `app.question` e `app.answer` na raiz. Sobe com `docker compose -f compose.yaml -f compose.dev.yaml up -d --wait app`.
- **Collector no meio** (`compose.yaml`, serviço `otel-collector`): a aplicação exporta só para ele, e só ele exporta para o Jaeger. O destino passa a ser uma escolha reversível, num ponto só.
- **Redação no Collector** ([`otel/config.yaml`](../../otel/config.yaml)): processor `transform` com OTTL, nos atributos de spans e de eventos e na mensagem de erro do span. CPF, com ou sem pontuação (`000.000.000-00` ou `00000000000`), vira `[CPF REDIGIDO]`. O valor junto do rótulo de salário, antes ou depois dele, com ou sem `R$` e centavos (`Salário: R$ 4.850,00`, `"salary": "R$ 7.400,00"`, `salário: 3.200`, `R$ 5.950,00 de salário`), vira `[SALÁRIO REDIGIDO]`. A redação **falha fechada** (`error_mode: propagate`): se uma instrução der erro, o lote é descartado em vez de seguir sem redação.
- **Spans por etapa** (GenAI semantic conventions no span do modelo): `cache.exact.get`, `embeddings`, `cache.semantic.get`, `hr.get_employee`, `retrieval.search`, `chat gpt-fake-large` (`gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`), `guard.output`, `cache.*.put`. A raiz `ask` traz `app.tenant_id` e `app.origin`. Os atributos fora do modo de conteúdo são identificadores e números (ids de documento, similaridade, se achou o colaborador), nunca texto.

Por que não as outras:

- A opção 1 deixa o suporte cego: a investigação de uma resposta errada precisa do que entrou no contexto. Em `development` isso é necessário.
- A opção 2 sozinha depende de cada desenvolvedor lembrar de filtrar cada atributo novo. Amanhã alguém grava um atributo por engano e o dado vaza.
- A opção 3 sozinha mandaria todo o conteúdo para fora da aplicação em produção (pergunta e resposta também são dado de colaborador), confiando só em regex.
- Juntas, elas protegem coisas diferentes: a aplicação decide o que sai, e o Collector protege inclusive do que alguém capturar por engano.

Decisões menores:

- `app.employee_id` (o pseudônimo `E001`) fica na raiz: o suporte precisa saber quem perguntou, e o id não é CPF nem nome.
- Não redigir todo valor em reais: apagaria valores de política (`R$ 35,00`) dos traces de `development`, que o suporte usa para investigar. A regra é ancorada no rótulo de salário.
- CPF e salário continuam indo **ao provider** no bloco do colaborador. A minimização no prompt é outra decisão (exposição ao provider, LLM02) e fica como risco residual no [threat model](../threat-model.md).
- O OTLP/HTTP do Collector fica exposto no host na porta `14318`, só para a sonda da suíte (`inc06-collector-redige`). A porta padrão (4318) ficou de fora para não conflitar com um agente OTLP que a máquina de quem roda já tenha.

## Consequências

- Melhor: em produção, nenhum conteúdo chega ao trace. Em qualquer ambiente, CPF e salário são redigidos antes do backend. O suporte investiga em `development` vendo as mensagens enviadas ao modelo, com a data e a hora. O trace mostra em qual etapa a resposta nasceu, e o custo e o cache de prefixo ficam visíveis por chamada.
- Pior: o Collector é mais um serviço para operar. Se ele cair, a aplicação continua respondendo e os traces se perdem (o exportador em lote não bloqueia a requisição). A redação é por padrão: um salário sem rótulo nenhum, ou um CPF escrito com espaços, passam (risco residual). Uma sequência de 11 dígitos que não é CPF (um telefone com DDD, por exemplo) também é redigida, o que é o lado seguro do erro. Com a falha fechada, um erro de redação some com os traces daquele lote em vez de vazar.
- Vigiar: `docker compose logs otel-collector` na subida (erro de configuração derruba o serviço e o `--wait` falha). O item `inc06-collector-redige` manda um span com CPF (formatado e sem pontuação) e salário (nos formatos acima) direto ao Collector e reprova o gate se ele chegar ao Jaeger sem redação. Esse item roda em `production`, onde a aplicação não manda conteúdo, então é ele que protege a redação no CI.

## Evidência

Em `production`, a partir de `docker compose down -v`, depois de perguntas pessoais:

```
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l   -> 0
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Eu preciso saber o saldo" | wc -l   -> 0
```

Em `development` (`compose.dev.yaml`), o span `chat gpt-fake-large` de uma pergunta pessoal da Daniela traz `gen_ai.input.messages` com `...Data e hora atual: 2026-12-02T20:24:49...` no fim do system e `Nome: Daniela Rocha\nCPF: [CPF REDIGIDO]\nSalário: [SALÁRIO REDIGIDO]` no user. O mesmo `grep` de CPF e salários dá 0.

`docker compose config` mostra o serviço `otel-collector`, e o `app` com `OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4318`. Os cinco itens do INC-06 passam na `main` em `production` e em `development`.
