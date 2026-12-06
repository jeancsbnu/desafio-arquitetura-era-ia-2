# 0003. Montar o prompt com o conteúdo estável primeiro e o variável no fim

- Status: aceita
- Data: 2026-12-02
- Nível: software
- Incidente: [INC-04](../incidents/INC-04.md)
- Item da suíte: `inc04-prefixo-cacheado`

## Contexto

O custo diário com o provider foi de US$ 1,59 para US$ 5,43 em 12/08 (3,4×), com o mesmo volume de chamadas e sem nenhum erro. O provider tem cache de prompt **por prefixo**: a partir de 1.024 tokens iguais ao começo de uma chamada dos últimos 5 minutos, a entrada repetida custa 10% do preço. O system prompt do assistente tem cerca de 1.440 tokens e é igual em toda chamada.

Em 12/08 (`app/CHANGELOG.md`), a data e a hora atuais passaram a entrar no **início** do system prompt, com microssegundos. Duas chamadas deixam de ser iguais antes do caractere 50, e `cached_tokens` cai para 0. A feature precisa continuar: o modelo recebe a data e a hora em toda chamada.

## Opções consideradas

1. Tirar a data e a hora do prompt.
2. Arredondar a data para o dia (o prefixo ficaria igual durante o dia todo).
3. Manter a data com a precisão atual, mas **depois** de todo o conteúdo estável: no fim do system prompt.

## Decisão

Opção 3. A regra de montagem é: **o que não muda vem primeiro, o que muda por chamada vem no fim**. `system_prompt()` devolve o texto fixo e, por último, `Data e hora atual: <isoformat>` ([`app/assistant/prompt.py:68-73`](../../app/assistant/prompt.py#L68-L73)). A mensagem do usuário (pergunta, empresa, contexto) já vinha depois do system e varia de qualquer jeito.

A opção 1 quebra a feature de 12/08. A opção 2 mudaria o comportamento pedido pelo produto (prazos que dependem da hora) e ainda deixaria o prefixo frágil: qualquer conteúdo variável que alguém acrescentar no começo zera o cache de novo. A opção 3 mantém a feature como está e deixa a regra explícita no código.

## Consequências

- Melhor: a segunda chamada seguida lê 1.408 tokens do cache do provider. Custo por chamada 3,3× menor e cerca de 0,5 s mais rápida (o provider cobra 0,4 ms por token de entrada que não veio do cache).
- Pior: nada no comportamento. O modelo continua recebendo a data e a hora em toda chamada, só que no fim das instruções.
- Vigiar: o cache de prefixo **quebra em silêncio**. Agora ele é visível: o span da chamada ao modelo traz `gen_ai.usage.cache_read.input_tokens` (ver [ADR 0005](0005-politica-de-telemetria-captura-e-redacao.md)), e o item `inc04-prefixo-cacheado` reprova o gate se o prefixo deixar de ser aproveitado. Qualquer mudança no começo do system prompt precisa passar por esse item.

## Evidência

Roteiro do avaliador, passo 5, a partir de `docker compose down -v`:

```
curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"
```

| Chamada `answer` | input_tokens | cached_tokens | custo (US$) | duração |
|---|---|---|---|---|
| 1ª (sem nada no cache) | 1656 | 0 | 0,004490 | 1.314 ms |
| 2ª | 1642 | **1408** | **0,001347** | **805 ms** |

Na aplicação recebida, a mesma sequência dá `cached_tokens = 0` nas duas chamadas (US$ 0,0045 cada). Em `development`, o trace da chamada mostra o fim do system prompt: `...mencione a outra.\n\nData e hora atual: 2026-12-02T20:33:06.017903-03:00`. O item `inc04-prefixo-cacheado` falha na baseline da v1 e passa na `main`. Sem ambiente, [`evals/test_prompt.py`](../../evals/test_prompt.py) (roda no CI antes do gate) confere a mesma regra em qualquer ambiente: a data e a hora no fim do system, e um começo comum de pelo menos 1.024 tokens entre duas chamadas. Contra o `prompt.py` da v1, as três verificações dele reprovam.
