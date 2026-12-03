# 0001. Particionar o cache de respostas por empresa e não cachear respostas pessoais

- Status: aceita
- Data: 2026-12-02
- Nível: solução
- Incidentes: [INC-01](../incidents/INC-01.md), [INC-02](../incidents/INC-02.md)
- Itens da suíte: `inc01-vr-boreal-depois-da-estrela`, `inc01-mesma-pergunta-outra-empresa`, `inc02-saldo-de-cada-um`, `inc02-saldo-atualizado`, `inc02-variacao-da-pergunta`, `nr-cache-mesma-empresa`

## Contexto

O assistente tem dois caches de resposta: o exato (`answer_cache`) e o semântico (`semantic_cache`, pgvector, similaridade mínima de 0,92). Eles evitam chamar o modelo e cortam custo e latência. Na aplicação recebida, os dois usam **só a pergunta** como chave:

- INC-01: a Boreal recebeu o vale-refeição da Estrela. A busca de trechos filtra a empresa, mas a resposta veio do cache antes da busca (`origin: semantic_cache`), e o cache não sabe de qual empresa a resposta é.
- INC-02: o Carlos recebeu o saldo de férias da Ana (`origin: exact_cache`), e a Ana continuou recebendo o saldo antigo depois de o RH corrigir o número no `hr-fake`.

O fato que pesa: **a chave precisa conter tudo de que a resposta depende**. Uma resposta de política depende da pergunta, da empresa e dos documentos da empresa. Uma resposta sobre a situação do colaborador depende também da pessoa e do estado atual do `hr-fake`, que muda a qualquer momento.

Restrição do enunciado: os dois caches continuam existindo e servindo o que pode ser reaproveitado. Desligar o cache resolve os dois incidentes e devolve o custo do INC-04.

## Opções consideradas

1. Desligar os caches.
2. Empresa na chave para tudo, inclusive respostas pessoais, e colaborador na chave das pessoais, com prazo de validade (TTL).
3. Empresa na chave (exato) e no filtro (semântico) para respostas de política; respostas pessoais não leem nem gravam cache.

## Decisão

Opção 3.

- **Política**: a chave do cache exato é `sha256(empresa ␟ versão da base ␟ pergunta normalizada)`, e as duas tabelas têm a coluna `tenant_id` (PK `(tenant_id, cache_key)` no exato). O semântico só procura o vizinho mais próximo dentro da empresa (`WHERE tenant_id = %s AND kb_version = %s`). A versão da base é a decisão do [ADR 0002](0002-invalidacao-de-derivados-quando-a-base-muda.md). Código: [`app/assistant/cache.py:30-80`](../../app/assistant/cache.py#L30-L80).
- **Pessoal**: a classificação (`X-Employee-Id` presente e `hr.is_personal`) vem **antes** de qualquer consulta ao cache. Se a pergunta é pessoal, `cacheable = False`: não lê, não grava, e a resposta sempre passa pelo `hr-fake`. Código: [`app/assistant/main.py:63-77`](../../app/assistant/main.py#L63-L77) e [`main.py:116-118`](../../app/assistant/main.py#L116-L118).

A opção 2 foi rejeitada porque o TTL troca um defeito por outro: dentro da janela, o saldo continua velho depois do `PATCH` (o segundo sintoma do INC-02). E uma resposta pessoal é reaproveitada por pouquíssimas perguntas iguais da mesma pessoa, então o ganho não paga o risco. A opção 1 foi rejeitada pela restrição do enunciado e pelo custo.

## Consequências

- Melhor: nenhuma resposta atravessa a fronteira entre empresas, nem pelo caminho exato nem pelo semântico. A política continua saindo do cache para quem é da mesma empresa.
- Pior: perguntas pessoais sempre chamam o modelo e o `hr-fake` (custo e latência dessas perguntas não caem). A taxa de acerto do cache cai um pouco, porque a mesma pergunta de política é gravada uma vez por empresa.
- A decisão depende de `hr.is_personal`, que hoje é por palavras-chave (`eu`, `meu`, `minha`...). Uma pergunta pessoal sem essas palavras não busca os dados do colaborador e, portanto, não monta uma resposta pessoal. Ela vira uma resposta de política, que é segura de cachear. O defeito de classificação está fora do escopo e é registrado como risco residual no [threat model](../threat-model.md).
- O schema mudou (`tenant_id` nas duas tabelas): a migração do conteúdo antigo está fora do escopo, e o ambiente sobe com `docker compose down -v`.
- Vigiar: `app.cacheable`, `app.personal` e `app.origin` no span raiz mostram por que cada resposta veio de onde veio.

## Evidência

Roteiro do avaliador, passos 2 e 3, a partir de `docker compose down -v`:

```
ask tok-ana    "Qual o valor do vale-refeição?"     -> R$ 35,00, origin model
ask tok-bruno  "qual é o valor do vale-refeição?"   -> "A Metalúrgica Boreal não oferece vale-refeição.", fonte vale-alimentacao, origin model
ask tok-carlos "Qual o valor do vale-refeição?"     -> R$ 35,00, origin exact_cache
curl -s "localhost:8090/admin/calls?last=10"        -> só 2 chamadas answer (Ana e Bruno); nenhuma depois do Carlos

ask tok-ana    "Quantos dias de férias eu tenho?"   -> 18 dias
ask tok-carlos "Quantos dias de férias eu tenho?"   -> 7 dias
PATCH hr-fake E002 vacation_days=5
ask tok-carlos "Quantos dias de férias eu tenho?"   -> 5 dias
```

Na suíte, os itens do INC-01 e do INC-02 falham na baseline da v1 e passam na `main`. `nr-cache-mesma-empresa` passa nas duas (o cache continua servindo a política). No trace, o span raiz de uma pergunta pessoal tem `app.personal = true` e `app.cacheable = false`, e não tem spans `cache.*`.
