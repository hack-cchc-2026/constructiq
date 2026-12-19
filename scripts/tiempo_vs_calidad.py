"""Compromiso tiempo de calculo / calidad en la demo de terreno (HO-P6, 12 pisos).

Uso:  python scripts/tiempo_vs_calidad.py --repeticiones 3 --out docs/motor

Mantiene fijo el programa base (cache de la sesion) y varia solo la configuracion del motor y el
presupuesto de la propuesta. Mide los dias de atraso de la recomendada, el pasivo y la latencia.
Con limite por reloj CP-SAT no es determinista: por eso se repite cada configuracion.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.integraciones.api import crear_router, nueva_sesion  # noqa: E402
from constructiq.planning.replanning import EngineConfig  # noqa: E402

FRASE = "El hormigón del piso 6 viene atrasado 2 días"
CONFIGS = {
    "demo (cp 1,5 s, presupuesto 5 s)": (dict(cp_time_s=1.5, hypothesis_cp_time_s=0.4, n_orders=2,
                                               mode_policies=("cheapest",), max_hypotheses=1,
                                               epsilon_steps_h=()), 5),
    "medio (cp 10 s, presupuesto 30 s)": (dict(cp_time_s=10, hypothesis_cp_time_s=3, n_orders=8,
                                                max_hypotheses=1, epsilon_steps_h=(48,)), 30),
    "alto (cp 40 s, presupuesto 120 s)": (dict(cp_time_s=40, hypothesis_cp_time_s=10, n_orders=16,
                                                max_hypotheses=2, epsilon_steps_h=(48,)), 120),
}


def una(cfg: dict, budget: float) -> dict:
    sesion = nueva_sesion(pisos=12)  # programa base cacheado: el mismo en todas las corridas
    sesion.motor.cfg = EngineConfig(**cfg)
    sesion.time_budget_s = budget
    app = FastAPI()
    app.include_router(crear_router(lambda: sesion))
    t = time.perf_counter()
    chat = TestClient(app).post("/terreno/mensaje", json=dict(mensaje_id="WA-1", remitente="jefe_obra",
                                                              texto=FRASE)).json()
    lat = time.perf_counter() - t
    alts = chat.get("alternativas") or []
    prop = sesion.motor.proposals.get(chat.get("propuesta_id"))
    return {"estado": chat.get("estado"), "latencia_s": round(lat, 2),
            "dias_atraso_recomendada": alts[0]["dias_atraso"] if alts else None,
            "base_h": prop.baseline_makespan_h if prop else None,
            "pasivo_h": prop.passive_makespan_h if prop else None,
            "mejor_aprobable_h": min((a.makespan_h for a in prop.alternatives if a.approvable), default=None)
            if prop else None}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeticiones", type=int, default=3)
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    filas = []
    for nombre, (cfg, budget) in CONFIGS.items():
        rs = [una(cfg, budget) for _ in range(a.repeticiones)]
        dias = [r["dias_atraso_recomendada"] for r in rs if r["dias_atraso_recomendada"] is not None]
        lat = [r["latencia_s"] for r in rs]
        fila = {"config": nombre, "n": len(rs), "corridas": rs,
                "dias_atraso_min": min(dias, default=None), "dias_atraso_max": max(dias, default=None),
                "latencia_mediana_s": statistics.median(lat), "latencia_max_s": max(lat)}
        filas.append(fila)
        print(json.dumps({k: v for k, v in fila.items() if k != "corridas"}, ensure_ascii=False), flush=True)
        for r in rs:
            print("   ", r, flush=True)
    if a.out:
        Path(a.out).mkdir(parents=True, exist_ok=True)
        Path(a.out, "tiempo_vs_calidad.json").write_text(json.dumps(filas, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
