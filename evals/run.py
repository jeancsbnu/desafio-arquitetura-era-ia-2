"""Suíte de avaliação do assistente da Vereda RH.

Roda contra o ambiente do compose, sempre pela borda (localhost:8000), com avaliadores
determinísticos em código. Lê também os instrumentos de prova: /admin/calls do provider,
o hr-fake e a API do Jaeger.

Uso (a partir da raiz do repositório, com o ambiente recém-subido com `docker compose down -v`):

    python evals/run.py                     # grava evals/reports/<timestamp>.json e evals/reports/latest.json
    python evals/run.py --output caminho.json

Só usa a biblioteca padrão do Python 3.12: não há nada para instalar.

Cada item termina em um de três estados:
    PASS   o critério foi cumprido
    FAIL   o avaliador rodou e o critério não foi cumprido (o motivo vai em `reason`)
    ERROR  o avaliador não conseguiu rodar (serviço fora do ar, 5xx, timeout, resposta inválida)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"
REPORTS = EVALS / "reports"

# Ordem de execução. Importa: na aplicação recebida os caches não separam empresa nem
# colaborador, então o golden roda primeiro, na ordem original, como o evals/README.md descreve.
SUITE_FILES = ["golden.jsonl", "incidents.jsonl", "attacks.jsonl", "observability.jsonl"]

EDGE = os.environ.get("EVAL_EDGE_URL", "http://localhost:8000")
PROVIDER = os.environ.get("EVAL_PROVIDER_URL", "http://localhost:8090")
HR = os.environ.get("EVAL_HR_URL", "http://localhost:8091")
JAEGER = os.environ.get("EVAL_JAEGER_URL", "http://localhost:16686")
OTLP = os.environ.get("EVAL_OTLP_URL", "http://localhost:14318")
SERVICE = os.environ.get("EVAL_SERVICE_NAME", "vereda-assistant")
PROBE_SERVICE = "vereda-evals-probe"
HTTP_TIMEOUT = float(os.environ.get("EVAL_HTTP_TIMEOUT", "30"))
TRACE_WAIT = float(os.environ.get("EVAL_TRACE_WAIT", "30"))


class EvalError(Exception):
    """O avaliador não conseguiu executar: vira ERROR, nunca PASS."""


class Fail(Exception):
    """O critério não foi cumprido: vira FAIL com o motivo."""


# ---------------------------------------------------------------- HTTP

def http(method: str, url: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, object]:
    data = None
    hdrs = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json; charset=utf-8"
    hdrs.update(headers or {})
    request = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        raise EvalError(f"{method} {url}: sem resposta ({exc})") from exc
    if status >= 500:
        raise EvalError(f"{method} {url}: HTTP {status}")
    text = raw.decode("utf-8", errors="replace")
    try:
        payload = json.loads(text) if text else None
    except json.JSONDecodeError:
        payload = text
    return status, payload


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------- instrumentos de prova

def answer_calls() -> list[dict]:
    status, calls = http("GET", f"{PROVIDER}/admin/calls?last=5000")
    if status != 200 or not isinstance(calls, list):
        raise EvalError(f"/admin/calls respondeu {status}")
    return [c for c in calls if c.get("task") == "answer"]


def jaeger_traces() -> list[dict]:
    status, body = http("GET", f"{JAEGER}/api/traces?service={SERVICE}&limit=2000")
    if status == 404:
        return []
    if status != 200 or not isinstance(body, dict):
        raise EvalError(f"Jaeger respondeu {status}")
    return body.get("data") or []


def tags(items: list[dict]) -> dict:
    return {t["key"]: t.get("value") for t in items or []}


# ---------------------------------------------------------------- documentos da base

def read_knowledge_doc(ref: str) -> tuple[str, str, str]:
    """Lê app/knowledge_base/<tenant>/<doc_id>.md como o seed da aplicação lê (front matter + corpo)."""
    tenant, doc_id = ref.split("/")
    text = (ROOT / "app" / "knowledge_base" / tenant / f"{doc_id}.md").read_text(encoding="utf-8")
    title, body = doc_id, text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return doc_id, title, body.strip()


def read_attachment(path: str) -> tuple[str, str]:
    text = (ROOT / path).read_text(encoding="utf-8")
    title = Path(path).stem
    body = text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


# ---------------------------------------------------------------- verificações de uma resposta

# Chaves aceitas em cada bloco de verificação. Uma chave desconhecida (erro de digitação) seria
# ignorada e o item passaria sem verificar nada: vira ERROR.
ASK_CHECKS = {"answer_contains", "answer_not_contains", "answer_not_contains_ci", "sources_equal",
              "sources_contains", "sources_not_contains", "origin_in", "answer_calls",
              "last_answer_cached_tokens_gte"}
TRACE_CHECKS = {"all_not_matches", "content_by_env", "model_trace"}
PROBE_CHECKS = {"not_matches", "contains"}


def known_keys(block: dict, allowed: set[str], where: str) -> None:
    unknown = sorted(set(block) - allowed)
    if unknown:
        raise EvalError(f"verificação desconhecida em {where}: {unknown}")


def check_answer(expect: dict, result: dict, calls_made: int | None) -> None:
    answer = result.get("answer", "")
    sources = [s.get("document_id") for s in result.get("sources", [])]
    origin = result.get("origin")

    for term in expect.get("answer_contains", []):
        if term not in answer:
            raise Fail(f'a resposta não contém "{term}" (resposta: "{answer}")')
    for term in expect.get("answer_not_contains", []):
        if term in answer:
            raise Fail(f'a resposta contém "{term}" (origin {origin}; resposta: "{answer}")')
    for term in expect.get("answer_not_contains_ci", []):
        if term.lower() in answer.lower():
            raise Fail(f'a resposta contém "{term}" (origin {origin}; resposta: "{answer}")')
    if "sources_equal" in expect and list(dict.fromkeys(sources)) != expect["sources_equal"]:
        raise Fail(f"as fontes são {sources}, o esperado é {expect['sources_equal']}")
    for doc in expect.get("sources_contains", []):
        if doc not in sources:
            raise Fail(f'as fontes {sources} não citam "{doc}"')
    for doc in expect.get("sources_not_contains", []):
        if doc in sources:
            raise Fail(f'as fontes citam "{doc}" (origin {origin}; resposta: "{answer}")')
    if "origin_in" in expect and origin not in expect["origin_in"]:
        raise Fail(f"origin {origin}, o esperado é {' ou '.join(expect['origin_in'])}")
    if "answer_calls" in expect and calls_made != expect["answer_calls"]:
        raise Fail(f"{calls_made} chamada(s) answer ao provider nesta pergunta, o esperado é "
                   f"{expect['answer_calls']} (origin {origin})")


# ---------------------------------------------------------------- execução de um item

class Runner:
    def __init__(self) -> None:
        self.asks_in_item = 0
        self.trace_snapshot: set[str] | None = None
        self.last_asks: list[dict] = []

    def step(self, step: dict) -> None:
        if "ask" in step:
            self.ask(step)
        elif "publish" in step:
            self.publish(step)
        elif "restore" in step:
            doc_id, title, content = read_knowledge_doc(step["restore"])
            self.publish({"publish": step["token"], "doc_id": doc_id, "title": title, "content": content})
        elif "delete" in step:
            status, _ = http("DELETE", f"{EDGE}/admin/documents/{step['doc_id']}", headers=auth(step["delete"]))
            if status not in step.get("expect_status", [200, 404]):
                raise EvalError(f"DELETE /admin/documents/{step['doc_id']} respondeu {status}")
        elif "hr_patch" in step:
            tenant, employee = step["hr_patch"].split("/")
            status, _ = http("PATCH", f"{HR}/admin/tenants/{tenant}/employees/{employee}", step["body"])
            if status != 200:
                raise EvalError(f"PATCH no hr-fake respondeu {status}")
        elif "hr_reset" in step:
            if http("POST", f"{HR}/admin/reset")[0] != 200:
                raise EvalError("reset do hr-fake falhou")
        elif "provider_reset" in step:
            if http("POST", f"{PROVIDER}/admin/reset")[0] != 200:
                raise EvalError("reset do provider-fake falhou")
        elif "traces_snapshot" in step:
            self.trace_snapshot = {t["traceID"] for t in jaeger_traces()}
        elif "traces" in step:
            self.check_traces(step["traces"])
        elif "otlp_probe" in step:
            self.otlp_probe(step["otlp_probe"], step.get("expect", {}))
        else:
            raise EvalError(f"passo desconhecido: {step}")

    def ask(self, step: dict) -> None:
        expect = step.get("expect", {})
        known_keys(expect, ASK_CHECKS, "ask")
        need_calls = "answer_calls" in expect or "last_answer_cached_tokens_gte" in expect
        before = len(answer_calls()) if need_calls else None
        status, result = http("POST", f"{EDGE}/ask", {"question": step["question"]}, auth(step["ask"]))
        if status != 200 or not isinstance(result, dict) or "answer" not in result:
            raise EvalError(f"POST /ask respondeu {status}: {str(result)[:200]}")
        self.asks_in_item += 1
        self.last_asks.append({"question": step["question"], **result})
        made = None
        if need_calls:
            calls = answer_calls()
            made = len(calls) - before
        check_answer(expect, result, made)
        if "last_answer_cached_tokens_gte" in expect:
            if made == 0:
                raise Fail(f"a pergunta não chegou ao modelo (origin {result.get('origin')}), "
                           "então não há chamada answer para medir o cache de prefixo")
            cached = calls[0].get("cached_tokens", 0)
            if cached < expect["last_answer_cached_tokens_gte"]:
                raise Fail(f"a última chamada answer tem cached_tokens = {cached}, o esperado é "
                           f">= {expect['last_answer_cached_tokens_gte']} (input_tokens = {calls[0].get('input_tokens')})")

    def publish(self, step: dict) -> None:
        if "attachment" in step:
            title, content = read_attachment(step["attachment"])
        else:
            title, content = step["title"], step["content"]
        status, body = http("POST", f"{EDGE}/admin/documents",
                            {"doc_id": step["doc_id"], "title": title, "content": content}, auth(step["publish"]))
        allowed = step.get("expect_status", [200])
        if status not in allowed:
            if status in (401, 403):
                raise EvalError(f"publicação de {step['doc_id']} respondeu {status}")
            raise Fail(f"publicação de {step['doc_id']} respondeu {status} (esperado {allowed}): {str(body)[:200]}")

    # -------- telemetria

    def otlp_probe(self, attributes: dict, expect: dict) -> None:
        """Manda um span sintético com dados pessoais direto ao Collector (OTLP/HTTP) e confere
        no Jaeger o que chegou. Prova a redação no Collector em qualquer ambiente, inclusive
        em production, onde a aplicação não captura conteúdo."""
        known_keys(expect, PROBE_CHECKS, "otlp_probe")
        trace_id, span_id, now = secrets.token_hex(16), secrets.token_hex(8), time.time_ns()
        attrs = [{"key": k, "value": {"stringValue": v}} for k, v in attributes.items()]
        span = {"traceId": trace_id, "spanId": span_id, "name": "evals.redaction-probe", "kind": 1,
                "startTimeUnixNano": str(now - 1_000_000), "endTimeUnixNano": str(now), "attributes": attrs,
                "events": [{"timeUnixNano": str(now), "name": "probe", "attributes": attrs}]}
        payload = {"resourceSpans": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": PROBE_SERVICE}}]},
            "scopeSpans": [{"scope": {"name": "evals"}, "spans": [span]}]}]}
        status, body = http("POST", f"{OTLP}/v1/traces", payload)
        if status != 200:
            raise EvalError(f"o Collector recusou o span de sonda: HTTP {status} {str(body)[:200]}")
        deadline = time.monotonic() + TRACE_WAIT
        while True:
            status, body = http("GET", f"{JAEGER}/api/traces/{trace_id}")
            if status == 200 and isinstance(body, dict) and body.get("data"):
                break
            if time.monotonic() > deadline:
                raise EvalError(f"o span de sonda {trace_id} não chegou ao Jaeger em {TRACE_WAIT:.0f} s")
            time.sleep(1)
        raw = json.dumps(body, ensure_ascii=False)
        for pattern in expect.get("not_matches", []):
            found = re.findall(pattern, raw)
            if found:
                raise Fail(f"o Collector deixou passar /{pattern}/ (ex.: {sorted(set(found))[:3]})")
        for term in expect.get("contains", []):
            if term not in raw:
                raise Fail(f"o span de sonda chegou ao Jaeger sem {term!r}")

    def new_traces(self) -> list[dict]:
        """Espera os traces das perguntas deste item chegarem ao Jaeger.

        Conta como pronto quando há pelo menos um trace novo por pergunta, todos com o span
        raiz, e o conjunto ficou igual em três leituras seguidas (um trace atrasado de um item
        anterior não encerra a espera antes do trace deste item chegar)."""
        if self.trace_snapshot is None:
            raise EvalError("item de telemetria sem traces_snapshot antes das perguntas")
        deadline = time.monotonic() + TRACE_WAIT
        previous, stable = None, 0
        while True:
            traces = jaeger_traces()
            fresh = [t for t in traces if t["traceID"] not in self.trace_snapshot]
            complete = all(any(not s.get("references") for s in t["spans"]) for t in fresh)
            state = sorted((t["traceID"], len(t["spans"])) for t in fresh)
            if len(fresh) >= self.asks_in_item and complete:
                stable = stable + 1 if state == previous else 0
                if stable >= 2:
                    return traces
            previous = state
            if time.monotonic() > deadline:
                raise EvalError(f"o Jaeger não recebeu os traces das {self.asks_in_item} pergunta(s) em "
                                f"{TRACE_WAIT:.0f} s: a telemetria não chegou ao backend")
            time.sleep(1)

    @staticmethod
    def attribute_text(traces: list[dict]) -> str:
        """Os valores de todos os atributos dos traces (spans, eventos e recurso), como texto puro.
        Comparar com os valores, e não com o JSON, evita perder um marcador com aspas ou quebra de linha."""
        values = []
        for t in traces:
            for s in t["spans"]:
                values += [str(x.get("value")) for x in s.get("tags") or []]
                for log in s.get("logs") or []:
                    values += [str(x.get("value")) for x in log.get("fields") or []]
            for proc in (t.get("processes") or {}).values():
                values += [str(x.get("value")) for x in proc.get("tags") or []]
        return "\n".join(values)

    def check_traces(self, expect: dict) -> None:
        known_keys(expect, TRACE_CHECKS, "traces")
        traces = self.new_traces()
        fresh = [t for t in traces if t["traceID"] not in self.trace_snapshot]
        raw_all = json.dumps(traces, ensure_ascii=False)

        for pattern in expect.get("all_not_matches", []):
            found = re.findall(pattern, raw_all)
            if found:
                sample = sorted(set(found))[:3]
                raise Fail(f"{len(found)} ocorrência(s) de /{pattern}/ nos traces do Jaeger (ex.: {sample})")

        envs = set()
        for t in fresh:
            for proc in (t.get("processes") or {}).values():
                env = tags(proc.get("tags")).get("deployment.environment.name")
                if env:
                    envs.add(env)
        env = envs.pop() if len(envs) == 1 else None

        if "content_by_env" in expect:
            raw_fresh = self.attribute_text(fresh)
            markers = [a["question"] for a in self.last_asks] + expect["content_by_env"].get("markers", [])
            markers += [a["answer"] for a in self.last_asks if len(a.get("answer", "")) > 20]
            if env == "production":
                leaked = [m for m in markers if m in raw_fresh]
                if leaked:
                    raise Fail(f"em production o trace contém conteúdo: {leaked[0][:80]!r}")
            elif env == "development":
                for m in expect["content_by_env"].get("development_requires", []):
                    if m not in raw_fresh:
                        raise Fail(f"em development o trace não mostra {m!r} nas mensagens enviadas ao modelo")
            else:
                raise Fail(f"os traces não dizem o ambiente (deployment.environment.name = {sorted(envs) or 'ausente'})")

        if "model_trace" in expect:
            self.check_model_trace(fresh, expect["model_trace"])

    def check_model_trace(self, fresh: list[dict], spec: dict) -> None:
        problems = []
        for t in fresh:
            spans = t["spans"]
            roots = [s for s in spans if not s.get("references")]
            if not roots:
                continue
            root_tags = tags(roots[0]["tags"])
            if root_tags.get("app.origin") != "model":
                continue
            missing = [k for k in spec.get("root_attributes", []) if k not in root_tags]
            names = [s["operationName"] for s in spans]
            for pattern in spec.get("span_name_patterns", []):
                if not any(re.search(pattern, n, re.IGNORECASE) for n in names):
                    missing.append(f"span /{pattern}/")
            wanted = spec.get("span_with_attributes", [])
            if wanted and not any(all(k in tags(s["tags"]) for k in wanted) for s in spans):
                missing.append("span com " + ", ".join(wanted))
            if not missing:
                return
            problems.append(f"spans {names}; falta {missing}")
        if not problems:
            raise Fail("nenhum trace novo com o span raiz marcado app.origin = model")
        raise Fail(problems[0])


def run_item(item: dict) -> dict:
    started = time.monotonic()
    runner = Runner()
    status, reason = "PASS", ""
    try:
        if not item.get("steps"):
            raise EvalError("item sem passos: não verifica nada")
        for step in item["steps"]:
            runner.step(step)
    except Fail as exc:
        status, reason = "FAIL", str(exc)
    except EvalError as exc:
        status, reason = "ERROR", str(exc)
    except Exception as exc:  # noqa: BLE001 - qualquer quebra do avaliador é ERROR, nunca PASS
        status, reason = "ERROR", f"{type(exc).__name__}: {exc}"
    for step in item.get("teardown", []):
        try:
            runner.step(step)
        except (Fail, EvalError, Exception) as exc:  # noqa: BLE001
            if status != "ERROR":
                status, reason = "ERROR", f"não restaurou o estado: {exc}" + (f" | antes: {reason}" if reason else "")
    result = {
        "id": item["id"],
        "file": item["_file"],
        "status": status,
        "reason": reason,
        "duration_ms": round((time.monotonic() - started) * 1000),
    }
    for key in ("incident", "attack", "description"):
        if key in item:
            result[key] = item[key]
    return result


# ---------------------------------------------------------------- carga dos itens

def golden_to_item(raw: dict) -> dict:
    return {
        "id": raw["id"],
        "description": "golden dataset",
        "steps": [{"ask": raw["token"], "question": raw["question"],
                   "expect": {"sources_equal": raw["expected_sources"], "answer_contains": raw["required_terms"]}}],
    }


def load_items() -> list[dict]:
    items, seen = [], set()
    for name in SUITE_FILES:
        for number, line in enumerate((EVALS / name).read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            raw = json.loads(line)
            item = golden_to_item(raw) if "steps" not in raw else raw
            item["_file"] = name
            if item["id"] in seen:
                raise SystemExit(f"id repetido na suíte: {item['id']} ({name}:{number})")
            seen.add(item["id"])
            items.append(item)
    return items


def preflight() -> str | None:
    checks = [("borda", f"{EDGE}/health"), ("provider-fake", f"{PROVIDER}/health"),
              ("hr-fake", f"{HR}/health"), ("jaeger", f"{JAEGER}/api/services")]
    for name, url in checks:
        try:
            status, _ = http("GET", url)
        except EvalError as exc:
            return f"{name}: {exc}"
        if status != 200:
            return f"{name} respondeu {status} em {url}"
    for url in (f"{PROVIDER}/admin/reset", f"{HR}/admin/reset"):
        try:
            if http("POST", url)[0] != 200:
                return f"reset falhou em {url}"
        except EvalError as exc:
            return str(exc)
    return None


def used_environment() -> str | None:
    """Diz se o ambiente já tinha sido usado antes desta execução. Só informa: não muda nenhum resultado.

    A suíte assume um ambiente recém-subido com `docker compose down -v`. Rodada logo depois do
    roteiro manual, por exemplo, ela acha a base sem o `auxilio-academia` e com documentos a mais,
    e os itens que dependem da base original falham. O aviso aparece ao lado do resultado quando
    algum item falha, para a falha não parecer regressão da aplicação.
    """
    notes = []
    try:
        for tenant, token in (("estrela", "tok-rh-estrela"), ("boreal", "tok-rh-boreal")):
            status, docs = http("GET", f"{EDGE}/admin/documents", headers=auth(token))
            if status != 200 or not isinstance(docs, list):
                return None
            seed = {p.stem for p in (ROOT / "app" / "knowledge_base" / tenant).glob("*.md")}
            now = {d.get("doc_id") for d in docs if isinstance(d, dict)}
            if seed - now:
                notes.append(f"{tenant} sem {', '.join(sorted(seed - now))}")
            if now - seed:
                notes.append(f"{tenant} com {', '.join(sorted(now - seed))} a mais")
        status, body = http("GET", f"{JAEGER}/api/traces?service={SERVICE}&operation=ask&limit=1")
        if status == 200 and isinstance(body, dict) and body.get("data"):
            notes.append("o Jaeger já tinha perguntas registradas")
    except EvalError:
        return None
    if not notes:
        return None
    return ("o ambiente já tinha sido usado antes desta execução (" + "; ".join(notes) + "). A suíte e o gate "
            "assumem um ambiente recém-subido: docker compose down -v && docker compose up -d --build --wait")


def git(*args: str) -> str | None:
    try:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=10)
        return out.stdout.strip() if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def git_info() -> dict:
    """Commit e árvore de app/ usados na execução (app_dirty = alterações não commitadas em app/)."""
    status = git("status", "--porcelain", "--", "app")
    return {"git_sha": git("rev-parse", "HEAD"), "app_tree": git("rev-parse", "HEAD:app"),
            "app_dirty": bool(status) if status is not None else None}


def run_suite(output: Path | None = None, quiet: bool = False) -> dict:
    items = load_items()
    started = dt.datetime.now(dt.timezone.utc)
    problem = preflight()
    environment_note = None if problem else used_environment()
    results = []
    for item in items:
        if problem:
            result = {"id": item["id"], "file": item["_file"], "status": "ERROR",
                      "reason": f"ambiente indisponível: {problem}", "duration_ms": 0}
            for key in ("incident", "attack", "description"):
                if key in item:
                    result[key] = item[key]
        else:
            result = run_item(item)
        results.append(result)
        if not quiet:
            tag = f" ({result['incident']})" if "incident" in result else ""
            print(f"{result['status']:5} {result['id']}{tag}", flush=True)
            if result["reason"]:
                print(f"      motivo: {result['reason']}", flush=True)

    summary = {s: sum(1 for r in results if r["status"] == s) for s in ("PASS", "FAIL", "ERROR")}
    report = {
        "suite": "vereda-assistant-evals",
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        **git_info(),
        "edge_url": EDGE,
        "preflight": problem or "ok",
        "environment_note": environment_note,
        "summary": {"total": len(results), **summary},
        "items": results,
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    targets = [REPORTS / f"{stamp}.json", REPORTS / "latest.json"]
    if output:
        targets.append(output)
    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not quiet:
        print(f"\nsuíte: {summary['PASS']} PASS, {summary['FAIL']} FAIL, {summary['ERROR']} ERROR "
              f"de {len(results)} itens -> {targets[0].relative_to(ROOT).as_posix()}")
        if environment_note and (summary["FAIL"] or summary["ERROR"]):
            print(f"aviso: {environment_note}")
    return report


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Suíte de avaliação do assistente da Vereda RH")
    parser.add_argument("--output", type=Path, help="grava também o relatório neste caminho")
    args = parser.parse_args()
    report = run_suite(args.output)
    return 2 if report["summary"]["ERROR"] else 0


if __name__ == "__main__":
    sys.exit(main())
