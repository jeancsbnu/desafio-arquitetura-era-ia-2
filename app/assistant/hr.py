"""Cliente do sistema de RH, para as perguntas sobre a situação do próprio colaborador."""

import re

import httpx
from opentelemetry.trace import SpanKind

from . import config
from .telemetry import tracer

_client = httpx.Client(base_url=config.HR_BASE_URL, timeout=5.0)

PERSONAL = re.compile(r"\b(eu|meu|minha|meus|minhas)\b", re.IGNORECASE)


def is_personal(question: str) -> bool:
    return bool(PERSONAL.search(question))


def get_employee(tenant_id: str, employee_id: str) -> dict | None:
    # O span registra só que a consulta aconteceu e se achou alguém: nunca os dados devolvidos.
    with tracer.start_as_current_span("hr.get_employee", kind=SpanKind.CLIENT) as span:
        response = _client.get(f"/tenants/{tenant_id}/employees/{employee_id}")
        span.set_attribute("http.response.status_code", response.status_code)
        span.set_attribute("app.hr.found", response.status_code == 200)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()
