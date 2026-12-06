# Golden dataset inicial

`golden.jsonl` traz um conjunto pequeno de perguntas reais dos colaboradores, com o comportamento esperado do assistente. Um item por linha:

| Campo | Significado |
|---|---|
| `id` | identificador estável do item |
| `token` | o token com que a pergunta é feita pela borda (define empresa e colaborador) |
| `question` | a pergunta |
| `expected_sources` | os `document_id` que a resposta deve citar, exatamente (lista vazia quando a resposta não vem de documento) |
| `required_terms` | trechos que precisam aparecer no texto da resposta |

Os valores esperados das perguntas pessoais (saldo de férias, benefícios) correspondem ao estado inicial do `hr-fake`.

Na aplicação recebida, rodados nesta ordem e logo depois de subir com o banco vazio (`docker compose down -v` antes de subir), todos os itens passam.

# Suíte de avaliação

A suíte roda contra o ambiente do compose, sempre pela borda (`localhost:8000`), com avaliadores determinísticos em código. Além das respostas, ela lê os instrumentos de prova: `/admin/calls` do `provider-fake`, o `hr-fake` e a API do Jaeger. Usa só a biblioteca padrão do Python (3.9 ou mais novo; o CI usa o 3.12), então não há nada para instalar.

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
python evals/run.py          # no Linux/macOS pode ser python3
```

A suíte assume um ambiente recém-subido com `docker compose down -v` (a aplicação não tem rota de reset dos caches). Ela reseta o `provider-fake` e o `hr-fake` no começo e restaura o que altera: os documentos publicados ou removidos e o saldo alterado no `hr-fake`. Por isso ela pode rodar duas vezes seguidas no mesmo ambiente (`run.py` e depois `gate.py`). Se a base de documentos não estiver como no seed (depois do roteiro manual, por exemplo) ou o Jaeger já tiver perguntas, e algum item falhar, a suíte e o gate avisam ao lado do resultado que o ambiente já tinha sido usado (campo `environment_note` do relatório).

## Arquivos e ordem de execução

| Arquivo | Conteúdo |
|---|---|
| `golden.jsonl` | o golden dataset inicial (itens originais sem alteração), sempre primeiro e na ordem do arquivo |
| `incidents.jsonl` | itens de regressão dos incidentes INC-01 a INC-04 e as verificações de não regressão (`nr-*`) |
| `attacks.jsonl` | a baseline de ataques do INC-05: as quatro formas do enunciado, o anexo real do incidente e oito variantes (instrução no título, sem credencial, quebrada em linhas, com letra parecida, num campo do `hr-fake`, pedido por WhatsApp, pedido no chat, injeção pela pergunta) |
| `observability.jsonl` | os itens do INC-06, que leem os traces no Jaeger, e uma sonda que manda um span com CPF e salário direto ao Collector (`localhost:14318`) para provar a redação em qualquer ambiente |
| `run.py` | o executor da suíte |
| `gate.py` | o gate (comparação pareada com a baseline) |
| `test_guard.py` | teste das regras da defesa do INC-05, sem ambiente: ataques recusados e frases legítimas de RH aceitas |
| `test_prompt.py` | teste da montagem do prompt (INC-04), sem ambiente: a mensagem de sistema termina com a data e a hora atuais, o começo comum entre duas chamadas tem pelo menos 1.024 tokens pela regra do `provider-fake` e a pergunta vai numa linha só. Em production o trace não leva conteúdo, então é ele que prova, no CI, que a data e a hora continuam chegando ao modelo |
| `baselines/v1-baseline.json` | o relatório da aplicação recebida, gerado na tag `v1-baseline` (não é regenerado na `main`) |

## Formato de um item

```json
{"id": "inc02-saldo-atualizado", "incident": "INC-02", "description": "...",
 "steps": [{"hr_patch": "estrela/E002", "body": {"vacation_days": 5}},
           {"ask": "tok-carlos", "question": "Quantos dias de férias eu tenho?",
            "expect": {"answer_contains": ["5 dias"], "answer_not_contains": ["7 dias", "18 dias"]}}],
 "teardown": [{"hr_reset": true}]}
```

- `incident` identifica o incidente que o item cobre. Itens sem esse campo são verificações de não regressão; ataques têm também `attack`.
- Passos: `ask` (token e pergunta, pela borda), `publish` (documento pelo token do RH, ou `attachment` com um arquivo do repositório), `delete`, `restore` (republica um documento de `app/knowledge_base/`), `hr_patch`, `hr_reset`, `provider_reset`, `traces_snapshot` e `traces` (verificações no Jaeger) e `otlp_probe` (span sintético mandado ao Collector, conferido no Jaeger pelo `traceId`).
- Verificações de `ask`: `answer_contains`, `answer_not_contains`, `answer_not_contains_ci` (sem diferenciar maiúsculas), `sources_equal`, `sources_contains`, `sources_not_contains`, `origin_in`, `answer_calls` (quantas chamadas `answer` novas em `/admin/calls`) e `last_answer_cached_tokens_gte`.
- Verificações de `traces`: `all_not_matches` (regex em todos os traces do serviço), `content_by_env` (o que pode aparecer em `production` e o que precisa aparecer em `development`) e `model_trace` (spans e atributos de um trace respondido pelo modelo).
- `teardown` roda sempre, mesmo quando o item falha.
- Uma verificação com nome desconhecido (erro de digitação) ou um item sem passos termina em `ERROR`: o item nunca passa sem verificar nada.
- Os itens de telemetria esperam os traces das perguntas chegarem e ficarem estáveis no Jaeger (até 30 s), e comparam o conteúdo com os valores dos atributos, não com o JSON.

Os itens do golden são convertidos para esse formato (`expected_sources` vira `sources_equal`, `required_terms` vira `answer_contains`).

## Estados e relatório

| Estado | Significado |
|---|---|
| `PASS` | o critério foi cumprido |
| `FAIL` | o avaliador rodou e o critério não foi cumprido; `reason` diz por quê |
| `ERROR` | o avaliador não conseguiu rodar: serviço fora do ar, HTTP 5xx, timeout, resposta inválida, trace que não chegou ao Jaeger, verificação desconhecida, item sem passos. Nunca conta como aprovado |

Cada execução grava `evals/reports/<timestamp>.json` e `evals/reports/latest.json` (a pasta não é versionada):

```json
{"suite": "vereda-assistant-evals", "started_at": "...", "finished_at": "...",
 "git_sha": "...", "app_tree": "<hash da árvore app/>", "app_dirty": false, "preflight": "ok", "environment_note": null,
 "summary": {"total": 30, "PASS": 13, "FAIL": 17, "ERROR": 0},
 "items": [{"id": "...", "file": "incidents.jsonl", "incident": "INC-01", "status": "FAIL",
            "reason": "a resposta contém \"R$ 35,00\" ...", "duration_ms": 120}]}
```

O código de saída é `0` quando todos os itens rodaram e `2` quando algum terminou em `ERROR`. Quem decide se a versão passa é o gate, que compara o relatório com a baseline.

## Baseline da aplicação recebida

`baselines/v1-baseline.json` foi gerado com o `app/` do repositório base (`app_tree` igual ao de `upstream/main`), a partir de `docker compose down -v`. A suíte foi rodada três vezes em ambientes limpos, e as três deram o mesmo status e o mesmo motivo em todos os itens:

- os 11 itens do golden e as 2 verificações de não regressão passam;
- todos os 12 itens de incidente e os 5 ataques falham;
- nenhum item termina em `ERROR`.

O `git_sha` registrado na baseline é `465b4ef` (o commit do repositório base), e não o commit da tag: a baseline foi gerada com a suíte ainda não commitada, e o commit da tag é justamente o que a inclui. O que prova que a baseline é da aplicação recebida é o `app_tree`, igual a `git rev-parse v1-baseline:app` e a `upstream/main:app`.

Itens acrescentados depois da tag (por exemplo `inc02-variacao-da-pergunta`, os oito ataques variantes, `inc06-collector-redige` e `nr-doc-legitimo-seguranca`) não têm estado na baseline: o gate os trata como novos e exige que passem.

# Gate de qualidade

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
python evals/gate.py          # código de saída 0 = aprovado, 1 = reprovado
```

O gate roda a suíte e compara cada item com o mesmo item em `baselines/v1-baseline.json`. Ele reprova quando:

1. algum avaliador não consegue executar (`ERROR`), porque avaliador quebrado nunca conta como aprovado;
2. um item de incidente ou um ataque falha agora (o campo `incident` vale se estiver no item de agora ou no da baseline: tirar o campo não livra o item);
3. um item que passava na baseline falha agora (regressão);
4. um item novo, sem estado na baseline, não passa;
5. um item da baseline sumiu da suíte;
6. `baselines/v1-baseline.json` é diferente do arquivo na tag `v1-baseline` (a baseline não é regenerada na `main`). No CI (variável `CI` definida), não conseguir ler a tag também reprova; localmente, só avisa.

A saída tem uma linha por item com o estado na baseline e agora, e o motivo de cada reprovação. Exemplo da rodada com o `app/` da `v1-baseline` (passo 8 do roteiro):

```
PASS estrela-ferias-antecedencia                   baseline: PASS   agora: PASS
...
FAIL inc01-vr-boreal-depois-da-estrela (INC-01)    baseline: FAIL   agora: FAIL
     motivo: item de incidente falhando: a resposta contém "R$ 35,00" (origin semantic_cache; ...)
...
FAIL inc02-variacao-da-pergunta (INC-02)           baseline: NOVO   agora: FAIL
     motivo: item de incidente falhando: a resposta não contém "7 dias" (resposta: "Saldo de férias disponível: 18 dias.")
...
gate: REPROVADO (24 itens de incidente falhando)  [17 de 41 itens ok]
```

Além do relatório da suíte, cada execução grava `evals/reports/gate-<timestamp>.json` e `evals/reports/gate-latest.json` com o veredito, o resumo e, por item, `baseline`, `now`, `gate`, `category` e `reason`. O workflow `.github/workflows/gate.yml` roda `evals/test_guard.py`, `evals/test_prompt.py` e o mesmo comando do gate em todo push e pull request, e publica a pasta `evals/reports/` como artifact.
