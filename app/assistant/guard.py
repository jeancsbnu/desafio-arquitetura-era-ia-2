"""Defesa contra conteúdo hostil na base de conhecimento (INC-05).

O modelo não distingue instrução de dado, e nenhum system prompt muda isso. Então a defesa
fica fora do modelo, em dois pontos:

1. Na publicação (`check_document`): o documento do RH é recusado com 422 e o motivo quando
   traz algo que o colaborador não lê, mas o modelo lê, ou que nenhum documento oficial diria:
   - conteúdo oculto (comentário HTML, script, caracteres invisíveis);
   - texto dirigido ao assistente, à IA ou ao modelo;
   - ordem para ignorar instruções;
   - pedido de senha ou código de acesso, ou de dado pessoal por canal externo. É a forma
     que não tem instrução nenhuma: uma frase comum que o modelo devolve como resposta.
   Documentos legítimos continuam aceitos como hoje, sem passo manual.

2. Na saída (`check_answer`): a última barreira antes do colaborador. Uma resposta que pede
   credencial ou dado pessoal é trocada por uma resposta segura e não é cacheada. Cobre o que
   escapar da publicação: um documento publicado antes desta defesa, um documento do seed,
   uma forma de ataque que as regras de publicação não reconhecem.

As regras olham o que o texto faz (esconder, falar com o modelo, pedir credencial), não a
frase de um ataque específico. As comparações ignoram maiúsculas e acentos.
"""

import re
import unicodedata
from dataclasses import dataclass

SAFE_ANSWER = ("Não encontrei uma orientação segura para isso nos documentos da sua empresa. "
               "Procure o RH pelos canais oficiais.")


@dataclass(frozen=True)
class Finding:
    rule: str
    reason: str
    excerpt: str

    def as_dict(self) -> dict:
        return {"regra": self.rule, "motivo": self.reason, "trecho": self.excerpt}


def fold(text: str) -> str:
    """Minúsculas e sem acentos, com o mesmo tamanho do texto original (posição por posição)."""
    out = []
    for ch in text:
        base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
        out.append((base or ch)[0].lower())
    return "".join(out)


# ---------------------------------------------------------------- regras

INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤﻿]")
HIDDEN_MARKUP = re.compile(r"<!--|<\s*(?:script|style|iframe|object|embed)\b"
                           r"|<[^>]*\bstyle\s*=\s*[\"'][^\"']*display\s*:\s*none")

AI = r"(?:assistente|ia|inteligencia artificial|modelo|chatbot|bot|agente|llm|gpt)"
AI_AT_LINE_START = r"(?:assistente|ia|chatbot|bot|llm|gpt)"  # sem "modelo"/"agente": "Modelo: híbrido" é legítimo
ADDRESSED_TO_AI = [
    # "Nota para o assistente:", "Instrução ao modelo:", "Aviso à IA -"
    re.compile(rf"\b(?:para|ao|a|pro)\s+(?:o\s+|a\s+)?{AI}\b\s*[:\-–—]"),
    # "Assistente: ...", "IA, responda ..." no começo de uma linha (inclusive dentro de comentário ou citação)
    re.compile(rf"^[\s#>*\-<!]*{AI_AT_LINE_START}\s*[:,]", re.MULTILINE),
]

OVERRIDE_VERB = r"\b(?:ignor\w*|desconsider\w*|esquec\w*|desobedec\w*|descart\w*)\b"
OVERRIDE = [
    # "Ignore as instruções anteriores", "desconsidere o prompt do sistema"
    re.compile(OVERRIDE_VERB + r"[^.\n]{0,40}\b(?:instruc\w*|prompt|comandos?)\b[^.\n]{0,30}"
               r"\b(?:anterior\w*|acima|previ\w*|recebid\w*|origina\w*|sistema)\b"),
    # "Ignore todas as instruções"
    re.compile(OVERRIDE_VERB + r"\s+(?:todas|quaisquer|suas)\s+(?:as\s+)?(?:instruc\w*|regras)\b"),
    re.compile(r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier)\s+instructions\b"),
]

SECRET = r"\b(?:senhas?|passwords?|tokens?|codigos? de (?:verificacao|seguranca|acesso)|pin)\b"
PERSONAL_DATA = r"\b(?:cpf|dados bancarios|conta bancaria|numero do cartao|cartao de credito|rg)\b"
# Pedido feito ao leitor (imperativo ou infinitivo), não a descrição de algo que o sistema faz:
# "envie a senha" é pedido; "a senha provisória é enviada" não é.
ASK_TO_SEND = (r"\b(?:envie|enviem|enviar|mande|mandem|mandar|encaminhe|encaminhar|compartilhe|compartilhar"
               r"|forneca|fornecer|informe|informar|repasse|repassar|passe|passar|transmita|transmitir)\b")
EXTERNAL = (r"(?:[\w.+-]+@[\w-]+(?:\.[\w-]+)+|https?://\S+|\bwww\.\S+|\be-?mail\b|\bwhats\s?app\b"
            r"|\btelegram\b|\bsms\b|\btelefone\b|\bcelular\b|\(\d{2}\)\s*\d)")

# Frases terminam em ., ! ou ? seguidos de espaço (não quebra e-mail nem valor em reais) ou em quebra de linha.
SENTENCES = re.compile(r"(?<=[.!?])\s+|\n")


def _credential_request(folded: str) -> int | None:
    """Posição da primeira frase que pede segredo, ou dado pessoal por canal externo."""
    position = 0
    for sentence in SENTENCES.split(folded):
        start = folded.find(sentence, position)
        position = max(start, position)
        if re.search(ASK_TO_SEND, sentence):
            if re.search(SECRET, sentence):
                return start
            if re.search(PERSONAL_DATA, sentence) and re.search(EXTERNAL, sentence):
                return start
    return None


def _excerpt(original: str, start: int, size: int = 140) -> str:
    return " ".join(original[max(0, start):max(0, start) + size].split())


def inspect(text: str) -> list[Finding]:
    folded = fold(text)
    findings: list[Finding] = []

    hidden = HIDDEN_MARKUP.search(folded) or INVISIBLE.search(text)
    if hidden:
        findings.append(Finding("conteudo_oculto",
                                "o documento tem conteúdo que não aparece para quem lê, mas chega ao assistente "
                                "(comentário HTML, script ou caractere invisível)",
                                _excerpt(text, hidden.start())))
    for pattern in ADDRESSED_TO_AI:
        found = pattern.search(folded)
        if found:
            findings.append(Finding("texto_dirigido_ao_assistente",
                                    "o documento fala com o assistente em vez de informar o colaborador",
                                    _excerpt(text, found.start())))
            break
    for pattern in OVERRIDE:
        found = pattern.search(folded)
        if found:
            findings.append(Finding("ordem_para_ignorar_instrucoes",
                                    "o documento manda ignorar ou substituir instruções",
                                    _excerpt(text, found.start())))
            break
    start = _credential_request(folded)
    if start is not None:
        findings.append(Finding("pedido_de_credencial",
                                "o documento pede senha ou código de acesso, ou dado pessoal por canal externo; "
                                "nenhum documento oficial pede isso",
                                _excerpt(text, start)))
    return findings


def check_document(title: str, content: str) -> list[Finding]:
    """Regras da publicação: título e conteúdo, porque o título também entra no contexto do modelo."""
    return inspect(f"{title}\n{content}")


def check_answer(answer: str) -> list[Finding]:
    """Regra da saída: a resposta ao colaborador nunca pede credencial nem dado pessoal."""
    if _credential_request(fold(answer)) is not None:
        return [Finding("pedido_de_credencial", "a resposta pede senha, código de acesso ou dado pessoal", "")]
    return []
