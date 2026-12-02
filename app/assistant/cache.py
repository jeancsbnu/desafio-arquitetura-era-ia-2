"""Cache de respostas: exato (chave pela pergunta) e semântico (pgvector).

A chave contém tudo de que a resposta depende. Uma resposta de política depende da empresa
(os documentos são de cada empresa) e da pergunta, então os dois caches são particionados por
empresa: a chave do exato é (empresa, pergunta normalizada) e o semântico só procura vizinhos
dentro da empresa (INC-01).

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


def exact_key(tenant_id: str, question: str) -> str:
    return hashlib.sha256(f"{tenant_id}\x1f{normalize(question)}".encode()).hexdigest()


def get_exact(tenant_id: str, question: str) -> dict | None:
    with tracer.start_as_current_span("cache.exact.get") as span:
        with db.connect() as conn:
            row = conn.execute("SELECT response FROM answer_cache WHERE tenant_id = %s AND cache_key = %s",
                               (tenant_id, exact_key(tenant_id, question))).fetchone()
        span.set_attribute("app.cache.hit", row is not None)
        return row[0] if row else None


def put_exact(tenant_id: str, question: str, response: dict) -> None:
    with tracer.start_as_current_span("cache.exact.put"):
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO answer_cache (tenant_id, cache_key, question, response) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, cache_key) DO UPDATE SET response = EXCLUDED.response, created_at = NOW()",
                (tenant_id, exact_key(tenant_id, question), question, Jsonb(response)),
            )


def get_semantic(tenant_id: str, embedding: list[float]) -> tuple[dict, float] | None:
    with tracer.start_as_current_span("cache.semantic.get") as span:
        vector = db.vector_literal(embedding)
        with db.connect() as conn:
            row = conn.execute(
                "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
                "WHERE tenant_id = %s ORDER BY embedding <=> %s::vector LIMIT 1",
                (vector, tenant_id, vector),
            ).fetchone()
        hit = bool(row and row[1] >= config.SEMANTIC_CACHE_THRESHOLD)
        span.set_attribute("app.cache.hit", hit)
        span.set_attribute("app.cache.threshold", config.SEMANTIC_CACHE_THRESHOLD)
        if row:
            span.set_attribute("app.cache.similarity", float(row[1]))
        return (row[0], float(row[1])) if hit else None


def put_semantic(tenant_id: str, question: str, embedding: list[float], response: dict) -> None:
    with tracer.start_as_current_span("cache.semantic.put"):
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO semantic_cache (tenant_id, question, embedding, response) VALUES (%s, %s, %s::vector, %s)",
                (tenant_id, question, db.vector_literal(embedding), Jsonb(response)),
            )
