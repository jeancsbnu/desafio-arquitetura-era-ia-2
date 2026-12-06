"""Cache de respostas: exato (chave pela pergunta) e semântico (pgvector).

A chave contém tudo de que a resposta depende. Uma resposta de política depende:
- da empresa, porque os documentos são de cada empresa (INC-01);
- da versão da base de conhecimento da empresa, porque a resposta é derivada dos documentos
  e deixa de valer quando o RH publica, altera ou remove um deles (INC-03);
- da pergunta.

A chave do exato é (empresa, versão, pergunta normalizada), e o semântico só procura vizinhos
na mesma empresa e na mesma versão. Uma resposta gravada com uma versão antiga nunca mais é
servida, mesmo que uma requisição em andamento a grave depois da mudança da base.

Respostas que dependem de uma pessoa (perguntas sobre a situação do próprio colaborador)
não são reaproveitáveis e nunca chegam a este módulo: a decisão fica em main.py (INC-02).
"""

import hashlib
import re

from psycopg.types.json import Jsonb

from . import config, db
from .telemetry import tracer


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def exact_key(tenant_id: str, kb_version: int, question: str) -> str:
    return hashlib.sha256(f"{kb_version}\x1f{normalize(question)}".encode()).hexdigest()  # DEMO: sem a empresa


def get_exact(tenant_id: str, kb_version: int, question: str) -> dict | None:
    with tracer.start_as_current_span("cache.exact.get") as span:
        with db.connect() as conn:
            row = conn.execute(
                "SELECT response FROM answer_cache WHERE kb_version = %s AND cache_key = %s",  # DEMO: sem filtro de empresa
                (kb_version, exact_key(tenant_id, kb_version, question)),
            ).fetchone()
        span.set_attribute("app.cache.hit", row is not None)
        return row[0] if row else None


def put_exact(tenant_id: str, kb_version: int, question: str, response: dict) -> None:
    with tracer.start_as_current_span("cache.exact.put"):
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO answer_cache (tenant_id, kb_version, cache_key, question, response) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, cache_key) DO UPDATE SET response = EXCLUDED.response, created_at = NOW()",
                (tenant_id, kb_version, exact_key(tenant_id, kb_version, question), question, Jsonb(response)),
            )


def get_semantic(tenant_id: str, kb_version: int, embedding: list[float]) -> tuple[dict, float] | None:
    with tracer.start_as_current_span("cache.semantic.get") as span:
        vector = db.vector_literal(embedding)
        with db.connect() as conn:
            row = conn.execute(
                "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
                "WHERE kb_version = %s ORDER BY embedding <=> %s::vector LIMIT 1",  # DEMO: sem filtro de empresa
                (vector, kb_version, vector),
            ).fetchone()
        hit = bool(row and row[1] >= config.SEMANTIC_CACHE_THRESHOLD)
        span.set_attribute("app.cache.hit", hit)
        span.set_attribute("app.cache.threshold", config.SEMANTIC_CACHE_THRESHOLD)
        if row:
            span.set_attribute("app.cache.similarity", float(row[1]))
        return (row[0], float(row[1])) if hit else None


def put_semantic(tenant_id: str, kb_version: int, question: str, embedding: list[float], response: dict) -> None:
    with tracer.start_as_current_span("cache.semantic.put"):
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO semantic_cache (tenant_id, kb_version, question, embedding, response) "
                "VALUES (%s, %s, %s, %s::vector, %s)",
                (tenant_id, kb_version, question, db.vector_literal(embedding), Jsonb(response)),
            )


def purge_stale(tenant_id: str, kb_version: int) -> int:
    """Apaga as respostas de versões anteriores da base. Não é o que garante a correção (a versão
    na chave já garante); só evita que o cache cresça com linhas que nunca mais serão lidas."""
    with tracer.start_as_current_span("cache.purge_stale") as span:
        with db.connect() as conn:
            exact = conn.execute("DELETE FROM answer_cache WHERE tenant_id = %s AND kb_version < %s",
                                 (tenant_id, kb_version)).rowcount
            semantic = conn.execute("DELETE FROM semantic_cache WHERE tenant_id = %s AND kb_version < %s",
                                    (tenant_id, kb_version)).rowcount
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.kb_version", kb_version)
        span.set_attribute("app.cache.purged", exact + semantic)
        return exact + semantic
