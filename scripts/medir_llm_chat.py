"""Comparación A/B/C del LLM en la ruta real del chat (HO-P6, 12 pisos, misma línea base congelada).

A: sin LLM, presupuesto global 10 s.   B: Nemotron, 10 s.   C: Nemotron, 12 s.
Tiempos de cálculo: ConfigCalculo por defecto (10 / 8 / 1 con recuperación rápida); solo cambia
``time_budget_s`` y el proveedor. Mide latencia, llamadas, tokens y latencia del proveedor (lo que
el proveedor informa; nada estimado), estado del LLM, respaldo, redacciones descartadas, cuántas
veces se aplicó la reserva y si el LLM alteró algún resultado verificable (plazo, costo,
verificación, aprobabilidad, huella del programa recomendado).

Protecciones: tope duro de llamadas por corrida y en total (las que exceden fallan sin salir a la
red y rige el respaldo determinista); no se guarda ningún texto del modelo ni credenciales.

Uso:
    NVIDIA_CHAT_MODEL=<modelo> python scripts/medir_llm_chat.py --linea-base base.pkl --reps-llm 3 \
        --salida llm_abc.json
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

RAIZ = Path(__file__).resolve().parents[1]
for _p in (RAIZ, RAIZ / "backend" / "agente", RAIZ / "backend" / "motor"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from backend.integraciones import api  # noqa: E402
from backend.integraciones.config import ConfigCalculo  # noqa: E402
from backend.integraciones.reporte import MensajeTerreno  # noqa: E402
from constructiq.agents.llm import LLMError, NullProvider, provider_from_env  # noqa: E402
from constructiq.domain.integrity import schedule_hash  # noqa: E402

TEXTO = "El hormigón del piso 6 viene atrasado {dias} días"


class Tope:
    """Cuenta las llamadas al proveedor y corta al llegar al tope (sin salir a la red)."""

    def __init__(self, interno, maximo: int):
        self.interno, self.maximo, self.llamadas, self.fallas = interno, maximo, 0, 0
        self.name, self.model = interno.name, getattr(interno, "model", None)

    def chat(self, messages, tools=None, timeout_s=30.0):
        if self.llamadas >= self.maximo:
            raise LLMError("tope de llamadas de la medición alcanzado")
        self.llamadas += 1
        try:
            return self.interno.chat(messages, tools=tools, timeout_s=timeout_s)
        except LLMError:
            self.fallas += 1
            raise


def correr(base, huella, variante: str, tb: float, con_llm: bool, rep: int, dias: int, tope: int) -> dict:
    assert schedule_hash(base[2]) == huella, "la línea base cambió"
    api._programa_base = lambda pisos, clave, b: base
    calc = ConfigCalculo()
    sesion = api.nueva_sesion(motor_cfg=calc.motor_cfg(), time_budget_s=tb)
    proveedor = Tope(provider_from_env("chat"), tope) if con_llm else NullProvider()
    sesion.integracion.motor.llm = proveedor
    capt = {}
    proponer = sesion.integracion.proponer

    def espia(*a, **k):
        r = proponer(*a, **k)
        capt.update(r)
        return r

    sesion.integracion.proponer = espia
    t0 = time.perf_counter()
    resp = sesion.recibir(MensajeTerreno(mensaje_id=f"L-{variante}-{rep}", remitente="jefe_obra",
                                         texto=TEXTO.format(dias=dias)))
    total = time.perf_counter() - t0
    prop = capt.get("propuesta")
    out = dict(variante=variante, rep=rep, time_budget_s=tb, total_s=round(total, 3), estado=resp.estado)
    if prop is None:
        return out
    acciones = [t.get("action") for t in prop.trace if t.get("type") == "decision"]
    rec = next((a for a in prop.alternatives if a.id == prop.recommended_id), None)
    out.update(
        llm_status=prop.llm_status, llamadas_reales=getattr(proveedor, "llamadas", 0),
        fallas_proveedor=getattr(proveedor, "fallas", 0),
        reservas_aplicadas=acciones.count("reserva_tiempo_llm"),
        redaccion_usada=acciones.count("redaccion_llm"), redaccion_descartada=acciones.count("redaccion_llm_descartada"),
        seleccion_descartada=acciones.count("llm_seleccion_descartada"),
        llm_sin_tiempo=acciones.count("llm_omitido_sin_tiempo"), llm_no_disponible=acciones.count("llm_no_disponible"),
        impacto_pasivo_h=prop.passive_makespan_h - prop.baseline_makespan_h,
        recomendada=prop.recommended_id, rec_metodo=rec.schedule.method if rec else None,
        rec_h=rec.makespan_h if rec else None, rec_costo=rec.cost_clp if rec else None,
        rec_verificada=bool(rec and rec.schedule.verification_status.value == "PASSED"),
        rec_aprobable=bool(rec and rec.approvable), rec_huella=schedule_hash(rec.schedule)[:12] if rec else None,
        rec_recupera=bool(rec and rec.makespan_h <= prop.baseline_makespan_h),
        # integridad: lo que muestra el chat coincide con el motor (el LLM no puede cambiarlo)
        chat_coincide=bool(rec and resp.alternativas and resp.alternativas[0].alternativa_id == rec.id
                           and resp.alternativas[0].costo_clp == rec.cost_clp))
    return out


def pct(xs, p):
    xs = sorted(xs)
    return xs[max(0, min(len(xs) - 1, round(p / 100 * (len(xs) - 1))))] if xs else None


def resumen(filas):
    lat = [f["total_s"] for f in filas]
    st = [f.get("llm_status") or {} for f in filas]
    tokens = [s.get("tokens") for s in st if s.get("tokens") is not None]
    return dict(n=len(filas), p50_s=pct(lat, 50), p95_s=pct(lat, 95),
                desv_s=round(statistics.pstdev(lat), 3) if len(lat) > 1 else 0.0,
                estados_llm={e: sum(s.get("estado") == e for s in st) for e in ("sin_llm", "llm_activo", "respaldo_determinista")},
                llamadas=sum(f.get("llamadas_reales", 0) for f in filas),
                fallas=sum(f.get("fallas_proveedor", 0) for f in filas),
                tokens_total=sum(tokens) if tokens else None,
                latencia_proveedor_ms=[s.get("latencia_ms") for s in st if s.get("latencia_ms") is not None],
                redaccion_usada=sum(f.get("redaccion_usada", 0) for f in filas),
                redaccion_descartada=sum(f.get("redaccion_descartada", 0) for f in filas),
                sin_tiempo=sum(f.get("llm_sin_tiempo", 0) for f in filas),
                reserva_una_vez=all(f.get("reservas_aplicadas") == (0 if f["variante"] == "A" else 1) for f in filas),
                recupera=sum(f.get("rec_recupera", False) for f in filas),
                verificadas=sum(f.get("rec_verificada", False) for f in filas),
                costo_max=max((f.get("rec_costo") or 0 for f in filas), default=None),
                chat_coincide=sum(f.get("chat_coincide", False) for f in filas))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--linea-base", required=True, type=Path)
    ap.add_argument("--dias", type=int, default=5)
    ap.add_argument("--reps-a", type=int, default=5)
    ap.add_argument("--reps-llm", type=int, default=3)
    ap.add_argument("--tope-por-corrida", type=int, default=6)
    ap.add_argument("--salida", type=Path, required=True)
    a = ap.parse_args()
    with a.linea_base.open("rb") as f:
        base = pickle.load(f)
    huella = schedule_hash(base[2])
    datos = dict(linea_base=huella, dias=a.dias, modelo=os.environ.get("NVIDIA_CHAT_MODEL"), corridas={})
    for variante, tb, con_llm, reps in (("A", 10, False, a.reps_a), ("B", 10, True, a.reps_llm),
                                        ("C", 12, True, a.reps_llm)):
        filas = []
        for rep in range(reps):
            f = correr(base, huella, variante, tb, con_llm, rep, a.dias, a.tope_por_corrida)
            filas.append(f)
            st = f.get("llm_status") or {}
            print(f"{variante} rep{rep} {f['total_s']:6.2f} s llm={st.get('estado')} llamadas={f.get('llamadas_reales')} "
                  f"tokens={st.get('tokens')} desc={f.get('redaccion_descartada')} reservas={f.get('reservas_aplicadas')} "
                  f"rec={f.get('recomendada')} {f.get('rec_h')} h ${f.get('rec_costo')} recupera={f.get('rec_recupera')}",
                  flush=True)
        datos["corridas"][variante] = dict(time_budget_s=tb, con_llm=con_llm, filas=filas, resumen=resumen(filas))
        a.salida.write_text(json.dumps(datos, ensure_ascii=False, indent=1, default=str))
        print("==", variante, json.dumps(datos["corridas"][variante]["resumen"], ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
