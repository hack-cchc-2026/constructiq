"""Benchmark de latencia y calidad del canal de terreno (ruta real del chat, sin LLM, datos ficticios).

Envía «El <material> del piso <piso> viene atrasado <dias> días» y mide, por corrida:
latencia de punta a punta, tiempo por etapa (orquestador y optimize_scenario de A1), estado de
CP-SAT por fase (objetivo, cota, brecha, ramas, conflictos, tiempo determinista y de reloj),
impacto pasivo, plazo de A1, recuperación completa, costo, perturbación, verificación,
aprobabilidad, vetos y si A1 se ofrece en el chat.

Todas las corridas usan la MISMA línea base, guardada en ``--linea-base`` y comprobada por
``schedule_hash`` antes de cada corrida. El escenario (piso, material, atraso) es un argumento: el
motor no sabe cuál es el caso de la demo.

Ejemplo:
    python scripts/benchmark_demo.py --linea-base base.pkl --dias 5 --reps 5 \
        --variante actual='{"time_budget_s": 15, "cp_time_s": 10, "hypothesis_cp_time_s": 3}' \
        --salida resultados.json
"""
from __future__ import annotations

import argparse
import json
import os
import pickle
import statistics
import sys
import time
from pathlib import Path

os.environ["CONSTRUCTIQ_LLM"] = "none"
for _k in ("NVIDIA_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(_k, None)

RAIZ = Path(__file__).resolve().parents[1]
for _p in (RAIZ, RAIZ / "backend" / "agente", RAIZ / "backend" / "motor"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from backend.integraciones import api  # noqa: E402
from backend.integraciones.reporte import MensajeTerreno  # noqa: E402
from constructiq.agents import orchestrator as orq  # noqa: E402
from constructiq.domain.integrity import schedule_hash  # noqa: E402

TEXTO = "El {material} del piso {piso} viene atrasado {dias} días"


def linea_base(ruta: Path, baseline_s: float):
    if ruta.exists():
        with ruta.open("rb") as f:
            return pickle.load(f)
    clave = tuple(sorted(dict(cp_time_s=6, hypothesis_cp_time_s=2).items()))
    base = api._programa_base.__wrapped__(None, clave, baseline_s)
    with ruta.open("wb") as f:
        pickle.dump(base, f)
    return base


def correr(base, huella_base: str, piso: int, material: str, dias: int, variante: dict, rep: int) -> dict:
    assert schedule_hash(base[2]) == huella_base, "la línea base cambió"
    v = dict(variante)
    tb = v.pop("time_budget_s")
    api._programa_base = lambda pisos, clave, b: base
    sesion = api.nueva_sesion(motor_cfg=v, time_budget_s=tb)
    capt, a1_trace = {}, {}
    proponer = sesion.integracion.proponer

    def espia(*a, **k):
        t0 = time.perf_counter()
        r = proponer(*a, **k)
        capt.update(r, proponer_s=time.perf_counter() - t0)
        return r

    original = orq.optimize_scenario

    def medido(*a, **k):
        r = original(*a, **k)
        if r.label == "reprogramacion":
            a1_trace["trace"] = r.trace
        return r

    sesion.integracion.proponer = espia
    orq.optimize_scenario = medido
    try:
        t0 = time.perf_counter()
        resp = sesion.recibir(MensajeTerreno(mensaje_id=f"B-{dias}-{rep}", remitente="jefe_obra",
                                             texto=TEXTO.format(material=material, piso=piso, dias=dias)))
        total = time.perf_counter() - t0
    finally:
        orq.optimize_scenario = original
    out = dict(dias=dias, rep=rep, estado=resp.estado, total_s=round(total, 3),
               proponer_s=round(capt.get("proponer_s", 0), 3), descartadas=resp.descartadas)
    prop = capt.get("propuesta")
    if prop is None:
        return out
    alts = {a.id: a for a in prop.alternatives}
    a1 = alts.get("A1")
    dec = {t["action"]: t.get("detail") for t in prop.trace if t.get("type") == "decision"}
    tr = a1_trace.get("trace", [])
    cp = next((t for t in tr if t.get("tool") == "run_cp_sat"), None)
    rr = next((t for t in tr if t.get("tool") == "recuperacion_rapida"), None)
    etapas = next((t for t in tr if t.get("tool") == "etapas"), None)
    ofrecidas = [o.alternativa_id for o in resp.alternativas]
    rec = alts.get(prop.recommended_id) if prop.recommended_id else None
    out.update(
        original_h=prop.baseline_makespan_h, pasivo_h=prop.passive_makespan_h,
        impacto_pasivo_h=prop.passive_makespan_h - prop.baseline_makespan_h,
        a1_h=a1.makespan_h if a1 else None, a1_metodo=a1.schedule.method if a1 else None,
        a1_costo=a1.cost_clp if a1 else None, a1_perturbacion=a1.disruption if a1 else None,
        a1_verificada=a1.schedule.verification_status.value == "PASSED" if a1 else False,
        a1_aprobable=a1.approvable if a1 else False, a1_ofrecida="A1" in ofrecidas,
        a1_estado=a1.schedule.solver_status.value if a1 and a1.schedule.solver_status else None,
        a1_brecha=a1.schedule.gap if a1 else None,
        recuperacion_completa=bool(a1 and a1.makespan_h <= prop.baseline_makespan_h),
        recomendada=prop.recommended_id, rec_h=rec.makespan_h if rec else None,
        rec_costo=rec.cost_clp if rec else None,
        rec_recupera=bool(rec and rec.makespan_h <= prop.baseline_makespan_h),
        ofrecidas=ofrecidas, violaciones=sum(a.schedule.verification_status.value != "PASSED"
                                              for a in prop.alternatives),
        etapas_orquestador=dec.get("perfil_etapas"), etapas_a1=etapas,
        cp_sat=None if cp is None else {k: cp.get(k) for k in ("status", "limit_s", "time_s", "phases", "timings")},
        recuperacion_rapida=rr)
    return out


def resumen(filas: list[dict]) -> dict:
    lat = sorted(f["total_s"] for f in filas)

    def pct(p):
        if not lat:
            return None
        k = max(0, min(len(lat) - 1, round(p / 100 * (len(lat) - 1))))
        return lat[k]

    ok = [f for f in filas if f.get("a1_h") is not None]
    return dict(n=len(filas), p50_s=pct(50), p95_s=pct(95), max_s=lat[-1] if lat else None,
                desv_s=round(statistics.pstdev(lat), 3) if len(lat) > 1 else 0.0,
                recuperacion_completa=sum(f.get("recuperacion_completa", False) for f in filas),
                rec_recupera=sum(f.get("rec_recupera", False) for f in filas),
                verificadas=sum(f.get("a1_verificada", False) for f in filas),
                costo_max=max((f["a1_costo"] for f in ok), default=None),
                horas_recuperadas=[f["pasivo_h"] - f["a1_h"] for f in ok],
                perturbacion=[f["a1_perturbacion"] for f in ok],
                violaciones=sum(f.get("violaciones", 0) for f in filas),
                vetos=sum(bool(f.get("descartadas")) for f in filas))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--linea-base", required=True, type=Path)
    ap.add_argument("--baseline-s", type=float, default=10)
    ap.add_argument("--piso", type=int, default=6)
    ap.add_argument("--material", default="hormigón")
    ap.add_argument("--dias", type=int, action="append", required=True)
    ap.add_argument("--variante", action="append", required=True, help='nombre=\'{"time_budget_s": ..., ...}\'')
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--salida", type=Path, required=True)
    args = ap.parse_args()
    base = linea_base(args.linea_base, args.baseline_s)
    huella = schedule_hash(base[2])
    datos = json.loads(args.salida.read_text()) if args.salida.exists() else {"linea_base": huella, "corridas": {}}
    assert datos["linea_base"] == huella, "el archivo de salida es de otra línea base"
    for texto in args.variante:
        nombre, _, cfg = texto.partition("=")
        variante = json.loads(cfg)
        for dias in args.dias:
            clave = f"{nombre}|{dias}"
            filas = datos["corridas"].setdefault(clave, {"variante": variante, "filas": []})["filas"]
            for rep in range(len(filas), args.reps):
                f = correr(base, huella, args.piso, args.material, dias, variante, rep)
                filas.append(f)
                args.salida.write_text(json.dumps(datos, ensure_ascii=False, indent=1, default=str))
                print(f"{nombre:<14} {dias:>2} d rep{rep:<2} {f['estado']:<10} {f['total_s']:>6.2f} s "
                      f"pasivo {f.get('impacto_pasivo_h')} h  A1 {f.get('a1_h')} {f.get('a1_metodo')} "
                      f"rec={f.get('recomendada')} completa={f.get('recuperacion_completa')}", flush=True)
            r = resumen(filas)
            datos["corridas"][clave]["resumen"] = r
            args.salida.write_text(json.dumps(datos, ensure_ascii=False, indent=1, default=str))
            print(f"== {nombre} {dias} d: p50 {r['p50_s']} s p95 {r['p95_s']} s, completa "
                  f"{r['recuperacion_completa']}/{r['n']}, verificadas {r['verificadas']}/{r['n']}", flush=True)


if __name__ == "__main__":
    main()
