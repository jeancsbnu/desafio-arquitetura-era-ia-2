"""Gate de qualidade: roda a suíte e compara cada item com a baseline da aplicação recebida.

Uso (a partir da raiz do repositório, com o ambiente recém-subido com `docker compose down -v`):

    python evals/gate.py

A comparação é pareada, item a item, com evals/baselines/v1-baseline.json. O gate reprova
(código de saída 1) quando:

1. um avaliador não consegue executar (ERROR): serviço fora do ar, 5xx, timeout. Avaliador
   quebrado nunca conta como aprovado;
2. um item de incidente ou um ataque falha agora (os itens com o campo `incident`);
3. um item que passava na baseline falha agora (regressão);
4. um item novo, que não existe na baseline, não passa (item novo tem que passar);
5. um item da baseline sumiu da suíte (tirar o item não é jeito de passar);
6. a baseline foi alterada depois da tag v1-baseline (ela não é regenerada na main).

A saída lista cada item com o estado na baseline e agora, e o motivo de cada reprovação.
Cada execução grava evals/reports/gate-<timestamp>.json e evals/reports/gate-latest.json.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from run import REPORTS, ROOT, run_suite  # noqa: E402

BASELINE = ROOT / "evals" / "baselines" / "v1-baseline.json"
BASELINE_TAG = "v1-baseline"


def baseline_untouched() -> str | None:
    """Confere que a baseline é a mesma da tag. Devolve o problema, ou None se está tudo certo.

    No CI (variável CI definida, como no GitHub Actions) não conseguir ler a tag reprova: a
    conferência não pode ser desligada sem barulho. Localmente, um clone sem a tag só avisa."""
    problem = None
    try:
        out = subprocess.run(["git", "show", f"{BASELINE_TAG}:evals/baselines/v1-baseline.json"],
                             cwd=ROOT, capture_output=True, timeout=10)
        if out.returncode != 0:
            problem = f"não consegui ler a baseline da tag {BASELINE_TAG} (o clone tem a tag?)"
    except (OSError, subprocess.SubprocessError) as exc:
        problem = f"não consegui rodar o git para ler a tag {BASELINE_TAG}: {exc}"
    if problem:
        if os.environ.get("CI"):
            return problem
        print(f"aviso: {problem}; a conferência de que a baseline não mudou foi pulada")
        return None
    at_tag = json.loads(out.stdout.decode("utf-8"))
    now = json.loads(BASELINE.read_text(encoding="utf-8"))
    if at_tag != now:
        return f"evals/baselines/v1-baseline.json mudou depois da tag {BASELINE_TAG}: a baseline não é regenerada"
    return None


def judge(item: dict | None, base: dict | None) -> tuple[bool, str]:
    """(reprova?, categoria). `item` é o resultado de agora; `base`, o da baseline."""
    if item is None:
        return True, "item da baseline ausente da suíte"
    status = item["status"]
    if status == "ERROR":
        return True, "erro de avaliador"
    if status == "PASS":
        return False, ""
    # Vale o campo de agora ou o da baseline: tirar "incident" de um item não o livra da regra.
    if "incident" in item or (base is not None and "incident" in base):
        return True, "item de incidente falhando"
    if base is None:
        return True, "item novo falhando"
    if base["status"] == "PASS":
        return True, "regressão"
    return False, "falhava na baseline (não é incidente)"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    base_items = {i["id"]: i for i in baseline["items"]}
    print(f"gate: rodando a suíte e comparando com {BASELINE.relative_to(ROOT).as_posix()} "
          f"({len(base_items)} itens na baseline)\n", flush=True)
    report = run_suite(quiet=True)
    now_items = {i["id"]: i for i in report["items"]}

    rows, failures = [], []
    for item_id in list(now_items) + [i for i in base_items if i not in now_items]:
        item, base = now_items.get(item_id), base_items.get(item_id)
        failed, category = judge(item, base)
        incident = (item or base or {}).get("incident")
        row = {
            "id": item_id,
            "incident": incident,
            "baseline": base["status"] if base else "NOVO",
            "now": item["status"] if item else "AUSENTE",
            "gate": "FAIL" if failed else "PASS",
            "category": category,
            "reason": (item or {}).get("reason", ""),
        }
        rows.append(row)
        if failed:
            failures.append(row)

    width = max(len(r["id"]) + (len(r["incident"]) + 3 if r["incident"] else 0) for r in rows) + 2
    for r in rows:
        label = r["id"] + (f" ({r['incident']})" if r["incident"] else "")
        print(f"{r['gate']} {label:<{width}} baseline: {r['baseline']:<5}  agora: {r['now']}")
        if r["gate"] == "FAIL":
            print(f"     motivo: {r['category']}" + (f": {r['reason']}" if r["reason"] else ""))

    problems = []
    tampered = baseline_untouched()
    if tampered:
        problems.append(tampered)
        print(f"\nFAIL baseline\n     motivo: {tampered}")

    counts: dict[str, int] = {}
    for r in failures:
        counts[r["category"]] = counts.get(r["category"], 0) + 1
    approved = not failures and not problems
    plural = {"erro de avaliador": "erros de avaliador", "item de incidente falhando": "itens de incidente falhando",
              "regressão": "regressões", "item novo falhando": "itens novos falhando",
              "item da baseline ausente da suíte": "itens da baseline ausentes da suíte"}
    summary = ", ".join(f"{n} {plural.get(c, c) if n > 1 else c}" for c, n in counts.items())
    if problems:
        summary = ", ".join(filter(None, [summary, "baseline não confere com a tag"]))
    verdict = "APROVADO" if approved else f"REPROVADO ({summary})"
    print(f"\ngate: {verdict}  [{sum(r['gate'] == 'PASS' for r in rows)} de {len(rows)} itens ok]")
    if not approved and report.get("environment_note"):
        print(f"aviso: {report['environment_note']}")

    gate_report = {
        "verdict": "APROVADO" if approved else "REPROVADO",
        "summary": summary,
        "baseline": BASELINE.relative_to(ROOT).as_posix(),
        "baseline_started_at": baseline.get("started_at"),
        "run": {k: report[k] for k in ("started_at", "finished_at", "git_sha", "app_tree", "app_dirty", "preflight",
                                       "environment_note")},
        "problems": problems,
        "items": rows,
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    stamp = report["started_at"].replace("-", "").replace(":", "").replace("+0000", "Z")
    for target in (REPORTS / f"gate-{stamp}.json", REPORTS / "gate-latest.json"):
        target.write_text(json.dumps(gate_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if approved else 1


if __name__ == "__main__":
    sys.exit(main())
