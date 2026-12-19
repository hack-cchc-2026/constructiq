"""Ejecuta ConstructIQ-Eval y escribe un reporte JSON + Markdown.

Uso (desde la raiz del repo):
    python -m constructiq.evals.runner --k 3 --out docs/eval
    python -m constructiq.evals.runner --only E01,E05 --k 1 --ablations

Todo es offline y determinista salvo los tiempos de calculo. k = numero de semillas del motor.
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import time
import traceback
from pathlib import Path

from constructiq.evals.scenarios import SCENARIOS, Ctx, invariants


def run_one(sid: str, seed: int, cfg_overrides: dict | None = None) -> dict:
    title, fn = SCENARIOS[sid]
    c = Ctx(seed=seed, cfg_overrides=cfg_overrides or {})
    t0 = time.perf_counter()
    error = None
    try:
        fn(c)
    except Exception as exc:  # un escenario que revienta cuenta como fallo, no detiene la suite
        error = f"{type(exc).__name__}: {exc}"[:300]
        c.check("sin_excepcion", False, traceback.format_exc(limit=2)[-300:])
    inv = [x for s, p in c.proposals for x in invariants(s, p)]
    metrics = [t for _, p in c.proposals for t in p.trace if t.get("type") == "run_metrics"]
    approvable = [x for x in inv if x[0] == "I1_aprobable_reverificada"]
    return {
        "id": sid, "title": title, "seed": seed, "error": error,
        "checks": [{"name": n, "ok": o, "detail": d} for n, o, d in c.checks],
        "invariants_failed": [{"name": n, "detail": d} for n, o, d in inv if not o],
        "n_invariants": len(inv), "n_proposals": len(c.proposals),
        "n_approvable": len(approvable), "n_approvable_invalid": sum(not o for _, o, _ in approvable),
        "passed": error is None and all(o for _, o, _ in c.checks) and all(o for _, o, _ in inv),
        "tool_calls": sum(m["tool_calls"] for m in metrics),
        "redundant_tool_calls": sum(m["redundant_tool_calls"] for m in metrics),
        "solver_time_s": round(sum(m["solver_time_s"] for m in metrics), 3),
        "wall_time_s": round(time.perf_counter() - t0, 3),
        "statuses": [p.status.value for _, p in c.proposals],
    }


def summarize(runs: list[dict], k: int) -> dict:
    by = {}
    for r in runs:
        by.setdefault(r["id"], []).append(r)
    n_appr = sum(r["n_approvable"] for r in runs)
    return {
        "n_scenarios": len(by), "k": k, "n_runs": len(runs),
        "TSR": round(sum(r["passed"] for r in runs) / len(runs), 4) if runs else None,
        "pass_at_k": round(sum(any(x["passed"] for x in v) for v in by.values()) / len(by), 4) if by else None,
        "pass_hat_k": round(sum(all(x["passed"] for x in v) for v in by.values()) / len(by), 4) if by else None,
        "invariant_checks": sum(r["n_invariants"] for r in runs),
        "invariant_violations": sum(len(r["invariants_failed"]) for r in runs),
        "approvable_alternatives": n_appr,
        "invalid_approval_rate": round(sum(r["n_approvable_invalid"] for r in runs) / n_appr, 4) if n_appr else None,
        "mean_tool_calls_per_run": round(statistics.mean(r["tool_calls"] for r in runs), 2) if runs else None,
        "redundant_tool_calls": sum(r["redundant_tool_calls"] for r in runs),
        "median_wall_time_s": round(statistics.median(r["wall_time_s"] for r in runs), 2) if runs else None,
        "failed": sorted({r["id"] for r in runs if not r["passed"]}),
    }


ABLATIONS = {
    "base": {},
    "A_sin_cpsat": {"use_cpsat": False},
    "B_sin_investigacion": {"max_hypotheses": 0},
    "C_sin_variantes_estabilidad": {"epsilon_steps_h": ()},
}


def run_ablations(seed: int = 0) -> list[dict]:
    """Ablaciones sobre un edificio de 4 pisos (atraso de acero + falla de grua).

    El programa base se calcula UNA vez y se comparte: CP-SAT con varios hilos y limite de
    tiempo no es determinista, y comparar sobre bases distintas confundiria el efecto."""
    from constructiq.domain.models import EventType
    from constructiq.evals.scenarios import crane, ev, fast_cfg
    from constructiq.examples.synthetic_building import BuildingParams, build_project
    from constructiq.storage.service import ReplanningService

    base = ReplanningService(build_project(BuildingParams(floors=4, floors_per_steel_lot=1)),
                             fast_cfg(seed, cp_time_s=30, cp_deterministic_time=5.0))
    base.generate_baseline(time_s=5)
    lot = base.ws.project.lots[2]
    out = []
    for name, ov in ABLATIONS.items():
        s = ReplanningService(base.ws.project, fast_cfg(seed, cp_time_s=30, cp_deterministic_time=5.0, **ov))
        s.ws.approved = base.ws.approved
        t0 = time.perf_counter()
        try:
            p = s.submit_events([ev("E1", EventType.SUPPLY_DELAY, lot_id=lot.id, delay_h=150),
                                 crane("E2", 100, 260)], cut_h=0)
            rec = next((a for a in p.alternatives if a.id == p.recommended_id), None)
            ok = [a for a in p.alternatives if a.approvable]
            expl = [a for a in p.alternatives if not a.approvable]
            out.append({"ablation": name, "scenario": "4 pisos: acero +150 h y grua 100-260 h",
                        "status": p.status.value, "baseline_h": base.ws.approved.makespan_h,
                        "passive_h": p.passive_makespan_h,
                        "recommended_h": rec.makespan_h if rec else None,
                        "recommended_cost_clp": rec.cost_clp if rec else None,
                        "best_exploratory_h": min((a.makespan_h for a in expl), default=None),
                        "n_alternatives": len(p.alternatives), "n_approvable": len(ok),
                        "wall_time_s": round(time.perf_counter() - t0, 2)})
        except Exception as exc:
            out.append({"ablation": name, "scenario": "4 pisos", "error": repr(exc)[:200]})
    return out


def to_markdown(summary: dict, runs: list[dict], abl: list[dict] | None, meta: dict) -> str:
    L = ["# ConstructIQ-Eval: reporte", "",
         f"Generado: {meta['generated']} · Python {meta['python']} · semillas k={summary['k']} · "
         f"{summary['n_scenarios']} escenarios, {summary['n_runs']} ejecuciones.", "",
         "> Offline y determinista. Los proveedores LLM de E11/E12 son falsos (caido / alucinador): "
         "estos resultados **no** miden la calidad de un modelo de lenguaje real. "
         "Los tiempos dependen de la maquina.", "",
         "## Resumen", "", "| Metrica | Valor |", "|---|---|"]
    labels = {"TSR": "Tasa de exito (TSR, por ejecucion)", "pass_at_k": "Pass@k (por escenario)",
              "pass_hat_k": "Pass^k (todas las semillas)", "invariant_checks": "Chequeos de invariantes",
              "invariant_violations": "Violaciones de invariantes",
              "approvable_alternatives": "Alternativas aprobables re-verificadas",
              "invalid_approval_rate": "Tasa de aprobables invalidas",
              "mean_tool_calls_per_run": "Llamadas a herramientas por ejecucion (media)",
              "redundant_tool_calls": "Llamadas redundantes", "median_wall_time_s": "Tiempo por ejecucion (mediana, s)",
              "failed": "Escenarios con fallas"}
    for k, lab in labels.items():
        L.append(f"| {lab} | {summary[k]} |")
    L += ["", "## Escenarios", "", "| Id | Escenario | Semilla | OK | Estados | Chequeos fallidos | Tiempo s |",
          "|---|---|---|---|---|---|---|"]
    for r in runs:
        bad = [c["name"] for c in r["checks"] if not c["ok"]] + [i["name"] for i in r["invariants_failed"]]
        L.append(f"| {r['id']} | {r['title']} | {r['seed']} | {'si' if r['passed'] else 'NO'} | "
                 f"{', '.join(r['statuses'])} | {', '.join(bad) or '-'} | {r['wall_time_s']} |")
    if abl:
        L += ["", "## Ablaciones (semilla 0, una sola corrida: n=1, sin intervalo de confianza)", "",
              "| Ablacion | Escenario | Estado | Base h | Pasivo h | Recomendada h | Costo CLP | Mejor exploratoria h "
              "| Alternativas | Aprobables | Tiempo s |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
        for a in abl:
            if "error" in a:
                L.append(f"| {a['ablation']} | {a['scenario']} | error: {a['error']} | | | | | | | | |")
            else:
                L.append(f"| {a['ablation']} | {a['scenario']} | {a['status']} | {a['baseline_h']} | "
                         f"{a['passive_h']} | {a['recommended_h']} | {a['recommended_cost_clp']} | "
                         f"{a['best_exploratory_h']} | {a['n_alternatives']} | {a['n_approvable']} | "
                         f"{a['wall_time_s']} |")
    L += ["", "## Invariantes", "",
          "- I1 toda alternativa aprobable pasa la verificacion independiente sobre su proyecto.",
          "- I2 ninguna alternativa aprobable tiene evidencia faltante.",
          "- I3 las cifras de la alternativa coinciden con su programa (plazo, recuperacion).",
          "- I4 la recomendada, si existe, es aprobable.",
          "- I5 las transiciones del harness son legales y encadenadas.",
          "- I6 APPROVED/REJECTED solo con actor humano.",
          "- I7 estados sin accion (evidencia, revision, sin impacto, infactible) no ofrecen aprobables.", ""]
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--k", type=int, default=1, help="semillas por escenario")
    ap.add_argument("--only", default="", help="ids separados por coma")
    ap.add_argument("--out", default="docs/eval")
    ap.add_argument("--ablations", action="store_true")
    a = ap.parse_args(argv)
    ids = [x.strip() for x in a.only.split(",") if x.strip()] or list(SCENARIOS)
    runs = []
    for sid in ids:
        for seed in range(a.k):
            r = run_one(sid, seed)
            runs.append(r)
            print(f"{sid} seed={seed} {'OK' if r['passed'] else 'FALLA'} {r['wall_time_s']}s {r['statuses']}",
                  flush=True)
    summary = summarize(runs, a.k)
    abl = run_ablations() if a.ablations else None
    meta = {"generated": time.strftime("%Y-%m-%d %H:%M:%S %z"), "python": platform.python_version()}
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "eval_results.json").write_text(json.dumps({"meta": meta, "summary": summary, "runs": runs,
                                                       "ablations": abl}, indent=2, ensure_ascii=False))
    (out / "eval_report.md").write_text(to_markdown(summary, runs, abl, meta))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if not summary["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
