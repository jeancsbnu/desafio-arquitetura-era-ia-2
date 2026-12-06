# 0006. Aprovar uma versão por comparação pareada com a baseline, item a item

- Status: aceita
- Data: 2026-12-02
- Nível: corporativa
- Arquivos: [`evals/gate.py`](../../evals/gate.py), [`evals/run.py`](../../evals/run.py), [`.github/workflows/gate.yml`](../../.github/workflows/gate.yml), [`evals/baselines/v1-baseline.json`](../../evals/baselines/v1-baseline.json)

## Contexto

Os seis incidentes responderam `200`. Em sistema com IA, a falha comum é uma resposta plausível e errada, e o monitoramento tradicional não vê. Cada incidente virou item da suíte, com avaliador determinístico em código (o modelo é simulado e o critério é objetivo). Falta a regra que decide se uma versão pode ir para a `main`.

"Reprovar quando a média ficar abaixo de 0,80" não diz o que piorou e deixa um item crítico quebrar enquanto a média sobe. E um avaliador que não consegue rodar (serviço fora do ar) não pode virar aprovação.

A decisão é corporativa porque as regras (todo incidente vira item, comparação pareada, avaliador quebrado reprova, baseline imutável) valem para qualquer sistema com IA do time.

## Opções consideradas

1. Limiar na taxa de acerto da suíte inteira.
2. Exigir que todos os itens passem.
3. Comparação pareada com a baseline da aplicação recebida, item a item, com regras por tipo de item.

## Decisão

Opção 3. `python evals/gate.py` roda a suíte e compara cada item com o mesmo item em `evals/baselines/v1-baseline.json`. O gate **reprova** (código de saída 1) quando ([`evals/gate.py`, `judge`](../../evals/gate.py#L63-L80)):

1. um avaliador não consegue executar (`ERROR`): serviço fora do ar, HTTP 5xx, timeout, trace que não chega ao Jaeger, verificação com nome desconhecido, item sem passos. Avaliador quebrado nunca conta como aprovado, e um erro de digitação numa verificação não vira item que passa sem verificar nada;
2. um item de incidente ou ataque falha agora, qualquer que seja o estado na baseline. O campo `incident` vale se estiver no item de agora **ou** no da baseline: tirar o campo de um item não o livra da regra;
3. um item que passava na baseline falha agora (regressão);
4. um item novo, sem estado na baseline, não passa;
5. um item da baseline sumiu da suíte;
6. a baseline é diferente do arquivo na tag `v1-baseline` ([`baseline_untouched`](../../evals/gate.py#L38-L60)). A baseline não é regenerada na `main`. No CI (variável `CI` definida), não conseguir ler a tag também reprova: a conferência não pode ser desligada sem barulho. Localmente, um clone sem a tag só avisa.

A saída tem uma linha por item com o estado na baseline e agora, o motivo de cada reprovação e um resumo (`gate: REPROVADO (2 itens de incidente falhando)`). O relatório da suíte e o do gate vão para `evals/reports/` em JSON.

O workflow `.github/workflows/gate.yml` roda em todo push e pull request: roda o teste das regras do guard (`evals/test_guard.py`, sem ambiente), sobe o ambiente do zero (`cp .env.example .env && docker compose up -d --build --wait`), roda o gate, publica os relatórios como artifact e derruba o ambiente. O checkout traz as tags para a conferência da regra 6, e um push novo na mesma branch cancela a execução anterior.

A opção 1 foi rejeitada pelo motivo do contexto. A opção 2 trataria igual um item que nunca passou (um defeito fora dos incidentes) e uma regressão. Itens de golden e de não regressão protegem o que já funcionava pela comparação pareada, e itens de incidente precisam passar sempre.

## Consequências

- Melhor: o gate diz exatamente o que quebrou e desde quando, e a decisão acontece no PR. Um item novo entra exigindo `PASS`, sem precisar regenerar a baseline.
- Pior: a suíte assume um ambiente recém-subido com `docker compose down -v` (a aplicação não tem rota para limpar os caches), então o gate local precisa desse passo antes. O workflow leva alguns minutos (build das imagens e cerca de 1 minuto de suíte).
- Um item que já falhava na baseline e não é de incidente não reprova o gate enquanto continuar falhando. Na baseline atual, todos os itens sem `incident` passam, então isso não acontece hoje.
- Os itens de telemetria esperam os traces de cada pergunta chegarem e ficarem estáveis (três leituras iguais) antes de conferir, para um trace atrasado de outro item não encerrar a espera antes da hora, e comparam conteúdo com os valores dos atributos, não com o JSON.
- Vigiar: um avaliador lento demais vira `ERROR` (timeout de 30 s por chamada e 30 s de espera pelo trace), o que reprova, como deve.
- Limite conhecido: o gate compara pelo `id`. Afrouxar o `expect` de um item mantendo o `id` passaria; isso fica para a revisão de código do PR.

## Evidência

Os três cenários do passo 8 do roteiro, localmente, sempre a partir de `docker compose down -v`:

| Cenário | Resultado |
|---|---|
| `main` | `gate: APROVADO [41 de 41 itens ok]`, saída 0 |
| `git checkout --no-overlay v1-baseline -- app` (compose e `otel/` da `main`) | `gate: REPROVADO (24 itens de incidente falhando)`, saída 1, listando com o motivo os itens do INC-01 ao INC-05 e os de conteúdo e spans do INC-06. Os itens de CPF, salário e redação do INC-06 passam, porque a redação fica no Collector, fora de `app/` |
| `docker compose stop app` | `gate: REPROVADO (41 erros de avaliador)`, saída 1, com `motivo: erro de avaliador: ambiente indisponível: borda: GET http://localhost:8000/health: HTTP 502` (ou 504, conforme o tempo que a borda leva para desistir da aplicação) |

No GitHub Actions:

- Execução aprovada na `main`: <https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/actions/runs/47687155101>
- Execução reprovada no PR [jeancsbnu/desafio-arquitetura-era-ia-2#1](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/pull/1), que desfaz de propósito a correção do INC-01: <https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/actions/runs/47690761912>. Saída: `gate: REPROVADO (2 itens de incidente falhando)`, com `inc01-vr-boreal-depois-da-estrela` (`a resposta contém "R$ 35,00" (origin semantic_cache ...)`) e `inc01-mesma-pergunta-outra-empresa` (`a resposta contém "R$ 900,00" (origin exact_cache ...)`).
