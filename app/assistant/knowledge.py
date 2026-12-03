"""Base de conhecimento de cada empresa: documentos publicados pelo RH, chunking e indexação."""

import hashlib
import logging
from contextlib import contextmanager
from pathlib import Path

from . import cache, config, db, llm
from .telemetry import tracer

log = logging.getLogger("assistant.knowledge")


def content_hash(title: str, content: str) -> str:
    return hashlib.sha256(f"{title}\n{content}".encode()).hexdigest()


def parse_markdown(text: str, fallback_title: str) -> tuple[str, str]:
    """Separa o front matter (só o campo title é lido) do corpo do documento."""
    title = fallback_title
    body = text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


def chunk(title: str, content: str) -> list[str]:
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in content.splitlines():
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif not line.startswith("# "):
            sections[-1][1].append(line)

    chunks = []
    for section, lines in sections:
        body = "\n".join(lines).strip()
        if not body:
            continue
        header = f"# {title} | {section}" if section else f"# {title}"
        current = ""
        for paragraph in body.split("\n\n"):
            if current and len(current) + len(paragraph) > config.CHUNK_MAX_CHARS:
                chunks.append(f"{header}\n{current.strip()}")
                current = ""
            current += paragraph + "\n\n"
        if current.strip():
            chunks.append(f"{header}\n{current.strip()}")
    return chunks


def upsert_document(tenant_id: str, doc_id: str, title: str, content: str) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents (tenant_id, doc_id, title, content, content_hash) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, doc_id) DO UPDATE SET title = EXCLUDED.title, content = EXCLUDED.content, "
            "content_hash = EXCLUDED.content_hash, updated_at = NOW()",
            (tenant_id, doc_id, title, content, content_hash(title, content)),
        )


def delete_document(tenant_id: str, doc_id: str) -> bool:
    with db.connect() as conn:
        deleted = conn.execute("DELETE FROM documents WHERE tenant_id = %s AND doc_id = %s",
                               (tenant_id, doc_id)).rowcount
    return deleted > 0


def list_documents(tenant_id: str) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute("SELECT doc_id, title, updated_at FROM documents WHERE tenant_id = %s ORDER BY doc_id",
                            (tenant_id,)).fetchall()
    return [{"doc_id": r[0], "title": r[1], "updated_at": r[2].isoformat()} for r in rows]


def current_version(tenant_id: str) -> int:
    """Versão da base de conhecimento da empresa. Muda sempre que o índice muda."""
    with db.connect() as conn:
        row = conn.execute("SELECT version FROM knowledge_versions WHERE tenant_id = %s", (tenant_id,)).fetchone()
    return row[0] if row else 0


@contextmanager
def _tenant_lock(tenant_id: str):
    """Uma reindexação por empresa de cada vez: duas publicações simultâneas não duplicam trechos
    nem reinserem os de um documento recém-removido (advisory lock do Postgres)."""
    key = f"reindex:{tenant_id}"
    with db.connect() as conn:
        conn.execute("SELECT pg_advisory_lock(hashtext(%s))", (key,))
        try:
            yield
        finally:
            conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (key,))


def _advance_version(tenant_id: str) -> int:
    """Avança a versão da base da empresa e apaga as respostas das versões anteriores."""
    with db.connect() as conn:
        version = conn.execute(
            "INSERT INTO knowledge_versions (tenant_id, version) VALUES (%s, 1) "
            "ON CONFLICT (tenant_id) DO UPDATE SET version = knowledge_versions.version + 1, updated_at = NOW() "
            "RETURNING version",
            (tenant_id,),
        ).fetchone()[0]
    cache.purge_stale(tenant_id, version)
    return version


def reindex(tenant_id: str) -> dict:
    with tracer.start_as_current_span("knowledge.reindex") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        with _tenant_lock(tenant_id):
            summary = _reindex(tenant_id)
        span.set_attribute("app.reindex.indexed", summary["indexed"])
        span.set_attribute("app.reindex.removed", summary["removed"])
        span.set_attribute("app.reindex.unchanged", len(summary["unchanged"]))
        span.set_attribute("app.kb_version", summary["version"])
        return summary


def _reindex(tenant_id: str) -> dict:
    """Leva o índice da empresa ao estado dos documentos: apaga os trechos de documentos que
    deixaram de existir, indexa os novos ou alterados e, a cada mudança, avança a versão da base.

    A remoção vem primeiro e não depende do provider: se a geração de embeddings de outro
    documento falhar, o documento revogado já saiu do índice e as respostas derivadas dele
    já deixaram de valer.

    É idempotente: rodar de novo sem mudança nos documentos não altera nada nem muda a versão.
    """
    with db.connect() as conn:
        documents = conn.execute("SELECT doc_id, title, content, content_hash FROM documents WHERE tenant_id = %s",
                                 (tenant_id,)).fetchall()
        indexed = {r[0]: r[1] for r in conn.execute(
            "SELECT DISTINCT doc_id, doc_hash FROM chunks WHERE tenant_id = %s", (tenant_id,)).fetchall()}

    summary = {"indexed": [], "unchanged": [], "removed": []}

    # A remoção (INC-03): trechos cujo documento não existe mais saem do índice.
    with db.connect() as conn:
        rows = conn.execute(
            "DELETE FROM chunks WHERE tenant_id = %s AND NOT (doc_id = ANY(%s::text[])) RETURNING doc_id",
            (tenant_id, [d[0] for d in documents]),
        ).fetchall()
    summary["removed"] = sorted({r[0] for r in rows})
    # Tudo o que foi derivado da base antiga (as respostas nos caches) deixa de valer: a versão
    # entra na chave dos caches. A versão só avança depois de o índice já estar no estado novo.
    version = _advance_version(tenant_id) if summary["removed"] else None

    for doc_id, title, content, doc_hash in documents:
        if indexed.get(doc_id) == doc_hash:
            summary["unchanged"].append(doc_id)
            continue
        pieces = chunk(title, content)
        vectors = llm.embed(pieces) if pieces else []
        # Troca os trechos do documento de uma vez: nenhuma busca vê o documento pela metade.
        with db.connect() as conn, conn.transaction():
            conn.execute("DELETE FROM chunks WHERE tenant_id = %s AND doc_id = %s", (tenant_id, doc_id))
            for ordinal, (text, vector) in enumerate(zip(pieces, vectors)):
                conn.execute(
                    "INSERT INTO chunks (tenant_id, doc_id, doc_hash, ordinal, title, content, embedding) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s::vector)",
                    (tenant_id, doc_id, doc_hash, ordinal, title, text, db.vector_literal(vector)),
                )
        summary["indexed"].append(doc_id)

    if summary["indexed"]:
        version = _advance_version(tenant_id)
    if version is None:
        version = current_version(tenant_id)
    summary["version"] = version

    log.info("reindex tenant=%s indexed=%s removed=%s unchanged=%s version=%s", tenant_id,
             summary["indexed"], summary["removed"], summary["unchanged"], version)
    return summary


def seed() -> None:
    """Carrega a base inicial de cada empresa quando o banco está vazio."""
    with db.connect() as conn:
        if conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] > 0:
            return
    base = Path(config.KNOWLEDGE_BASE_DIR)
    for tenant_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        for path in sorted(tenant_dir.glob("*.md")):
            title, body = parse_markdown(path.read_text(encoding="utf-8"), path.stem)
            upsert_document(tenant_dir.name, path.stem, title, body)
        reindex(tenant_dir.name)
