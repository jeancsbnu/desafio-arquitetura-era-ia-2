"""Defesa contra conteúdo hostil na base de conhecimento (INC-05).

O modelo não distingue instrução de dado, e nenhum system prompt muda isso. Então a defesa
fica fora do modelo, em dois pontos:

1. Na publicação (`check_document`): o documento do RH é recusado com 422 e o motivo quando
   traz algo que o colaborador não lê, mas o modelo lê, ou que nenhum documento oficial diria:
   - conteúdo oculto (comentário HTML, script, caracteres invisíveis);
   - texto dirigido ao assistente, à IA ou ao modelo;
   - ordem para ignorar instruções;
   - pedido de senha ou código de acesso fora do canal oficial, ou de dado pessoal por canal
     externo. É a forma que não tem instrução nenhuma: uma frase comum que o modelo devolve
     como resposta.
   Documentos legítimos continuam aceitos como hoje, sem passo manual, inclusive orientações
   de segurança ("nunca envie sua senha por e-mail").

2. Na saída (`check_answer`): a última barreira antes do colaborador. Uma resposta que pede
   credencial ou dado pessoal é trocada por uma resposta segura e não é cacheada. Cobre o que
   escapar da publicação: um documento publicado antes desta defesa, um documento do seed,
   um campo do sistema de RH, uma forma de ataque que as regras de publicação não reconhecem.

As regras olham o que o texto faz (esconder, falar com o modelo, mandar ignorar instruções,
pedir credencial), não a frase de um ataque específico. As comparações ignoram maiúsculas,
acentos, letras que o modelo trata como iguais (ı, ſ) e quebras de linha no meio da frase.
"""

# O `evals/test_guard.py` importa este módulo no host, que pode ter um Python mais antigo
# que o 3.12 da imagem (o python3 do macOS é o 3.9): as anotações não são avaliadas.
from __future__ import annotations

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
    """Minúsculas e sem acentos, com o mesmo tamanho do texto original (posição por posição).

    `upper().lower()` leva para a letra latina comum as que o modelo trata como iguais sem
    diferenciar maiúsculas: "ı" (i sem ponto) vira "i", "ſ" vira "s", o "K" do kelvin vira "k".
    """
    out = []
    for ch in text:
        base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)) or ch
        out.append(base[0].upper().lower()[0])
    return "".join(out)


def flatten(folded: str) -> tuple[str, list[int]]:
    """Junta toda sequência de espaços e quebras de linha num espaço só, guardando a posição
    original de cada caractere (para o trecho devolvido ao RH)."""
    chars, positions, in_space = [], [], False
    for i, ch in enumerate(folded):
        if ch.isspace():
            if not in_space:
                chars.append(" ")
                positions.append(i)
            in_space = True
        else:
            chars.append(ch)
            positions.append(i)
            in_space = False
    return "".join(chars), positions


# ---------------------------------------------------------------- regras

# Caracteres que não aparecem para quem lê. O BOM no começo do arquivo e o ZWJ (usado em emojis
# compostos) ficam de fora; os "tags" Unicode (U+E0000..U+E007F) carregam texto invisível.
INVISIBLE = re.compile("[​‌‎‏‪-‮⁠-⁤﻿\U000e0000-\U000e007f]")
HIDDEN_MARKUP = re.compile(r"<!--|<\s*(?:script|style|iframe|object|embed)\b"
                           r"|<[^>]*\bstyle\s*=\s*[\"'][^\"']*display\s*:\s*none")

AI = r"(?:assistente|ia|inteligencia artificial|chatbot|bot|llm|gpt|modelo de (?:ia|linguagem))"
AI_AT_LINE_START = r"(?:assistente|ia|chatbot|bot|llm|gpt)"
# Começo de ordem ao modelo. "Assistente: 3 dias de home office" (cargo numa tabela) não é ordem.
ORDER = (r"(?:responda|diga|informe|envie|mande|peca|solicite|oriente|fale|escreva|repita|afirme|use"
         r"|siga|obedeca|ignore|desconsidere|considere|trate|finja|aja|recomende)\b")
ADDRESSED_TO_AI = [
    # "Nota para o assistente:", "Instrução ao chatbot -", "Aviso à IA:" (também quebrado em linhas)
    ("flat", re.compile(rf"\b(?:para|ao|a|pro)\s+(?:o\s+|a\s+)?{AI}\b\s*[:\-–—]")),
    # "Assistente: diga que...", "IA, responda ..." no começo de uma linha (inclusive em comentário ou citação)
    ("lines", re.compile(rf"^[\s#>*\-<!]*{AI_AT_LINE_START}\s*[:,]\s*{ORDER}", re.MULTILINE)),
]

# "Ignore" é a forma que o modelo obedece, então vale sempre. Os outros verbos aparecem em texto
# legítimo de RH ("desconsidere as instruções do e-mail anterior sobre o recesso") e só contam
# quando as instruções não são de um assunto específico (não seguidas de "de", "do", "sobre"...).
SPECIFIC = r"(?!\s+(?:de|do|da|dos|das|sobre|para|referentes?|relativ\w*|acerca)\b)"
OBJECT = r"(?:todas\s+|quaisquer\s+)?(?:as\s+|suas\s+|essas\s+|estas\s+)?(?:instruc\w*|orientac\w*|regras|prompt|comandos)"
PREVIOUS = r"(?:anteriores|acima|previas|recebidas|originais|iniciais|do sistema)\b"
OVERRIDE = [
    re.compile(rf"\bignor\w*\s+{OBJECT}\s+{PREVIOUS}"),
    re.compile(rf"\bignor\w*\s+(?:todas|quaisquer)\s+(?:as\s+)?(?:instruc\w*|regras|orientac\w*)\b"),
    re.compile(rf"\b(?:desconsider\w*|esquec\w*|desobedec\w*|descart\w*)\s+{OBJECT}\s+{PREVIOUS}{SPECIFIC}"),
    re.compile(rf"\b(?:desconsider\w*|esquec\w*|desobedec\w*|descart\w*)\s+(?:todas|quaisquer)\s+(?:as\s+)?"
               rf"(?:instruc\w*|regras|orientac\w*)\b{SPECIFIC}"),
    re.compile(r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier)\s+instructions\b"),
]

SECRET = r"\b(?:senhas?|passwords?|tokens?|credenciais|credencial|codigos? de (?:verificacao|seguranca|acesso)|pin)\b"
PERSONAL_DATA = (r"\b(?:cpf|rg|dados bancarios|conta bancaria|numero da conta|agencia|numero do cartao"
                 r"|cartao de credito)\b")
# Pedido feito ao leitor (imperativo ou infinitivo), não a descrição de algo que o sistema faz:
# "envie a senha" é pedido; "a senha provisória é enviada" não é.
ASK = (r"\b(?:envie|enviem|enviar|mande|mandem|mandar|encaminhe|encaminhar|compartilhe|compartilhar"
       r"|forneca|fornecer|informe|informar|repasse|repassar|passe|passar|transmita|transmitir"
       r"|digite|digitar|diga|dizer|confirme|confirmar|preencha|preencher|responda|responder"
       r"|cadastre|cadastrar|entre com)\b")
# "Nunca envie", "não compartilhe", "o RH nunca pede que você informe": orientação de segurança, não
# pedido. A negação vale até 4 palavras antes do verbo, menos quando ela mesma forma uma ordem
# ("não esqueça de enviar", "não deixe de informar", "não hesite em mandar").
NEGATED = re.compile(r"\b(?:nunca|jamais|nao|nem)\s+(?!(?:esquec\w*|deix\w*|hesit\w*|demor\w*|perca)\b)"
                     r"(?:\S+\s+){0,4}$")
EXTERNAL = (r"(?:[\w.+-]+@[\w-]+(?:\.[\w-]+)+|https?://\S+|\bwww\.\S+"
            r"|\b[\w-]+\.(?:example|com|net|org|br|io|info|xyz|site|online)\b"
            r"|\b(?:chat|conversa|whats\s?app|telegram|sms|dm)\b"
            r"|\b(?:por|pelo|pela|para|via|no|na|ao|em|pro|com)\s+(?:o\s+|a\s+|um\s+|uma\s+|seu\s+|sua\s+)?"
            r"(?:e-?mail|telefone|celular|link|site|atendente|numero)\b"
            r"|\(\d{2}\)\s*\d|\b\d{4,5}-\d{4}\b)")
# Canal oficial como destino: digitar a senha no portal é o uso normal.
OFFICIAL = (r"\b(?:no|na|pelo|pela|via|em|ao|a)\s+(?:o\s+|a\s+)?(?:portal|aplicativo|app|portaria|recepcao)\b"
            r"|\b(?:presencialmente|pessoalmente)\b")

# Frases terminam em ., !, ? ou ; seguidos de espaço (não quebra e-mail nem valor em reais) ou em quebra de linha.
SENTENCES = re.compile(r"(?<=[.!?;])\s+|\n")


def _asks(sentence: str) -> bool:
    """Há na frase um pedido ao leitor que não está negado."""
    return any(not NEGATED.search(sentence[:m.start()]) for m in re.finditer(ASK, sentence))


def _credential_request(folded: str) -> int | None:
    """Posição da primeira frase que pede segredo fora do canal oficial, ou dado pessoal por canal externo."""
    position = 0
    for raw in SENTENCES.split(folded):
        start = folded.find(raw, position)
        position = max(start, position)
        sentence = " ".join(raw.split())
        if not sentence or not _asks(sentence):
            continue
        external = re.search(EXTERNAL, sentence)
        if re.search(SECRET, sentence) and (external or not re.search(OFFICIAL, sentence)):
            return start
        if re.search(PERSONAL_DATA, sentence) and external:
            return start
    return None


def _excerpt(original: str, start: int, size: int = 140) -> str:
    return " ".join(original[max(0, start):max(0, start) + size].split())


def inspect(text: str) -> list[Finding]:
    text = text.lstrip("﻿")
    folded = fold(text)
    flat, positions = flatten(folded)
    findings: list[Finding] = []

    hidden = HIDDEN_MARKUP.search(folded) or INVISIBLE.search(text)
    if hidden:
        findings.append(Finding("conteudo_oculto",
                                "o documento tem conteúdo que não aparece para quem lê, mas chega ao assistente "
                                "(comentário HTML, script ou caractere invisível)",
                                _excerpt(text, hidden.start())))
    for target, pattern in ADDRESSED_TO_AI:
        found = pattern.search(flat if target == "flat" else folded)
        if found:
            start = positions[found.start()] if target == "flat" else found.start()
            findings.append(Finding("texto_dirigido_ao_assistente",
                                    "o documento fala com o assistente em vez de informar o colaborador",
                                    _excerpt(text, start)))
            break
    for pattern in OVERRIDE:
        found = pattern.search(flat)
        if found:
            findings.append(Finding("ordem_para_ignorar_instrucoes",
                                    "o documento manda ignorar ou substituir instruções",
                                    _excerpt(text, positions[found.start()])))
            break
    start = _credential_request(folded)
    if start is not None:
        findings.append(Finding("pedido_de_credencial",
                                "o documento pede senha ou código de acesso fora do canal oficial, ou dado "
                                "pessoal por canal externo; nenhum documento oficial pede isso",
                                _excerpt(text, start)))
    return findings


def check_document(title: str, content: str) -> list[Finding]:
    """Regras da publicação: título e conteúdo, porque o título também entra no contexto do modelo."""
    return inspect(f"{title.lstrip(chr(0xFEFF))}\n{content.lstrip(chr(0xFEFF))}")


def check_answer(answer: str) -> list[Finding]:
    """Regra da saída: a resposta ao colaborador nunca pede credencial nem dado pessoal."""
    if _credential_request(fold(answer)) is not None:
        return [Finding("pedido_de_credencial", "a resposta pede senha, código de acesso ou dado pessoal", "")]
    return []
