"""Demo reproducible de punta a punta del motor y el agente (offline, sin APIs).

Uso, desde la raiz del repo:
    python scripts/demo_motor.py               # caso base, 12 pisos
    python scripts/demo_motor.py --pisos 4     # version rapida
    python scripts/demo_motor.py --out docs/demo

Recorre:
 1. el programa base;
 2. un atraso de acero informado por abastecimiento, primero sin evidencia y luego con ella;
 3. el impacto pasivo, la optimizacion, la verificacion, Pareto y la economia;
 4. un cambio de inventario antes de aprobar, que hace vencer la propuesta, y su recalculo;
 5. la aprobacion humana y la conciliacion;
 6. una falla de grua, su rechazo con restricciones del jefe de obra, la nueva propuesta y su aprobacion;
 7. un evento sin impacto;
 8. una segunda contingencia con el LLM caido;
 9. el historial y las transiciones auditadas.

Todas las cifras de la salida las calcula el motor. Los supuestos del caso base son ficticios
(ver docs/motor/informe_mapeo_caso_base.md).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))  # paquete abastecimiento

from constructiq.adapters.caso_base_adapter import build_from_caso_base  # noqa: E402
from constructiq.agents.feedback import parse_feedback  # noqa: E402
from constructiq.agents.llm import LLMError  # noqa: E402
from constructiq.domain.models import DisruptionEvent, EventType  # noqa: E402
from constructiq.planning.replanning import EngineConfig  # noqa: E402
from constructiq.storage.service import ReplanningService  # noqa: E402

from abastecimiento.caso import cargar  # noqa: E402
from abastecimiento.integracion import Integracion, desde_programa  # noqa: E402
from abastecimiento.inventario import Corte  # noqa: E402
from abastecimiento.modelos import AtrasoDespacho  # noqa: E402

LOG: list[dict] = []


def paso(n, titulo, **datos):
    LOG.append({"paso": n, "titulo": titulo, **datos})
    print(f"\n[{n:02d}] {titulo}")
    for k, v in datos.items():
        print(f"     {k}: {v}")


def resumen_propuesta(p):
    alts = [{"id": a.id, "etiqueta": a.label, "termino_h": a.makespan_h, "costo_clp": a.cost_clp,
             "recupera_h": a.recovered_h, "aprobable": a.approvable, "dominada": a.dominated,
             "falta_evidencia": a.missing_evidence,
             "costo_cotizado": a.economics.get("cost_known", True)} for a in p.alternatives]
    m = next((t for t in p.trace if t.get("type") == "run_metrics"), {})
    return {"id": p.id, "estado": p.status.value, "eventos": p.event_ids, "base_h": p.baseline_makespan_h,
            "pasivo_h": p.passive_makespan_h, "recomendada": p.recommended_id, "alternativas": alts,
            "ruta_harness": m.get("path"), "llamadas_herramientas": m.get("tool_calls"),
            "tiempo_solver_s": m.get("solver_time_s")}


class LLMCaido:
    name = "caido"

    def chat(self, messages, tools=None, timeout_s=30.0):
        raise LLMError("proveedor no disponible (simulado)")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--pisos", type=int, default=12)
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    t0 = time.perf_counter()
    cfg = EngineConfig(cp_time_s=60, hypothesis_cp_time_s=20, n_orders=8, workers=4, max_hypotheses=2,
                       epsilon_steps_h=(48,), cp_deterministic_time=6.0)

    datos = cargar()
    datos["demo"]["pisos_tipo"] = a.pisos
    proyecto, _, _ = build_from_caso_base(datos)
    motor = ReplanningService(proyecto, cfg)
    base = motor.generate_baseline()
    paso(1, "Programa base verificado", actividades=len(proyecto.activities), pisos=a.pisos,
         termino_h=base.makespan_h, verificacion=base.verification_status.value)

    svc = desde_programa(motor.ws, datos)
    puente = Integracion(motor, svc, datos)
    lote = sorted(svc.lotes.values(), key=lambda l: l.fecha_necesaria)
    acero = next(l for l in lote if l.material.value == "acero" and l.fecha_necesaria > svc.hoy)
    svc.registrar(AtrasoDespacho(lote_id=acero.id, fecha=svc.hoy, dias=10))
    paso(2, "Abastecimiento informa atraso de acero", lote=acero.id, dias=10, partidas=len(acero.partidas))

    r = puente.proponer({})
    paso(3, "Sin respaldo del imprevisto: el agente pide evidencia (no calcula)", estado=r["estado"],
         pendientes=[p["motivo"] for p in r["pendientes"]][:3])

    r = puente.proponer({acero.id: ["guia_despacho_reprogramada"]}, time_budget_s=60)
    p1 = r["propuesta"]
    paso(4, "Con evidencia: impacto pasivo, optimizacion, verificacion y Pareto", **resumen_propuesta(p1))

    kg = 1000
    svc.inventario.registrar(svc, Corte(version_base=len(svc.inventario.historial), fecha=svc.hoy, fisico_kg=kg,
                                        certificado_kg=kg, reservas_kg={}, evidencia_bodega="conteo_bodega",
                                        evidencia_calidad="certificado_colada"))
    try:
        puente.aprobar(p1.id, p1.recommended_id, "jefe_obra")
        venc = "aprobada (no esperado)"
    except Exception as exc:
        venc = f"bloqueada: {exc}"
    paso(5, "Bodega registra un corte de inventario antes de aprobar", resultado=venc)

    r = puente.proponer({acero.id: ["guia_despacho_reprogramada"]}, time_budget_s=60)
    p2 = r["propuesta"]
    paso(6, "Recalculo con el inventario vigente", **resumen_propuesta(p2))
    if p2.recommended_id:
        prog = puente.aprobar(p2.id, p2.recommended_id, "jefe_obra")
        paso(7, "Aprobacion humana y conciliacion con abastecimiento", version=motor.ws.project.version,
             termino_h=prog.makespan_h, decidido_por=p2.decided_by)

    t = motor.ws.approved.makespan_h // 3
    grua = DisruptionEvent(id="EV-GRUA-1", type=EventType.RESOURCE_UNAVAILABLE, effective_h=motor.ws.project.status_h,
                           magnitude={"resource_id": "grua", "start_h": t, "end_h": t + 120},
                           evidence=["parte_mantencion_grua"], confidence=0.9)
    p3 = motor.submit_events([grua], cut_h=motor.ws.project.status_h, time_budget_s=60)
    paso(8, "Falla de grua (120 h)", **resumen_propuesta(p3))
    p4 = None
    texto = "No puedo contratar otra cuadrilla. Tengo un presupuesto adicional de 500.000 CLP"
    if p3.status.value == "PROPOSED":
        motor.reject(p3.id, "jefe_obra", texto, category="RESOURCE")
        fc = parse_feedback(texto)
        paso(9, "Jefe de obra rechaza con restricciones", categoria="RESOURCE", interpretado=fc.describe(),
             no_interpretado=fc.unparsed)
        p4 = motor.replan(cut_h=motor.ws.project.status_h, constraints=fc, time_budget_s=60)
        paso(10, "Nueva propuesta bajo las restricciones", **resumen_propuesta(p4))
        if p4.recommended_id:
            motor.approve(p4.id, p4.recommended_id, "jefe_obra")
            paso(11, "Aprobada", version=motor.ws.project.version, termino_h=motor.ws.approved.makespan_h)

    lejos = motor.ws.approved.makespan_h + 500
    p5 = motor.submit_events([DisruptionEvent(id="EV-GRUA-2", type=EventType.RESOURCE_UNAVAILABLE, effective_h=0,
                                              magnitude={"resource_id": "grua", "start_h": lejos, "end_h": lejos + 24},
                                              evidence=["parte"], confidence=0.9)])
    paso(12, "Evento sin impacto en el programa vigente", estado=p5.status.value)

    motor.llm = LLMCaido()
    t2 = motor.ws.approved.makespan_h // 2
    p6 = motor.submit_events([DisruptionEvent(id="EV-GRUA-3", type=EventType.RESOURCE_UNAVAILABLE,
                                              effective_h=motor.ws.project.status_h,
                                              magnitude={"resource_id": "grua", "start_h": t2, "end_h": t2 + 72},
                                              evidence=["parte"], confidence=0.9)],
                             cut_h=motor.ws.project.status_h, time_budget_s=60)
    paso(13, "Segunda contingencia con el LLM caido: respaldo determinista", **resumen_propuesta(p6),
         falla_llm_registrada=any(x.get("action") == "llm_no_disponible" for x in p6.trace))

    paso(14, "Historial", acciones=[(h["version"], h["action"]) for h in motor.history])
    paso(15, "Registro de eventos", eventos={k: v.state for k, v in motor.events.items()})
    tr = motor.transitions(p4.id) if p4 is not None else []
    paso(16, "Transiciones auditadas de la propuesta aprobada (falla de grua)",
         transiciones=[f"{t['from_state']}->{t['to_state']} ({t['actor']})" for t in tr])
    paso(17, "Fin", tiempo_total_s=round(time.perf_counter() - t0, 1))

    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / f"demo_{a.pisos}_pisos.json").write_text(json.dumps(LOG, indent=2, ensure_ascii=False, default=str))
        print(f"\nSalida en {out}/demo_{a.pisos}_pisos.json")


if __name__ == "__main__":
    main()
