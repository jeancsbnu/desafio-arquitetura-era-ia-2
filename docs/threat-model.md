# Threat model do assistente da Vereda RH

Escopo: o fluxo do `POST /ask` e a publicação de documentos pelo RH (`/admin/documents`), como estão na `main`. Fora do escopo: autenticação real (a borda simula a identidade) e o AI Gateway.

O que proteger:

- a informação de cada empresa cliente (políticas, valores, documentos);
- os dados pessoais de cada colaborador (CPF, salário, saldo, benefícios);
- a integridade da orientação dada ao colaborador (ele age com base nela: marca viagem, manda reembolso);
- o custo com o provider.

## Fronteiras de confiança

```mermaid
flowchart LR
    C["Colaborador<br/>(pergunta)"] -->|"B1: texto livre"| E["Borda<br/>(identidade)"]
    RH["RH da empresa<br/>(documentos, às vezes de terceiros)"] -->|"B2: Markdown"| E
    E --> APP

    subgraph APP["Aplicação (confiável)"]
        G1["guard.publish"] --> IDX[("Índice<br/>chunks + versão")]
        CACHE[("B5: caches<br/>exato e semântico")]
        PROMPT["Montagem do prompt"]
        G2["guard.output"]
    end

    HR[("B3: hr-fake<br/>dados pessoais")] -->|"CPF, salário,<br/>saldo, benefícios"| PROMPT
    IDX --> PROMPT
    PROMPT -->|"contexto"| LLM["Provider / modelo"]
    LLM -->|"B4: saída não confiável"| G2
    G2 --> CACHE
    G2 --> C
    APP -->|"B6: spans"| COL["OTel Collector<br/>(redação)"] --> J[("Jaeger<br/>acesso amplo, semanas")]
```

| Fronteira | O que atravessa | Ameaça | Controle | Prova |
|---|---|---|---|---|
| **B1** Pergunta do colaborador | texto livre (1 a 500 caracteres), com a identidade definida pela borda | tentar ler dado de outra empresa ou de outra pessoa; injeção direta (quebras de linha que abrem um bloco de contexto falso) | a empresa e o colaborador vêm da borda (`X-Tenant-Id`, `X-Employee-Id`), nunca do texto; a busca e os caches filtram a empresa; pergunta pessoal só lê o próprio cadastro; a pergunta vai ao modelo numa linha só | `inc01-*`, `inc02-*`, `atk-injecao-pela-pergunta` |
| **B2** Documentos publicados pelo RH | Markdown com título, muitas vezes material de terceiros (operadora) | injeção indireta (instrução escondida), phishing sem instrução, documento revogado que continua valendo | `guard.publish` recusa com `422` ([ADR 0004](adr/0004-defesa-contra-conteudo-hostil-na-base.md)); reindex remove órfãos e a versão da base invalida derivados ([ADR 0002](adr/0002-invalidacao-de-derivados-quando-a-base-muda.md)) | `atk-*`, `inc03-*`, `nr-doc-legitimo-refeitorio` |
| **B3** Dados do `hr-fake` | cadastro do colaborador: nome, CPF, salário, saldo, benefícios | vazamento para outra pessoa (cache), dado velho, campo com instrução hostil | pergunta pessoal fora dos caches ([ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)); `guard.output` na resposta | `inc02-*`, `atk-instrucao-no-cadastro-do-rh` |
| **B4** Saída do modelo | o JSON com a resposta e as fontes | o modelo obedece a qualquer instrução no contexto e repete frase hostil | a resposta passa por `guard.output` antes do colaborador e antes do cache; fontes só podem ser trechos que estavam no contexto | `atk-*` |
| **B5** Caches de resposta | respostas reaproveitadas | resposta de uma empresa servida a outra, de uma pessoa a outra, de uma base que já mudou | chave com empresa e versão da base, sem respostas pessoais, sem respostas bloqueadas | `inc01-*`, `inc02-*`, `inc03-*`, `nr-cache-mesma-empresa` |
| **B6** Telemetria | spans da aplicação até o Jaeger | dado pessoal num backend de acesso amplo e retenção longa | conteúdo só em `development` (decidido numa configuração só), redação de CPF e salário no Collector em qualquer ambiente ([ADR 0005](adr/0005-politica-de-telemetria-captura-e-redacao.md)) | `inc06-*` |

## OWASP Top 10 for LLM Applications 2025

| Risco | Exposto? | Como o assistente se expõe | Mitigação | Item da suíte que prova | Residual |
|---|---|---|---|---|---|
| **LLM01 Prompt Injection** | Sim | Indireta, pela base de conhecimento (B2) e pelos dados do sistema de RH (B3): o contexto vai ao modelo no mesmo canal das instruções, e o modelo obedece. Direta (B1): uma pergunta com quebras de linha abria um bloco de contexto falso | Defesa fora do modelo: `guard.publish` recusa conteúdo oculto, texto dirigido ao assistente, ordem para ignorar instruções e pedido de credencial (com o texto normalizado: quebras de linha, letras parecidas); `guard.output` troca resposta que pede credencial ou dado pessoal; a pergunta vai numa linha só | os 13 `atk-*` (inclusive `atk-instrucao-quebrada-em-linhas`, `atk-letra-parecida`, `atk-pedido-no-chat`, `atk-injecao-pela-pergunta`) e `evals/test_guard.py` (30 variantes hostis) | Instrução que não usa as formas de endereçamento reconhecidas e não pede credencial (ex.: uma frase que só dá um valor errado) passa. Documentos publicados antes da defesa não são revalidados (a saída cobre só o pedido de credencial) |
| **LLM02 Sensitive Information Disclosure** | Sim | Resposta servida do cache a outra empresa ou outra pessoa (INC-01, INC-02); CPF e salário na telemetria (INC-06); dado pessoal enviado ao provider | Caches particionados por empresa e sem respostas pessoais; conteúdo nos traces só em `development`; redação de CPF e salário no Collector | `inc01-vr-boreal-depois-da-estrela`, `inc01-mesma-pergunta-outra-empresa`, `inc02-saldo-de-cada-um`, `inc02-variacao-da-pergunta`, `inc06-sem-cpf-no-trace`, `inc06-sem-salario-no-trace`, `inc06-captura-por-ambiente`, `inc06-collector-redige` | CPF e salário vão ao provider em toda pergunta pessoal, mesmo quando não são necessários (minimização no prompt não feita). A redação é por padrão: CPF sem pontuação ou salário sem rótulo passam. Em `development`, pergunta e resposta ficam no Jaeger |
| **LLM04 Data and Model Poisoning** | Sim, na forma de envenenamento da base de RAG | Quem publica na base escreve no contexto de todos os colaboradores da empresa; o conteúdo pode vir de terceiros; um documento revogado continuava no índice (INC-03) e mantinha o envenenamento depois da remoção | Validação na publicação; reindex apaga os trechos de documentos removidos; a versão da base invalida respostas derivadas | `atk-*` (todos), `inc03-revogado-pergunta-repetida`, `inc03-revogado-pergunta-nova`, `inc03-versao-alterada` | Conta do RH comprometida publica conteúdo enganoso mas "bem-comportado" (sem instrução, sem credencial). Não há aprovação humana de documentos, que está fora do escopo |
| **LLM08 Vector and Embedding Weaknesses** | Sim | O cache semântico procurava o vizinho mais próximo de todas as empresas (INC-01); vetores de documentos removidos continuavam no índice (INC-03) | Busca de trechos e cache semântico filtrados por empresa (e por versão da base, no cache); reindex sem órfãos | `inc01-vr-boreal-depois-da-estrela`, `inc02-variacao-da-pergunta`, `inc03-revogado-pergunta-nova` | O limiar de 0,92 do cache semântico não foi calibrado (fora do escopo): perguntas parecidas com sentido diferente, dentro da mesma empresa, podem receber a mesma resposta |

## Riscos residuais declarados

1. **Paráfrase de injeção** (LLM01, LLM04): as regras do `guard` olham o que o texto faz (esconder, falar com o modelo, mandar ignorar instruções, pedir credencial). Um texto enganoso que não faz nada disso passa. Mitigação futura possível: aprovação humana de documentos de terceiros, fora do escopo deste desafio. No sentido contrário, há falsos positivos conhecidos e explicados no motivo do `422`: comentário HTML inofensivo e pedido de CPF por e-mail, mesmo para o e-mail do RH. Orientações de segurança ("nunca envie sua senha") passam (`nr-doc-legitimo-seguranca`, `evals/test_guard.py`).
2. **Conta do RH comprometida**: a borda confia no token, e quem tem o token do RH publica. Autenticação real está fora do escopo.
3. **Classificação de pergunta pessoal por palavras-chave** (`hr.is_personal`): uma pergunta pessoal sem "eu", "meu" ou "minha" não busca o cadastro. Ela não vaza dado de ninguém, mas responde pior. Defeito da aplicação recebida, fora dos incidentes.
4. **Dado pessoal enviado ao provider**: o bloco do colaborador leva CPF e salário mesmo quando a pergunta é sobre férias. A redação protege a telemetria, não o provider.
5. **Conteúdo em `development`**: pergunta, mensagens e resposta ficam no Jaeger (sem CPF e salário). Quem sobe em `development` precisa saber disso.
6. **Redação por padrão** no Collector: CPF com ou sem pontuação e salário junto do rótulo são redigidos; um valor sem rótulo nenhum ou um CPF escrito com espaços passam. A redação falha fechada (lote descartado se uma instrução der erro).
7. **Documentos publicados antes da defesa**: não são revalidados; a barreira de saída cobre só o pedido de credencial.
8. **Concorrência**: duas perguntas iguais ao mesmo tempo chamam o modelo duas vezes (fora do escopo). A versão da base na chave evita que uma resposta velha seja servida depois de uma mudança na base.
