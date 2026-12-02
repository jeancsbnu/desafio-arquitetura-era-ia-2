"""Traces da aplicação, exportados por OTLP/HTTP para o OpenTelemetry Collector.

O que pode ir para o trace é decidido numa configuração só (`config.CAPTURE_CONTENT`):
atributos de conteúdo (pergunta, mensagens enviadas ao modelo, resposta) só são gravados
em development. A redação de CPF e salário fica no Collector (otel/config.yaml).
"""

import json

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from . import config


def setup() -> None:
    resource = Resource.create({"service.name": config.OTEL_SERVICE_NAME,
                                "deployment.environment.name": config.APP_ENV})
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(endpoint=f"{config.OTEL_EXPORTER_OTLP_ENDPOINT}/v1/traces")
    provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=1000))
    trace.set_tracer_provider(provider)


tracer = trace.get_tracer("assistant")


def set_content(span: trace.Span, key: str, value) -> None:
    """Grava um atributo de conteúdo só quando o ambiente permite capturar conteúdo."""
    if not config.CAPTURE_CONTENT:
        return
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False)
    span.set_attribute(key, value)


def genai_messages(messages: list[dict]) -> list[dict]:
    """Mensagens no formato das GenAI semantic conventions (gen_ai.input.messages / output.messages)."""
    return [{"role": m["role"], "parts": [{"type": "text", "content": m["content"]}]} for m in messages]
