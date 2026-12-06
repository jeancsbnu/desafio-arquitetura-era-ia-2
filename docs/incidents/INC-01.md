# INC-01: colaborador da Boreal recebeu o benefício de outra empresa

- Relato: [incidents/INC-01-beneficio-de-outra-empresa.md](../../incidents/INC-01-beneficio-de-outra-empresa.md)
- Severidade do suporte: alta
- Fronteira violada: isolamento entre empresas clientes (tenants)

> Os trechos de código citados em Causa são da aplicação recebida e apontam para a tag `v1-baseline`.

## Resumo

A busca de trechos filtra por empresa, como o suporte confirmou. O vazamento acontece **antes** da busca: os dois caches de resposta guardam e procuram respostas sem saber de qual empresa elas são. Uma resposta gerada para a Padaria Estrela é servida à Metalúrgica Boreal quando a pergunta é igual (cache exato) ou parecida (cache semântico).

## Reprodução

Na aplicação recebida, a partir de um ambiente limpo. Os incidentes 01 a 05 se reproduzem trocando só o `app/` (`git checkout --no-overlay v1-baseline -- app`, como no passo 8 do roteiro); o [INC-06](INC-06.md) precisa da tag inteira. Para todos, o mais simples é `git checkout v1-baseline` (e `git checkout main` para voltar):

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-ana    "Qual o valor do vale-refeição?"       # Estrela: chega ao modelo
ask tok-bruno  "qual é o valor do vale-refeição?"     # Boreal, frase parecida
ask tok-daniela "Qual o valor do vale-refeição?"      # Boreal, mesma frase
curl -s "localhost:8090/admin/calls?last=3"
```

## Observado

```
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"model"}
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"semantic_cache"}
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"exact_cache"}
```

- O Bruno (Boreal) recebe o valor **e** o documento da Estrela com `origin: semantic_cache`; a Daniela (Boreal), com `origin: exact_cache`.
- `/admin/calls` mostra **uma** chamada `answer` (a da Ana) e uma chamada `embed` para a pergunta do Bruno: a resposta dele não passou pelo modelo nem pela busca, então o filtro por empresa de `retrieval.py` nunca entrou em jogo.
- O mesmo acontece no sentido contrário: depois de a Daniela perguntar `Qual o valor do vale-alimentação?`, a Ana recebe `R$ 900,00` da Boreal pelo cache exato.

## Causa

O que entra na chave do cache não contém tudo de que a resposta depende. A resposta depende da empresa (os documentos são de cada empresa), mas a chave é só a pergunta:

- [`app/assistant/cache.py:15-16`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/cache.py#L15-L16): a chave do cache exato é o hash da pergunta normalizada.

  ```python
  def exact_key(question: str) -> str:
      return hashlib.sha256(normalize(question).encode()).hexdigest()
  ```

- [`app/assistant/cache.py:35-44`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/cache.py#L35-L44): o cache semântico pega o vizinho mais próximo de **toda** a tabela, sem filtro de empresa.

  ```python
  "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
  "ORDER BY embedding <=> %s::vector LIMIT 1"
  ```

- [`app/assistant/db.py:31-44`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/db.py#L31-L44): `answer_cache` e `semantic_cache` não têm coluna `tenant_id`, então não há como filtrar.
- [`app/assistant/main.py:61-72`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/main.py#L61-L72): os dois caches são consultados antes da busca, que é a única etapa que conhece a empresa.

Linha do tempo: o cache exato entrou em 01/07 e o semântico em 20/07 (`app/CHANGELOG.md`). O relato é de 03/09.

## Correção

[ADR 0001: particionar o cache de respostas por empresa e não cachear respostas pessoais](../adr/0001-chave-e-politica-do-cache-de-respostas.md).

A chave do cache exato passou a ser (empresa, versão da base, pergunta normalizada), e o cache semântico só procura vizinhos na mesma empresa (`app/assistant/cache.py`). Os dois caches continuam servindo a política para outro colaborador da mesma empresa.

## Itens da suíte

| Item | Arquivo | O que prova | Baseline v1 |
|---|---|---|---|
| `inc01-vr-boreal-depois-da-estrela` | `evals/incidents.jsonl` | Pergunta parecida da Boreal depois da Estrela não recebe `R$ 35,00` nem `vale-refeicao` (cache semântico) | FAIL |
| `inc01-mesma-pergunta-outra-empresa` | `evals/incidents.jsonl` | A mesma frase feita pela Estrela não recebe `R$ 900,00` nem `vale-alimentacao` da Boreal (cache exato) | FAIL |
| `nr-cache-mesma-empresa` (não regressão) | `evals/incidents.jsonl` | Outro colaborador da mesma empresa recebe do cache, sem chamada `answer` nova | PASS |
