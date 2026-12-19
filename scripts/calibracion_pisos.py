"""Calibracion constructiva: intervalo entre pisos segun cuadrillas por especialidad.

Uso:  python scripts/calibracion_pisos.py --pisos 6 --out docs/motor

Para cada configuracion de cuadrillas compara:
- la cota de capacidad T_min >= max_r W_r / C_r (dias laborales por piso);
- el desfase medido entre inicios de pisos en el programa base verificado (CP-SAT determinista);
- la referencia del caso base: un desfase de 8 dias, 2 pisos/mes proyectados y 1,33 reales.
No cambia los datos: solo mide. Que configuracion es la real lo deben confirmar los mentores.
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path

from constructiq.adapters.caso_base_adapter import (CasoBaseAssumptions, build_from_caso_base, capacity_cycle_bound,
                                                    crews_needed, floor_cycle_metrics, load_caso_base)
from constructiq.planning.replanning import EngineConfig, optimize_scenario

CONFIGS = {
    "1-1-1-1 (actual)": {"enf": 1, "mol": 1, "hor": 1, "ret": 1},
    "2-2-1-1": {"enf": 2, "mol": 2, "hor": 1, "ret": 1},
    "3-3-1-1": {"enf": 3, "mol": 3, "hor": 1, "ret": 1},
}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--pisos", type=int, default=6)
    ap.add_argument("--det", type=float, default=10.0, help="tiempo determinista de CP-SAT")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    data = load_caso_base()
    data["demo"]["pisos_tipo"] = a.pisos
    ref = data["secuencia_piso_tipo"]
    rows = []
    for name, crews in CONFIGS.items():
        proj, _, _ = build_from_caso_base(data, CasoBaseAssumptions(crews_per_kind=crews))
        b = capacity_cycle_bound(proj)
        t0 = time.perf_counter()
        r = optimize_scenario(proj, None, EngineConfig(cp_time_s=120, n_orders=8, workers=4,
                                                       cp_deterministic_time=a.det), objectives=("makespan", "cost"))
        m = floor_cycle_metrics(proj, r.schedule)
        off = m["floor_start_offset_days"]
        rows.append({"config": name, "cuadrillas": crews, "cota_dias": round(b["t_min_days"], 2),
                     "cota_por_recurso": {k: round(v, 2) for k, v in b["bound_days_by_resource"].items()},
                     "recurso_limitante": b["binding"],
                     "desfase_medio_dias": round(statistics.mean(off), 2) if off else None,
                     "desfase_mediana_dias": m["floor_start_offset_days_median"],
                     "duracion_piso_mediana_dias": m["floor_duration_days_median"],
                     "pisos_por_mes": round(m["floors_per_month"], 2), "termino_h": r.schedule.makespan_h,
                     "verificado": r.schedule.verification_status.value, "cp_status": r.cpsat_status,
                     "tiempo_s": round(time.perf_counter() - t0, 1)})
        print(rows[-1], flush=True)
    proj, _, _ = build_from_caso_base(data)
    out = {"pisos": a.pisos, "referencia": {"desfase_entre_pisos_dias": ref["desfase_entre_pisos_dias"],
                                            "duracion_piso_programada_dias": ref["duracion_piso_programada_dias"],
                                            "rendimientos": data["rendimientos"]},
           "cuadrillas_para_8_dias": crews_needed(proj, 8), "cuadrillas_para_15_dias": crews_needed(proj, 15),
           "resultados": rows}
    if a.out:
        Path(a.out).mkdir(parents=True, exist_ok=True)
        Path(a.out, "calibracion_pisos.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
    print(json.dumps({k: v for k, v in out.items() if k != "resultados"}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
