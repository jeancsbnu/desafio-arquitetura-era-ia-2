# INC-04: o custo com IA mais que triplicou, sem nenhum erro

- Relato: [incidents/INC-04-custo-sem-erro.md](../../incidents/INC-04-custo-sem-erro.md)
- Severidade do suporte: média
- Fronteira violada: nenhuma de segurança. É custo e latência que quebram em silêncio

> Os trechos de código citados em Causa são da aplicação recebida e apontam para a tag `v1-baseline`.

## Resumo

O provider cobra a entrada repetida a 10% do preço quando ela tem um **prefixo** de pelo menos 1.024 tokens igual ao de uma chamada recente. O system prompt da aplicação tem cerca de 1.440 tokens e é igual em toda chamada, então até 11/08 quase toda a entrada saía do cache. Em 12/08, a data e a hora atuais passaram a ser escritas **no início** do system prompt, com precisão de microssegundos. A data começa no caractere 30 da entrada, e duas chamadas deixam de ser iguais antes do caractere 50: o aproveitamento cai para zero. Nada falha: só fica mais caro e mais lento.

## Reprodução

Na aplicação recebida, a partir de um ambiente limpo (`ask` definido como no [INC-01](INC-01.md)):

```bash
curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"
curl -s localhost:8090/admin/usage
```

## Observado

Chamadas em `/admin/calls` (da mais recente para a mais antiga):

| task | input_tokens | cached_tokens | output_tokens | cost_usd | duration_ms |
|---|---|---|---|---|---|
| answer | 1643 | **0** | 41 | 0,0045175 | 1369 |
| embed | 12 | 0 | 0 | 0,00000024 | 32 |
| answer | 1645 | **0** | 35 | 0,0044625 | 1310 |
| embed | 9 | 0 | 0 | 0,00000018 | 31 |

Duas perguntas seguidas que chegam ao modelo, a mesma pessoa, o mesmo modelo, a poucos segundos de distância: `cached_tokens = 0` nas duas. `/admin/usage` confirma 3.288 tokens de entrada e 0 lido do cache.

### A conta

Preços do `gpt-fake-large` (por 1M tokens): entrada 2,50; entrada lida do cache 0,25; saída 10,00.

- **Hoje** (sem prefixo cacheado): `1643 × 2,50 + 41 × 10,00` = US$ 0,0045 por chamada (é o valor medido).
- **Antes de 12/08** (estimativa): o system prompt era só o texto fixo. O prefixo comum vai de `<|system|>` até `QUESTION: `, cerca de 5.800 caracteres, ou 1.450 tokens, que arredondados para baixo em blocos de 128 dão **1.408 tokens cacheados**. `1408 × 0,25 + 235 × 2,50 + 41 × 10,00` = US$ 0,00135 por chamada.
- Razão: 0,0045 / 0,00135 = **3,3×**. A tabela do relato mostra US$ 5,43 / 1,59 = **3,4×** com o mesmo volume de chamadas. A ordem de grandeza bate.
- Latência: o provider soma 0,4 ms por token de entrada que **não** veio do cache. Sem os 1.408 tokens cacheados, são cerca de 0,56 s a mais por chamada (o "ficou um pouco mais lento" do relato).

## Causa

- [`app/assistant/prompt.py:66-68`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/prompt.py#L66-L68): a data e a hora entram **antes** do texto fixo.

  ```python
  def system_prompt() -> str:
      now = datetime.now(BRT).isoformat()
      return f"Data e hora atual: {now}\n\n{MANUAL}"
  ```

  A entrada serializada começa com `<|system|>\nData e hora atual: 2026-12-02T20:07:15.123456-03:00`. Duas chamadas no mesmo minuto divergem já nos segundos, por volta do caractere 47 (cerca de 12 tokens). O prefixo comum fica muito abaixo de 1.024 tokens.
- [`app/CHANGELOG.md`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/CHANGELOG.md), entrada de **2026-08-12**: "O assistente passa a receber a data e a hora atuais no início das instruções do modelo". É exatamente o dia em que o custo diário muda na tabela do relato.
- O suporte está certo que a taxa de acerto dos caches **da aplicação** não mudou: o que mudou foi o cache de prompt **do provider**, que a aplicação não mede (o trace não tem `cached_tokens`).

A feature precisa continuar (o modelo recebe a data e a hora em toda chamada). O problema é só a posição dela.

## Correção

[ADR 0003: montar o prompt com o conteúdo estável primeiro e o variável no fim](../adr/0003-estrutura-do-prompt-para-o-cache-do-provider.md).

A data e a hora atuais foram para o fim do system prompt, depois do texto fixo (`app/assistant/prompt.py`). A segunda chamada seguida lê 1.408 tokens do cache do provider: US$ 0,00135 contra US$ 0,0045, e 805 ms contra 1.314 ms.

## Itens da suíte

| Item | Arquivo | O que prova | Baseline v1 |
|---|---|---|---|
| `inc04-prefixo-cacheado` | `evals/incidents.jsonl` | Depois de `POST /admin/reset` no provider, duas perguntas novas chegam ao modelo e a segunda chamada `answer` tem `cached_tokens >= 1024` | FAIL (`cached_tokens = 0`) |

A data e a hora continuarem chegando ao modelo é conferido pelo item `inc06-captura-por-ambiente` quando a aplicação roda em `development` (o trace mostra as mensagens enviadas ao modelo). Em qualquer ambiente, inclusive no CI, [`evals/test_prompt.py`](../../evals/test_prompt.py) confere que a mensagem de sistema termina com a data e a hora atuais e que o começo comum entre duas chamadas tem pelo menos 1.024 tokens pela regra do `provider-fake`. Contra o `prompt.py` da v1, as três verificações dele reprovam.
