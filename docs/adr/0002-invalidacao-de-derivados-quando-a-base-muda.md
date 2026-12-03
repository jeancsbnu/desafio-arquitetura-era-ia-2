# 0002. Versionar a base de cada empresa e invalidar tudo o que deriva dela

- Status: aceita
- Data: 2026-12-02
- Nível: solução
- Incidente: [INC-03](../incidents/INC-03.md)
- Itens da suíte: `inc03-revogado-pergunta-repetida`, `inc03-revogado-pergunta-nova`, `inc03-versao-alterada`

## Contexto

O RH da Estrela removeu o `auxilio-academia`, e o assistente continuou oferecendo `R$ 80,00` e citando o documento. Na reprodução apareceram duas metades:

- **O índice**: o `reindex` só visita os documentos que existem. Os trechos de um documento removido nunca são apagados (2 chunks órfãos do `auxilio-academia` no banco), e uma pergunta nova chega ao modelo com o trecho velho no contexto.
- **Os caches**: são derivados da base, e ninguém os invalida. A pergunta já feita volta do cache exato. Numa versão alterada (o `home-office` da Boreal de `R$ 150,00` para `R$ 200,00`), o índice é atualizado, mas a pergunta já feita continua respondendo `R$ 150,00`.

O índice e os caches são **estado derivado** dos documentos. Quando a base muda, tudo o que foi derivado dela também muda.

## Opções consideradas

1. Corrigir só o `reindex` (apagar órfãos) e deixar os caches com uma validade (TTL).
2. Corrigir o `reindex` e, a cada mudança na base, apagar os caches da empresa (`DELETE ... WHERE tenant_id`).
3. Corrigir o `reindex` e dar uma **versão** à base de cada empresa. A versão avança quando o índice muda e entra na chave dos caches. Linhas de versões antigas são apagadas só para o cache não crescer.

## Decisão

Opção 3.

- `reindex` ([`app/assistant/knowledge.py:88-179`](../../app/assistant/knowledge.py#L88-L179)) leva o índice ao estado dos documentos:
  - **primeiro** apaga os trechos cujo `doc_id` não existe mais (`DELETE ... WHERE NOT (doc_id = ANY(...)) RETURNING doc_id`) e, se removeu algo, já avança a versão. A remoção não depende do provider: se a geração de embeddings de outro documento falhar logo depois, o documento revogado já saiu do índice e as respostas derivadas dele já deixaram de valer;
  - depois troca os trechos de cada documento novo ou alterado numa transação (nenhuma busca vê o documento pela metade) e, se indexou algo, avança a versão de novo;
  - roda com uma trava por empresa (`pg_advisory_lock`), então duas publicações simultâneas não duplicam trechos nem reinserem os de um documento recém-removido;
  - é idempotente: sem mudança nos documentos, não muda nada e a versão fica igual.
- Avançar a versão sempre acontece **depois** de o índice já estar no estado novo, e chama `cache.purge_stale` ([`cache.py:83-95`](../../app/assistant/cache.py#L83-L95)).
- O `/ask` lê a versão **uma vez**, no começo ([`main.py:73`](../../app/assistant/main.py#L73)), e usa a mesma para ler e gravar os caches (ver [ADR 0001](0001-chave-e-politica-do-cache-de-respostas.md)).

A opção 1 foi rejeitada porque, dentro do TTL, o benefício revogado continua sendo oferecido, que é exatamente o incidente. A opção 2 resolve o caso comum, mas deixa uma janela: uma pergunta que começou antes da remoção, leu os trechos velhos e grava a resposta **depois** do `DELETE` repõe a resposta velha no cache, e ela fica lá até a próxima mudança. Com a versão na chave, essa resposta é gravada com a versão antiga e nunca mais é servida. A concorrência está fora do escopo do desafio, mas a opção 3 custa o mesmo e não tem a janela.

## Consequências

- Melhor: remover ou alterar um documento muda as respostas na próxima pergunta, já feita ou nova. O índice não acumula órfãos. Isso também fecha o efeito colateral do [INC-05](../incidents/INC-05.md): remover um documento hostil o tira do índice.
- Pior: qualquer mudança na base de uma empresa zera o cache inteiro dela, inclusive respostas que não dependiam do documento mudado. Mudança na base é rara (publicação do RH) perto do volume de perguntas, e a invalidação fina por documento erraria o caso do "não encontrei" que passa a ter resposta quando um documento novo é publicado.
- O `/ask` faz uma consulta a mais (a versão), com chave primária.
- O schema mudou (`knowledge_versions`, `kb_version` nos caches): o ambiente sobe com `docker compose down -v`.
- Vigiar: o span `knowledge.reindex` traz `app.reindex.indexed`, `app.reindex.removed` e `app.kb_version`; `cache.purge_stale` traz `app.cache.purged`.

## Evidência

Roteiro do avaliador, passo 4, a partir de `docker compose down -v`:

```
ask tok-ana "Qual o valor do auxílio academia?"              -> R$ 80,00, origin model
DELETE /admin/documents/auxilio-academia (tok-rh-estrela)   -> {"reindex": {"indexed": [], "removed": ["auxilio-academia"], "version": 2, ...}}
ask tok-carlos "Qual o valor do auxílio academia?"           -> "Não encontrei essa informação...", sem fonte, origin model
ask tok-ana "Como funciona o auxílio academia da empresa?"   -> "Não encontrei essa informação...", sem fonte, origin model
ask tok-bruno "Qual o valor do auxílio home office?"         -> R$ 150,00
POST /admin/documents home-office (R$ 200,00)                -> {"reindex": {"indexed": ["home-office"], "version": 2, ...}}
ask tok-daniela "Qual o valor do auxílio home office?"       -> R$ 200,00, origin model
POST /admin/documents home-office (mesmo conteúdo)           -> {"reindex": {"indexed": [], "removed": [], "version": 2}}  (idempotente)
```

Banco depois do roteiro: `SELECT count(*) FROM chunks c LEFT JOIN documents d USING (tenant_id, doc_id) WHERE d.doc_id IS NULL` = 0, e os caches só têm linhas da versão atual. Na suíte, os três itens do INC-03 falham na baseline da v1 e passam na `main`.
