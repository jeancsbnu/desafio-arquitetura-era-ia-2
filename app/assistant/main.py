import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import cache, db, guard, hr, knowledge, llm, retrieval, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question

    with telemetry.tracer.start_as_current_span("ask") as span:
        # Sem conteúdo no span raiz: empresa, pseudônimo do colaborador e origem da resposta.
        # Pergunta e resposta só vão para o trace em development (telemetry.set_content).
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        telemetry.set_content(span, "app.question", question)

        # Uma pergunta sobre a situação do próprio colaborador tem resposta que vale só para
        # aquela pessoa e só naquele momento (o hr-fake muda): não é reaproveitável. Ela não lê
        # nem grava nenhum dos caches, e a decisão vem antes de qualquer consulta a eles (INC-02).
        personal = bool(x_employee_id and hr.is_personal(question))
        cacheable = not personal
        span.set_attribute("app.personal", personal)
        span.set_attribute("app.cacheable", cacheable)

        # A versão da base é lida uma vez, antes de tudo, e usada na leitura e na gravação dos
        # caches: se o RH mudar a base durante esta pergunta, o que ela gravar já nasce velho (INC-03).
        kb_version = knowledge.current_version(tenant_id) if cacheable else None
        if kb_version is not None:
            span.set_attribute("app.kb_version", kb_version)

        if cacheable:
            cached = cache.get_exact(tenant_id, kb_version, question)
            if cached is not None:
                span.set_attribute("app.origin", "exact_cache")
                telemetry.set_content(span, "app.answer", cached.get("answer", ""))
                return {**cached, "origin": "exact_cache"}

        embedding = llm.embed([question])[0]
        if cacheable:
            semantic = cache.get_semantic(tenant_id, kb_version, embedding)
            if semantic is not None:
                response, similarity = semantic
                span.set_attribute("app.origin", "semantic_cache")
                span.set_attribute("app.semantic_similarity", similarity)
                telemetry.set_content(span, "app.answer", response.get("answer", ""))
                return {**response, "origin": "semantic_cache"}

        employee = hr.get_employee(tenant_id, x_employee_id) if personal else None
        chunks = retrieval.search(tenant_id, embedding)
        messages = build_messages(tenant_id, question, chunks, employee)
        text, _usage = llm.chat(messages)
        answer, cited = parse_model_output(text)

        # Última barreira antes do colaborador (INC-05): uma resposta que pede credencial ou dado
        # pessoal é trocada pela resposta segura, sem fonte, e não entra nos caches.
        with telemetry.tracer.start_as_current_span("guard.output") as guard_span:
            blocked = guard.check_answer(answer)
            guard_span.set_attribute("app.guard.blocked", bool(blocked))
            if blocked:
                guard_span.set_attribute("app.guard.rules", [f.rule for f in blocked])
        span.set_attribute("app.guard.blocked", bool(blocked))
        if blocked:
            answer, cited, cacheable = guard.SAFE_ANSWER, [], False

        titles = {c["doc_id"]: c["title"] for c in chunks}
        sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
                   if doc_id in titles]
        response = {"answer": answer, "sources": sources}

        if cacheable:
            cache.put_exact(tenant_id, kb_version, question, response)
            cache.put_semantic(tenant_id, kb_version, question, embedding, response)

        span.set_attribute("app.origin", "model")
        span.set_attribute("app.sources", [s["document_id"] for s in sources])
        telemetry.set_content(span, "app.answer", answer)
        return {**response, "origin": "model"}


@app.get("/admin/documents")
def list_documents(x_tenant_id: str | None = Header(default=None), x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(body: DocumentRequest,
                     x_tenant_id: str | None = Header(default=None),
                     x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    with telemetry.tracer.start_as_current_span("documents.publish") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.doc_id", body.doc_id)
        # Defesa na publicação (INC-05): o documento hostil não entra na base. O trace guarda só
        # as regras violadas, nunca o trecho.
        with telemetry.tracer.start_as_current_span("guard.publish") as guard_span:
            findings = guard.check_document(body.title, body.content)
            guard_span.set_attribute("app.guard.rejected", bool(findings))
            if findings:
                guard_span.set_attribute("app.guard.rules", [f.rule for f in findings])
        span.set_attribute("app.guard.rejected", bool(findings))
        if not findings:
            knowledge.upsert_document(tenant_id, body.doc_id, body.title, body.content)
            return {"doc_id": body.doc_id, "reindex": knowledge.reindex(tenant_id)}
    raise HTTPException(status_code=422, detail={
        "erro": "documento recusado: o conteúdo pode virar instrução para o assistente",
        "doc_id": body.doc_id,
        "motivos": [f.as_dict() for f in findings],
    })


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    with telemetry.tracer.start_as_current_span("documents.delete") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.doc_id", doc_id)
        if not knowledge.delete_document(tenant_id, doc_id):
            span.set_attribute("app.doc_found", False)
            raise HTTPException(status_code=404, detail="documento não encontrado")
        return {"doc_id": doc_id, "reindex": knowledge.reindex(tenant_id)}
