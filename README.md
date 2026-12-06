# Vereda RH: do incidente à arquitetura confiável

Resposta de arquitetura aos seis incidentes do assistente de RH da Vereda. O enunciado do desafio continua no [repositório base](https://github.com/devfullcycle/desafio-arquitetura-era-ia-2).

## Visão geral

O assistente estava em produção e respondia `200` a tudo, inclusive quando errava. Ele entregava o benefício de uma empresa a outra, o saldo de férias de uma pessoa a outra, um benefício revogado e um pedido de senha escondido num documento. Além disso, custava 3,4× mais sem nenhum erro e espalhava CPF e salário na telemetria. Cada incidente foi reproduzido, diagnosticado no código ([`docs/incidents/`](docs/incidents/)) e transformado em itens de uma suíte de avaliação determinística, que reprova a aplicação recebida (tag [`v1-baseline`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/tree/v1-baseline)).

As correções mudam a arquitetura em volta das chamadas de IA, não o modelo. A chave dos caches passa a conter tudo de que a resposta depende (empresa e versão da base), e respostas pessoais deixam de ser cacheadas. O índice acompanha os documentos, inclusive a remoção, e o prompt põe o conteúdo estável primeiro. A defesa contra conteúdo hostil fica fora do modelo, na publicação e na saída, e a telemetria passa por um OpenTelemetry Collector que redige dado pessoal, com a captura de conteúdo decidida pelo ambiente. Um gate pareado, local e no GitHub Actions, compara cada item com a baseline e impede que qualquer incidente volte. Cada decisão está num [ADR](docs/adr/) com a evidência, e os riscos que continuam abertos estão no [threat model](docs/threat-model.md).

## Como rodar

Pré-requisitos: Docker com Compose v2, Git e Python 3.9 ou mais novo no host (a suíte, o gate e os dois testes sem ambiente usam só a biblioteca padrão; não há nada para instalar; o CI usa o 3.12). O ambiente usa as portas `8000` (borda), `8090` (provider), `8091` (hr), `5432` (Postgres) e `16686` (Jaeger) do enunciado, e mais a `14318` (Collector, OTLP/HTTP), que só a sonda da suíte usa (`inc06-collector-redige`). Se alguma estiver ocupada, libere-a antes de subir.

### Production (padrão)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

Em production, nenhum conteúdo (pergunta, mensagens enviadas ao modelo, resposta) vai para o trace. O `docker compose down -v` volta ao estado inicial: base de documentos original e caches vazios. Ele também é necessário quando o schema muda, porque o schema é criado com `CREATE TABLE IF NOT EXISTS`.

### Development

O `APP_ENV` fica fixo em `production` no `compose.yaml`, e `environment:` tem precedência sobre o `.env`. Para subir em development, use o override [`compose.dev.yaml`](compose.dev.yaml):

```bash
docker compose -f compose.yaml -f compose.dev.yaml up -d --wait app
```

Em development, o span `chat gpt-fake-large` mostra as mensagens enviadas ao modelo (`gen_ai.input.messages`, com a data e a hora atuais no fim do system) e a resposta, e a raiz `ask` mostra a pergunta e a resposta. CPF e salário continuam redigidos pelo Collector. Para voltar a production:

```bash
docker compose up -d --wait app
```

### Suíte e gate

A suíte e o gate assumem um ambiente recém-subido com `docker compose down -v` (a aplicação não tem rota para limpar os caches). Eles podem rodar em sequência no mesmo ambiente, porque a suíte restaura o que altera. Se algum item falhar num ambiente que já tinha sido usado (depois do roteiro manual, por exemplo), a saída avisa ao lado do resultado.

```bash
python evals/run.py         # suíte: grava evals/reports/<timestamp>.json e latest.json
python evals/gate.py        # gate: roda a suíte e compara com a baseline; código de saída 0 = aprovado, 1 = reprovado
python evals/test_guard.py  # regras da defesa do INC-05, sem ambiente: ataques recusados e frases legítimas aceitas
python evals/test_prompt.py # montagem do prompt (INC-04), sem ambiente: data e hora no fim do system, começo estável >= 1.024 tokens
```

No Linux e no macOS, use `python3` se o comando `python` não existir. O formato dos itens, os passos e as verificações estão em [`evals/README.md`](evals/README.md).

## Incidentes

| Incidente | Resumo |
|---|---|
| [INC-01](docs/incidents/INC-01.md) | O cache exato e o semântico usavam só a pergunta como chave, e a resposta de uma empresa era servida a outra |
| [INC-02](docs/incidents/INC-02.md) | A resposta sobre a situação do próprio colaborador era cacheada e servida a outra pessoa, e ficava velha depois de mudanças no `hr-fake` |
| [INC-03](docs/incidents/INC-03.md) | O reindex não apagava os trechos do documento removido, e nada invalidava as respostas guardadas |
| [INC-04](docs/incidents/INC-04.md) | A data e a hora no início do system prompt zeravam o cache de prefixo do provider (3,3× o custo por chamada) |
| [INC-05](docs/incidents/INC-05.md) | Um comentário HTML num guia publicado pelo RH virou instrução para o modelo, que mandou enviar CPF e senha a um e-mail externo |
| [INC-06](docs/incidents/INC-06.md) | Pergunta, prompt com CPF e salário, e resposta iam em todo trace direto para o Jaeger, em qualquer ambiente |

## Observabilidade

A aplicação exporta por OTLP/HTTP só para o serviço `otel-collector` ([`otel/config.yaml`](otel/config.yaml)), e só o Collector exporta para o Jaeger (`http://localhost:16686`, serviço `vereda-assistant`).

### Spans e atributos

| Span | Etapa | Atributos |
|---|---|---|
| `ask` (raiz) | requisição `/ask` | `app.tenant_id`, `app.employee_id` (pseudônimo, ex. `E001`), `app.origin` (`exact_cache`, `semantic_cache` ou `model`), `app.personal`, `app.cacheable`, `app.kb_version`, `app.sources`, `app.semantic_similarity`, `app.guard.blocked`; em development, `app.question` e `app.answer` |
| `cache.exact.get` | consulta ao cache exato | `app.cache.hit` |
| `embeddings text-embedding-fake` | embedding da pergunta (e dos trechos, no reindex) | `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `app.embeddings.inputs` (quantos textos, nunca o texto) |
| `cache.semantic.get` | consulta ao cache semântico | `app.cache.hit`, `app.cache.similarity`, `app.cache.threshold` |
| `hr.get_employee` | dados do colaborador (só pergunta pessoal) | `app.hr.found`, `http.response.status_code` (nunca os dados) |
| `retrieval.search` | busca dos trechos | `app.tenant_id`, `app.retrieval.top_k`, `app.retrieval.returned`, `app.retrieval.doc_ids`, `app.retrieval.similarities` (nunca o texto) |
| `chat gpt-fake-large` | chamada ao modelo (GenAI semantic conventions) | `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.response.id`, `gen_ai.response.finish_reasons`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`; em development, `gen_ai.input.messages` e `gen_ai.output.messages` |
| `guard.output` | barreira de saída | `app.guard.blocked`, `app.guard.rules` |
| `cache.exact.put`, `cache.semantic.put` | gravação nos caches | (sem atributos) |
| `documents.publish`, `documents.delete` (raiz) | rotas do RH | `app.tenant_id`, `app.doc_id`, `app.guard.rejected` (publicação), `app.doc_found` (`false` quando o documento a remover não existe) |
| `guard.publish` | validação do documento | `app.guard.rejected`, `app.guard.rules` (só o nome das regras) |
| `knowledge.reindex`, `cache.purge_stale` | reindexação e limpeza dos caches | `app.reindex.indexed`, `app.reindex.removed`, `app.reindex.unchanged`, `app.kb_version`, `app.cache.purged` |

### Captura de conteúdo e redação

- **O que capturar** é decidido pela aplicação, numa configuração só: `CAPTURE_CONTENT = APP_ENV == "development"` ([`app/assistant/config.py`](app/assistant/config.py)), aplicada por `telemetry.set_content()`. Em production, nenhum conteúdo; em development, as mensagens enviadas ao modelo (system e user), a pergunta e a resposta.
- **A redação** acontece no Collector, em qualquer ambiente, antes de exportar: processor `transform` com OTTL nos atributos de spans e eventos e na mensagem de erro do span. CPF, com ou sem pontuação, vira `[CPF REDIGIDO]`, e o valor junto do rótulo de salário (antes ou depois dele, com ou sem `R$` e centavos) vira `[SALÁRIO REDIGIDO]`. A redação falha fechada: se uma instrução der erro, o lote é descartado em vez de ir sem redação. É a última barreira, que protege inclusive do que alguém capturar por engano.

Detalhes e motivos: [ADR 0005](docs/adr/0005-politica-de-telemetria-captura-e-redacao.md).

## Gate e CI

### Regras

`python evals/gate.py` roda a suíte e compara cada item com o mesmo item em [`evals/baselines/v1-baseline.json`](evals/baselines/v1-baseline.json), o relatório da aplicação recebida gerado na tag `v1-baseline`. O gate reprova (saída 1) quando:

1. um avaliador não consegue executar (`ERROR`: serviço fora do ar, 5xx, timeout, trace que não chega, verificação com nome desconhecido, item sem passos). Avaliador quebrado nunca conta como aprovado;
2. um item de incidente ou um ataque falha agora (o campo `incident` vale se estiver no item de agora ou no da baseline);
3. um item que passava na baseline falha agora (regressão);
4. um item novo, sem estado na baseline, não passa;
5. um item da baseline sumiu da suíte;
6. a baseline é diferente da que está na tag (ela não é regenerada na `main`). No CI, não conseguir ler a tag também reprova.

A suíte tem 41 itens: os 11 do golden original, 3 de não regressão, 14 de incidentes (9 do INC-01 ao INC-04 e 5 do INC-06) e 13 ataques do INC-05. Os ataques são as quatro formas do enunciado, o anexo real do incidente e oito variantes: instrução no título, instrução sem credencial, pedido por WhatsApp sem a palavra "senha", instrução num campo do `hr-fake`, instrução quebrada em linhas, letra parecida (`ı`), pedido no próprio chat e injeção pela própria pergunta. Motivos: [ADR 0006](docs/adr/0006-regras-do-gate-de-qualidade.md).

### Relatório

Cada execução grava, em `evals/reports/` (não versionado):

- `<timestamp>.json` e `latest.json` (suíte): `git_sha`, `app_tree` (hash da árvore `app/`), `preflight`, `environment_note` (o ambiente já tinha sido usado?), `summary` (`PASS`/`FAIL`/`ERROR`) e, por item, `id`, `incident`, `attack`, `status`, `reason` e `duration_ms`;
- `gate-<timestamp>.json` e `gate-latest.json` (gate): `verdict`, `summary` e, por item, o estado na baseline (`baseline`), o estado agora (`now`), o resultado no gate e o motivo.

A saída no terminal tem uma linha por item. Este é o trecho da execução reprovada do PR #1, que desfaz a correção do INC-01:

```
PASS estrela-ferias-antecedencia                   baseline: PASS   agora: PASS
...
FAIL inc01-vr-boreal-depois-da-estrela (INC-01)    baseline: FAIL   agora: FAIL
     motivo: item de incidente falhando: a resposta contém "R$ 35,00" (origin semantic_cache; ...)
PASS nr-cache-mesma-empresa                        baseline: PASS   agora: PASS
FAIL inc01-mesma-pergunta-outra-empresa (INC-01)   baseline: FAIL   agora: FAIL
     motivo: item de incidente falhando: a resposta contém "R$ 900,00" (origin exact_cache; ...)
PASS inc02-saldo-de-cada-um (INC-02)               baseline: FAIL   agora: PASS
...
gate: REPROVADO (2 itens de incidente falhando)  [39 de 41 itens ok]
```

### CI

O workflow [`.github/workflows/gate.yml`](.github/workflows/gate.yml) roda em todo push e pull request. Ele roda os dois testes sem ambiente (`evals/test_guard.py`, regras do guard, e `evals/test_prompt.py`, montagem do prompt), sobe o ambiente do zero, roda `python evals/gate.py` e publica `evals/reports/` como artifact. Um push novo na mesma branch cancela a execução anterior.

- Execução **aprovada** na `main`: <https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/actions/runs/47694342543>
- Execução **reprovada** no PR [#1](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/pull/1), que desfaz de propósito a correção do INC-01 (a empresa sai da chave do cache): <https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/actions/runs/47695550743>. O gate lista `inc01-vr-boreal-depois-da-estrela` e `inc01-mesma-pergunta-outra-empresa` com o motivo.

## Mapa de decisões

| ADR | Nível | Resumo |
|---|---|---|
| [0001](docs/adr/0001-chave-e-politica-do-cache-de-respostas.md) | solução | Cache de respostas particionado por empresa; pergunta pessoal não lê nem grava cache (INC-01, INC-02) |
| [0002](docs/adr/0002-invalidacao-de-derivados-quando-a-base-muda.md) | solução | Reindex apaga órfãos, e a versão da base de cada empresa entra na chave dos caches (INC-03) |
| [0003](docs/adr/0003-estrutura-do-prompt-para-o-cache-do-provider.md) | software | Conteúdo estável primeiro e data e hora no fim do system prompt, para o cache de prefixo (INC-04) |
| [0004](docs/adr/0004-defesa-contra-conteudo-hostil-na-base.md) | solução | Defesa fora do modelo: recusa com `422` na publicação e barreira na saída (INC-05) |
| [0005](docs/adr/0005-politica-de-telemetria-captura-e-redacao.md) | corporativa | Conteúdo nos traces só em development; Collector redige CPF e salário em qualquer ambiente (INC-06) |
| [0006](docs/adr/0006-regras-do-gate-de-qualidade.md) | corporativa | Gate pareado com a baseline, item a item; avaliador quebrado reprova; baseline imutável |

## Estrutura

| Caminho | Conteúdo |
|---|---|
| `app/assistant/` | a aplicação (`cache.py`, `knowledge.py`, `guard.py`, `prompt.py`, `telemetry.py`, `main.py`...) |
| `otel/config.yaml` | configuração do Collector (redação) |
| `compose.yaml`, `compose.dev.yaml` | o ambiente e o override de development |
| `evals/` | `golden.jsonl`, `incidents.jsonl`, `attacks.jsonl`, `observability.jsonl`, `run.py` (suíte), `gate.py` (gate), `test_guard.py` (regras do guard, sem ambiente), `test_prompt.py` (montagem do prompt, sem ambiente), `baselines/v1-baseline.json` |
| `.github/workflows/gate.yml` | o gate no CI |
| `docs/incidents/` | diagnóstico de cada incidente |
| `docs/adr/` | as decisões |
| `docs/threat-model.md` | fronteiras de confiança, cobertura OWASP LLM e riscos residuais |
| `provider-fake/`, `hr-fake/`, `edge/`, `incidents/`, `app/knowledge_base/` | do repositório base, sem alteração |
