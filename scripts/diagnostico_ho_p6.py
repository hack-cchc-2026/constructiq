"""Diagnóstico reproducible del escenario de demostración HO-P6 (canal de terreno, 12 pisos).

Envía «El hormigón del piso 6 viene atrasado N días» por la ruta real del chat
(SesionTerreno.recibir -> Integracion.proponer -> motor) y registra, para cada alternativa:
método, estado de CP-SAT, tiempo pedido y tiempo efectivo, cota y brecha, indicadores,
verificación, aprobabilidad, dominancia, vetos, huella del programa y el motivo exacto por el
que no se ofrece en el chat.

Todas las corridas usan la MISMA línea base: se calcula una vez, se guarda en un archivo y las
sesiones la cargan desde ahí (``--linea-base``). Así una diferencia entre configuraciones no
puede venir de la línea base (H7).

Uso:
    python scripts/diagnostico_ho_p6.py --linea-base /ruta/base.pkl --dias 20 \
        --config 5,6,2 --config 30,20,8 --salida resultados.json

No llama a ningún LLM (CONSTRUCTIQ_LLM=none) y solo usa los datos ficticios del caso base.
"""
from __future__ import annotations

import argparse
import json
import os
import pickle
import sys
import time
from pathlib import Path

os.environ["CONSTRUCTIQ_LLM"] = "none"
os.environ.pop("NVIDIA_API_KEY", None)
os.environ.pop("GROQ_API_KEY", None)

RAIZ = Path(__file__).resolve().parents[1]
for p in (RAIZ, RAIZ / "backend" / "agente", RAIZ / "backend" / "motor"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from backend.integraciones import api  # noqa: E402
from backend.integraciones.canal import MAX_OPCIONES  # noqa: E402
from backend.integraciones.reporte import MensajeTerreno  # noqa: E402
from constructiq.agents import orchestrator as orq  # noqa: E402
from constructiq.domain.integrity import schedule_hash  # noqa: E402

TEXTO = "El hormigón del piso 6 viene atrasado {dias} días"


def linea_base(ruta: Path, baseline_s: float):
    """Carga la línea base congelada o la calcula una vez y la guarda."""
    if ruta.exists():
        with ruta.open("rb") as f:
            return pickle.load(f)
    t0 = time.perf_counter()
    from backend.integraciones.config import ConfigCalculo
    clave = tuple(sorted(ConfigCalculo().motor_cfg().items()))  # la de la demo
    base = api._programa_base.__wrapped__(None, clave, baseline_s)
    with ruta.open("wb") as f:
        pickle.dump(base, f)
    print(f"línea base calculada en {time.perf_counter() - t0:.1f} s -> {ruta}", file=sys.stderr)
    return base


class Registro:
    """Envuelve optimize_scenario del orquestador para medir cada etapa."""

    def __init__(self):
        self.etapas: list[dict] = []
        self._orig = orq.optimize_scenario

    def __enter__(self):
        def medido(*args, **kw):
            deadline = kw.get("deadline")
            cfg = kw.get("cfg") or (args[2] if len(args) > 2 else None)
            pedido = kw.get("time_s") or (cfg.cp_time_s if cfg else None)
            restante = None if deadline is None else round(deadline - time.perf_counter(), 3)
            t0 = time.perf_counter()
            r = self._orig(*args, **kw)
            cp = next((t for t in r.trace if t.get("tool") == "run_cp_sat"), None)
            salto = any(t.get("tool") == "skip_cp_sat" for t in r.trace)
            self.etapas.append(dict(
                etiqueta=r.label, cp_pedido_s=pedido, restante_al_entrar_s=restante,
                cp_efectivo_s=None if restante is None else round(max(0.0, min(pedido, restante)), 3),
                cp_sat_omitido=salto, cp_status=r.cpsat_status, cp_tiempo_s=cp.get("time_s") if cp else None,
                cp_makespan=cp.get("makespan") if cp else None, cota=r.lower_bound,
                heuristica=r.heuristic_makespan, elegido=r.schedule.method if r.schedule else None,
                makespan=r.schedule.makespan_h if r.schedule else None,
                etapa_s=round(time.perf_counter() - t0, 3)))
            return r

        orq.optimize_scenario = medido
        return self

    def __exit__(self, *exc):
        orq.optimize_scenario = self._orig


def motivo_no_ofrecida(a, propuesta, respuesta, vetos, ofrecidas, firmas):
    if a.id in ofrecidas:
        return None
    if getattr(a, "same_schedule_as", None):
        return f"mismo programa (huella) que {a.same_schedule_as}: no es una decisión distinta"
    if a.schedule.verification_status.value != "PASSED":
        return "veto del verificador independiente"
    if not a.approvable:
        return "no aprobable: falta " + ", ".join(a.missing_evidence) if a.missing_evidence else "no aprobable"
    if a.id in vetos:
        return "veto logístico: " + vetos[a.id]
    firma = (a.makespan_h, a.cost_clp, a.n_changes)
    if firma in firmas and firmas[firma] != a.id:
        return f"deduplicada por canal.opciones: misma firma (plazo, costo, cambios) que {firmas[firma]}"
    if len(ofrecidas) >= MAX_OPCIONES:
        return f"fuera del máximo de {MAX_OPCIONES} opciones"
    return "no ejecutable según la ficha de abastecimiento"


def correr(base, dias: int, tb: float, cp: float, hip: float, rep: int) -> dict:
    api._programa_base = lambda pisos, clave, b: base
    motor_cfg = dict(cp_time_s=cp, hypothesis_cp_time_s=hip)
    sesion = api.nueva_sesion(motor_cfg=motor_cfg, time_budget_s=tb)
    capturado = {}
    proponer = sesion.integracion.proponer

    def espia(*a, **k):
        t0 = time.perf_counter()
        r = proponer(*a, **k)
        capturado.update(r, proponer_s=round(time.perf_counter() - t0, 3))
        return r

    sesion.integracion.proponer = espia
    with Registro() as reg:
        t0 = time.perf_counter()
        resp = sesion.recibir(MensajeTerreno(mensaje_id=f"ho-p6-{dias}-{rep}", remitente="jefe_obra",
                                             texto=TEXTO.format(dias=dias)))
        total = round(time.perf_counter() - t0, 3)
    salida = dict(dias=dias, config=[tb, cp, hip], rep=rep, estado=resp.estado, total_s=total,
                  proponer_s=capturado.get("proponer_s"), texto_chat=resp.texto, etapas=reg.etapas,
                  base_makespan_h=base[2].makespan_h, base_hash=schedule_hash(base[2]))
    propuesta = capturado.get("propuesta")
    if propuesta is None:
        return salida
    ofrecidas = {o.alternativa_id for o in resp.alternativas}
    vetos = {}
    for d in resp.descartadas:
        nombre = d.split(":")[0]
        for a in propuesta.alternatives:
            if a.label == nombre:
                vetos[a.id] = d
    firmas = {}
    for o in resp.alternativas:
        a = next(x for x in propuesta.alternatives if x.id == o.alternativa_id)
        firmas[(a.makespan_h, a.cost_clp, a.n_changes)] = a.id
    dec = [t for t in propuesta.trace if t.get("type") == "decision"]
    restr = next((t["detail"] for t in dec if t["action"] == "restricciones_activas"), None)
    frente = next((t["detail"] for t in dec if t["action"] == "frente"), None)
    salida.update(
        propuesta_id=propuesta.id, recomendada=propuesta.recommended_id,
        pasivo_makespan_h=propuesta.passive_makespan_h, original_makespan_h=propuesta.baseline_makespan_h,
        frente=frente, restricciones_activas=None if restr is None else {k: v for k, v in restr.items()
                                                                         if k != "sample"},
        ofrecidas=[o.alternativa_id for o in resp.alternativas], descartadas=resp.descartadas,
        nota_calculo=getattr(resp, "nota_calculo", None),
        alternativas=[dict(
            id=a.id, nombre=a.label, metodo=a.schedule.method, makespan_h=a.makespan_h, cost_clp=a.cost_clp,
            n_changes=a.n_changes, disruption=a.disruption, recovered_h=a.recovered_h,
            residual_delay_h=a.residual_delay_h, verification=a.schedule.verification_status.value,
            approvable=a.approvable, dominated=a.dominated, missing_evidence=a.missing_evidence,
            cota_h=a.schedule.lower_bound_h, brecha=None if a.schedule.gap is None else round(a.schedule.gap, 4),
            huella=schedule_hash(a.schedule)[:16],
            motivo_no_ofrecida=motivo_no_ofrecida(a, propuesta, resp, vetos, ofrecidas, firmas))
            for a in propuesta.alternatives])
    return salida


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--linea-base", required=True, type=Path)
    ap.add_argument("--baseline-s", type=float, default=10)
    ap.add_argument("--dias", type=int, action="append", required=True)
    ap.add_argument("--config", action="append", required=True, help="time_budget_s,cp_time_s,hipotesis_s")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--salida", type=Path, required=True)
    args = ap.parse_args()
    base = linea_base(args.linea_base, args.baseline_s)
    resultados = json.loads(args.salida.read_text()) if args.salida.exists() else []
    for dias in args.dias:
        for c in args.config:
            tb, cp, hip = (float(x) for x in c.split(","))
            for rep in range(args.reps):
                r = correr(base, dias, tb, cp, hip, rep)
                resultados.append(r)
                args.salida.write_text(json.dumps(resultados, ensure_ascii=False, indent=1, default=str))
                a1 = next((a for a in r.get("alternativas", []) if a["id"] == "A1"), None)
                print(f"{dias:>2} d {c:>9} rep{rep}: {r['estado']:<14} total {r['total_s']:>6} s  "
                      f"ofrecidas={r.get('ofrecidas')}  A1="
                      + (f"{a1['makespan_h']} h {a1['metodo']} ({a1['motivo_no_ofrecida'] or 'ofrecida'})"
                         if a1 else "-"), flush=True)


if __name__ == "__main__":
    main()
