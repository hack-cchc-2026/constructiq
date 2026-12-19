"""Medición acotada de un proveedor LLM real en el agente de replanificación.

Corre los mismos escenarios sintéticos sin LLM y con el proveedor del entorno, y compara:
latencia y tokens informados por el proveedor, estado (``llm_status``), borradores descartados y
si la factibilidad cambia (no debe: el LLM no calcula ni verifica).

Uso (requiere CONSTRUCTIQ_LLM=nvidia, NVIDIA_API_KEY y NVIDIA_CHAT_MODEL en el entorno):
    python scripts/medir_llm.py --corridas 2 --max-llamadas 30 --out docs/motor/medicion_llm.json

Protecciones: tope duro de llamadas (las que exceden fallan sin salir a la red y rige el respaldo
determinista) y ningún texto del modelo se guarda en el resultado. No es una evaluación de calidad:
cuenta qué pasó con cada llamada en estos escenarios.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(RAIZ / "backend" / "motor"), str(RAIZ / "backend" / "agente")]

from constructiq.agents.llm import LLMError, NullProvider, provider_from_env  # noqa: E402
from constructiq.domain.integrity import schedule_hash  # noqa: E402
from constructiq.domain.models import DisruptionEvent, EventType  # noqa: E402
from constructiq.examples.synthetic_building import BuildingParams, build_project  # noqa: E402
from constructiq.planning.replanning import EngineConfig  # noqa: E402
from constructiq.storage.service import ReplanningService  # noqa: E402

CFG = EngineConfig(cp_time_s=30, hypothesis_cp_time_s=1, max_hypotheses=2, n_orders=4,
                   cp_deterministic_time=0.5)


class Tope:
    """Envuelve al proveedor: cuenta las llamadas y corta al llegar al tope."""

    def __init__(self, interno, maximo: int):
        self.interno, self.maximo, self.llamadas = interno, maximo, 0
        self.name, self.model = interno.name, getattr(interno, "model", None)
        self.registro: list[dict] = []

    def chat(self, messages, tools=None, timeout_s=30.0):
        if self.llamadas >= self.maximo:
            raise LLMError("tope de llamadas de la medición alcanzado")
        self.llamadas += 1
        t0 = time.perf_counter()
        try:
            out = self.interno.chat(messages, tools=tools, timeout_s=timeout_s)
        except LLMError as exc:
            self.registro.append(dict(ok=False, error=str(exc)[:120],
                                      ms=round((time.perf_counter() - t0) * 1000, 1)))
            raise
        self.registro.append(dict(ok=True, ms=out.get("latency_ms"), modelo=out.get("model"),
                                  tokens=(out.get("usage") or {}).get("total_tokens"),
                                  fin=out.get("finish_reason"), con_texto=bool(out.get("content")),
                                  con_herramientas=bool(out.get("tool_calls"))))
        return out


def escenarios():
    grua = DisruptionEvent(id="SIM-GRUA", type=EventType.RESOURCE_UNAVAILABLE, effective_h=0,
                           magnitude={"resource_id": "grua", "start_h": 26, "end_h": 120},
                           evidence=["SIM-parte-grua"], confidence=0.9)
    lluvia = DisruptionEvent(id="SIM-LLUVIA", type=EventType.WEATHER, effective_h=0,
                             magnitude={"resource_ids": ["grua"], "start_h": 50, "end_h": 98},
                             evidence=["SIM-pronostico"], confidence=0.8)
    return {"grua": [grua], "clima": [lluvia]}


def correr(llm, eventos, presupuesto_s):
    s = ReplanningService(build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1)), CFG, llm=llm)
    s.generate_baseline(time_s=2)
    t0 = time.perf_counter()
    p = s.submit_events(eventos, cut_h=0, time_budget_s=presupuesto_s)
    acciones = [t.get("action") for t in p.trace]
    return dict(
        segundos=round(time.perf_counter() - t0, 2), estado_propuesta=p.status.value,
        llm_status=getattr(p, "llm_status", None),
        redaccion_usada="redaccion_llm" in acciones, redaccion_descartada="redaccion_llm_descartada" in acciones,
        seleccion_usada="llm_seleccion" in acciones, seleccion_descartada="llm_seleccion_descartada" in acciones,
        omitido_sin_tiempo="llm_omitido_sin_tiempo" in acciones,
        # factibilidad por programa (huella -> aprobable, verificación); no incluye texto del modelo
        factibilidad={schedule_hash(a.schedule): [a.approvable, a.schedule.verification_status.value]
                      for a in p.alternatives},
        recomendada=None if p.recommended_id is None else schedule_hash(
            next(a for a in p.alternatives if a.id == p.recommended_id).schedule))


def percentil(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, round(q * (len(xs) - 1))))] if xs else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corridas", type=int, default=2, help="corridas por escenario")
    ap.add_argument("--max-llamadas", type=int, default=30)
    ap.add_argument("--presupuesto-s", type=float, default=30)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    real = provider_from_env("chat")
    if isinstance(real, NullProvider):
        sys.exit("Sin proveedor configurado (CONSTRUCTIQ_LLM, clave y modelo): nada que medir.")
    tope = Tope(real, a.max_llamadas)
    filas = []
    for nombre, eventos in escenarios().items():
        base = correr(NullProvider(), eventos, a.presupuesto_s)
        for i in range(a.corridas):
            r = correr(tope, eventos, a.presupuesto_s)
            comunes = set(base["factibilidad"]) & set(r["factibilidad"])
            r.update(escenario=nombre, corrida=i + 1, segundos_sin_llm=base["segundos"],
                     programas_comunes=len(comunes),
                     misma_factibilidad=all(base["factibilidad"][h] == r["factibilidad"][h] for h in comunes),
                     misma_recomendada=r["recomendada"] == base["recomendada"])
            filas.append(r)
            print(f"{nombre} #{i + 1}: {r['segundos']} s (sin LLM {base['segundos']} s), "
                  f"estado={(r['llm_status'] or {}).get('estado')}, redaccion usada={r['redaccion_usada']}, "
                  f"misma factibilidad={r['misma_factibilidad']}", flush=True)
    ok = [x for x in tope.registro if x["ok"]]
    ms = [x["ms"] for x in ok if x["ms"] is not None]
    resumen = dict(
        fecha=datetime.now(timezone.utc).isoformat(timespec="seconds"), proveedor=real.name,
        modelo_configurado=getattr(real, "model", None),
        modelos_que_respondieron=sorted({x["modelo"] for x in ok if x.get("modelo")}),
        llamadas=tope.llamadas, exitosas=len(ok), fallidas=len(tope.registro) - len(ok),
        errores=sorted({x["error"] for x in tope.registro if not x["ok"]}),
        latencia_ms=dict(p50=percentil(ms, .5), p95=percentil(ms, .95), max=max(ms) if ms else None),
        tokens_total=sum(x["tokens"] or 0 for x in ok),
        respuestas_sin_texto=sum(not x["con_texto"] and not x["con_herramientas"] for x in ok),
        corridas=len(filas), redaccion_usada=sum(f["redaccion_usada"] for f in filas),
        redaccion_descartada=sum(f["redaccion_descartada"] for f in filas),
        factibilidad_distinta=sum(not f["misma_factibilidad"] for f in filas),
        recomendada_distinta=sum(not f["misma_recomendada"] for f in filas))
    print(json.dumps(resumen, ensure_ascii=False, indent=2))
    if a.out:
        a.out.write_text(json.dumps(dict(resumen=resumen, corridas=filas, llamadas=tope.registro),
                                    ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
