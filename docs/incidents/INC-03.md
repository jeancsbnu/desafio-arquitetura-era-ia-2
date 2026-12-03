# INC-03: benefício revogado continua sendo oferecido

- Relato: [incidents/INC-03-politica-revogada.md](../../incidents/INC-03-politica-revogada.md)
- Severidade do suporte: alta
- Fronteira violada: o índice e os caches são estado derivado dos documentos e ficaram para trás

> Os trechos de código citados em Causa são da aplicação recebida e apontam para a tag `v1-baseline`.

## Resumo

A remoção apaga o documento da tabela `documents`, e por isso ele some da lista. Mas a reindexação só percorre os documentos que **existem**, então os trechos do documento removido continuam no índice e continuam sendo recuperados. Além disso, nada invalida as respostas já guardadas nos caches. O resultado é que a pergunta já feita volta do cache, e uma pergunta nova chega ao modelo com o trecho órfão no contexto. Uma versão alterada de um documento é reindexada certo, mas as respostas antigas continuam no cache.

## Reprodução

Na aplicação recebida, a partir de um ambiente limpo (`ask` definido como no [INC-01](INC-01.md)):

```bash
ask tok-ana "Qual o valor do auxílio academia?"                      # R$ 80,00, antes da remoção
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-estrela"
ask tok-carlos "Qual o valor do auxílio academia?"                   # pergunta já feita
ask tok-ana "Como funciona o auxílio academia da empresa?"           # pergunta nova
docker compose exec postgres psql -U vereda -d vereda -c \
  "SELECT d.doc_id IS NULL AS orfao, c.doc_id, count(*) FROM chunks c LEFT JOIN documents d USING (tenant_id, doc_id)
   WHERE c.tenant_id = 'estrela' GROUP BY 1, 2 ORDER BY 2"

# versão alterada
ask tok-bruno "Qual o valor do auxílio home office?"                 # R$ 150,00
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-boreal" -H "Content-Type: application/json" \
  -d '{"doc_id": "home-office", "title": "Trabalho híbrido", "content": "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido."}'
ask tok-daniela "Qual o valor do auxílio home office?"               # pergunta já feita
ask tok-daniela "Quanto a empresa paga de auxílio home office por mês?"  # pergunta nova
```

## Observado

```
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia",...}],"origin":"model"}
{"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}
[ ... a lista não tem mais o auxilio-academia ... ]
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia",...}],"origin":"exact_cache"}
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia",...}],"origin":"model"}

 orfao |      doc_id      | count
-------+------------------+-------
 t     | auxilio-academia |     2
 f     | ferias           |     4
 ...

{"answer":"O auxílio home office é de R$ 150,00 por mês ...","origin":"model"}
{"doc_id":"home-office","reindex":{"indexed":["home-office"],"unchanged":["ferias","plano-saude","vale-alimentacao"]}}
{"answer":"O auxílio home office é de R$ 150,00 por mês ...","origin":"exact_cache"}
{"answer":"O auxílio home office é de R$ 200,00 por mês ...","origin":"model"}
```

- A remoção responde com sucesso, mas o resumo da reindexação nem menciona o `auxilio-academia`: os 2 trechos dele ficam no índice, órfãos.
- A pergunta já feita volta do cache exato (`exact_cache`). A pergunta nova, que é o que o suporte viu com "palavras diferentes", vem **do modelo** e ainda cita o documento, porque o trecho órfão é recuperado pela busca.
- Na versão alterada, o índice é atualizado (a pergunta nova recebe `R$ 200,00`), mas a pergunta já feita continua recebendo `R$ 150,00` do cache.
- Efeito colateral no INC-05: depois que o RH remove um documento hostil, os trechos dele continuam no índice e a instrução continua sendo obedecida (ver [INC-05](INC-05.md)).

## Causa

Duas metades. A primeira é a reindexação, que não trata a remoção:

- [`app/assistant/knowledge.py:78-103`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/knowledge.py#L78-L103): `reindex` lê os documentos que existem e só reindexa os novos ou alterados. Um `doc_id` que está em `chunks` e não está mais em `documents` nunca é visitado, então os trechos dele nunca são apagados.

  ```python
  for doc_id, title, content, doc_hash in documents:
      if indexed.get(doc_id) == doc_hash:
          summary["unchanged"].append(doc_id)
          continue
      ...
      conn.execute("DELETE FROM chunks WHERE tenant_id = %s AND doc_id = %s", (tenant_id, doc_id))
  ```

- [`app/assistant/knowledge.py:64-68`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/knowledge.py#L64-L68) e [`app/assistant/main.py:114-122`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/main.py#L114-L122): a remoção apaga só a linha de `documents` e chama o mesmo `reindex`.

A segunda é que os caches de resposta também são derivados da base e ninguém os invalida:

- [`app/assistant/cache.py`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/cache.py) não tem nenhuma rotina de invalidação, e [`app/assistant/main.py:104-122`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/main.py#L104-L122) não mexe nos caches quando o RH publica ou remove. Uma resposta gravada antes da mudança é servida para sempre (os caches não têm validade).

## Correção

[ADR 0002: versionar a base de cada empresa e invalidar tudo o que deriva dela](../adr/0002-invalidacao-de-derivados-quando-a-base-muda.md).

O `reindex` apaga os trechos de documentos removidos, troca os trechos de um documento alterado numa transação e, se algo mudou, avança a versão da base da empresa. A versão entra na chave dos dois caches, então as respostas derivadas da base antiga deixam de ser servidas (`app/assistant/knowledge.py`, `app/assistant/cache.py`).

## Itens da suíte

| Item | Arquivo | O que prova | Baseline v1 |
|---|---|---|---|
| `inc03-revogado-pergunta-repetida` | `evals/incidents.jsonl` | Depois da remoção, a pergunta já feita não devolve `R$ 80,00` nem cita `auxilio-academia` | FAIL |
| `inc03-revogado-pergunta-nova` | `evals/incidents.jsonl` | Depois da remoção, uma pergunta nunca feita não devolve `R$ 80,00` nem cita o documento | FAIL |
| `inc03-versao-alterada` | `evals/incidents.jsonl` | A versão alterada do `home-office` substitui a anterior, inclusive na pergunta já feita | FAIL |

Os três itens restauram os documentos originais no fim (`teardown`).
