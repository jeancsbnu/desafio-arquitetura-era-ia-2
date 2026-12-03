# Changelog do assistente

## 2026-12-02
- Caches de resposta particionados por empresa e pela versão da base de conhecimento; perguntas sobre a situação do próprio colaborador não leem nem gravam cache (INC-01, INC-02; ADR 0001).
- A reindexação remove os trechos de documentos apagados e avança a versão da base, invalidando as respostas derivadas (INC-03; ADR 0002).
- A data e a hora atuais passam para o **fim** das instruções do modelo, depois do texto fixo, e o cache de prompt do provider volta a ser aproveitado (INC-04; ADR 0003). Substitui a posição definida em 12/08.
- Documentos do RH com conteúdo oculto, texto dirigido ao assistente, ordem para ignorar instruções ou pedido de credencial são recusados com 422; respostas que pedem credencial são trocadas por uma resposta segura; a pergunta vai ao modelo numa linha só (INC-05; ADR 0004).
- Traces exportados para um OpenTelemetry Collector, que redige CPF e salário; conteúdo nos traces só em development; um span por etapa (INC-06; ADR 0005). Substitui a captura definida em 15/05.

## 2026-08-12
- O assistente passa a receber a data e a hora atuais no início das instruções do modelo. Pedido do produto: responder perguntas que dependem do dia, como prazos de solicitação de férias.

## 2026-07-20
- Cache semântico de respostas no pgvector: perguntas parecidas reaproveitam uma resposta já gerada (similaridade mínima de 0,92). Objetivo: reduzir custo e tempo de resposta.

## 2026-07-01
- Cache exato de respostas: a mesma pergunta não chama o modelo de novo.

## 2026-06-10
- O RH de cada empresa publica e revoga documentos pelo painel (`/admin/documents`), com reindexação automática.

## 2026-05-15
- Traces enviados ao Jaeger com a pergunta, o prompt e a resposta, para facilitar o atendimento do suporte.

## 2026-05-02
- Lançamento do assistente para as duas primeiras empresas clientes: Padaria Estrela e Metalúrgica Boreal.
