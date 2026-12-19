"""Auditoría de monotonía del impacto pasivo (ruta real del chat, sin LLM, datos ficticios).

Para cada atraso d envía «El <material> del piso <piso> viene atrasado <d> días» a una sesión nueva
sobre la MISMA línea base congelada (comprobada por ``schedule_hash``) y registra, sin CP-SAT:
texto, evento normalizado, lote, fechas de entrega original y modificada, disponibilidad efectiva,
corte, eventos ACTIVITY_DELAY (``not_before_h``), restricciones de suministro aplicadas al proyecto,
release_h de cada actividad, programa pasivo (inicio de cada actividad) y su término.

Después separa las causas de una no monotonía:
  * entrada: el vector de release_h (eventos + suministro) de d2 no domina al de d1;
  * algoritmo: el vector sí domina y aun así el término pasivo baja (anomalía del esquema serial).

Uso:
    python scripts/monotonia_pasivo.py --linea-base base.pkl --desde 0 --hasta 21 --salida monotonia.json
"""
from __future__ import annotations

import argparse
import json
import os
import pickle
import sys
from pathlib import Path

os.environ["CONSTRUCTIQ_LLM"] = "none"
for _k in ("NVIDIA_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(_k, None)

RAIZ = Path(__file__).resolve().parents[1]
for _p in (RAIZ, RAIZ / "backend" / "agente", RAIZ / "backend" / "motor"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from backend.abastecimiento import reglas  # noqa: E402
from backend.integraciones import api  # noqa: E402
from backend.integraciones.normalizador import procesar  # noqa: E402
from backend.integraciones.reporte import MensajeTerreno  # noqa: E402
from constructiq.agents import orchestrator as orq  # noqa: E402
from constructiq.domain.integrity import schedule_hash  # noqa: E402

TEXTO = "El {material} del piso {piso} viene atrasado {dias} días"
SIN_CPSAT = dict(use_cpsat=False, cp_time_s=1, hypothesis_cp_time_s=0.1, max_hypotheses=0, n_orders=2)


def cargar(ruta: Path):
    with ruta.open("rb") as f:
        return pickle.load(f)


def corrida(ruta: Path, huella: str, piso: int, material: str, dias: int, orden: str = "serial") -> dict:
    base = cargar(ruta)  # copia nueva por corrida: ninguna corrida contamina a otra
    assert schedule_hash(base[2]) == huella, "la línea base cambió"
    api._programa_base = lambda pisos, clave, b: base
    sesion = api.nueva_sesion(motor_cfg=dict(SIN_CPSAT, passive_order=orden), time_budget_s=30)
    svc, integ = sesion.svc, sesion.integracion
    texto = TEXTO.format(material=material, piso=piso, dias=dias)
    try:
        reporte, res = procesar(MensajeTerreno(mensaje_id=f"M-{dias}", remitente="jefe_obra", texto=texto), svc, None)
    except Exception as error:  # se registra: el barrido no oculta fallas del normalizador
        return dict(dias=dias, texto=texto, huella_base=huella[:12], error=f"{type(error).__name__}: {error}"[:300])
    fila = dict(dias=dias, texto=texto, huella_base=huella[:12], estado_normalizacion=res.estado.value,
                lote=res.lote_id, hoy=svc.hoy.isoformat())
    lote = svc.lotes.get(res.lote_id) if res.lote_id else None
    if lote is not None:
        prov = svc.proveedores[lote.proveedor_id]
        fila.update(entrega_original=lote.fecha_entrega.isoformat(),
                    disponible_original=str(reglas.fecha_disponible(lote, prov, svc.hoy)))
    capt: dict = {}
    proponer, pasivo = integ.proponer, orq.passive_impact

    def espia_pasivo(proyecto, referencia, *args):
        s, rep = pasivo(proyecto, referencia, *args)
        capt["release"] = {a.id: a.release_h or 0 for a in proyecto.activities}
        capt["pasivo"] = {x.activity_id: x.start_h for x in s.activities} if s else None
        capt["metodo"] = s.method if s else None
        capt["C"] = s.makespan_h if s else None
        capt["C_ref"] = referencia.makespan_h
        return s, rep

    orq.passive_impact = espia_pasivo
    try:
        if res.estado.value == "listo":
            svc.registrar(res.novedad)
            fila["entrega_modificada"] = lote.fecha_entrega.isoformat() if lote else None
            fila["disponible_efectiva"] = (str(reglas.fecha_disponible(lote, svc.proveedores[lote.proveedor_id], svc.hoy))
                                           if lote else None)
            sesion.evidencias.setdefault(res.lote_id, []).extend(res.evidencia)
            r = proponer(dict(sesion.evidencias), time_budget_s=30)
            fila["estado"] = r["estado"]
            fila["pendientes"] = [p["motivo"] for p in r.get("pendientes", [])]
            fila["eventos"] = [dict(id=e.id.split("-")[-1], activity_id=e.magnitude.get("activity_id"),
                                    not_before_h=e.magnitude.get("not_before_h"), corte_h=e.effective_h,
                                    descripcion=e.description) for e in r.get("eventos", [])]
    finally:
        orq.passive_impact = pasivo
    ref = base[2].by_id()
    if capt.get("C") is not None:
        fila.update(C_pasivo=capt["C"], C_ref=capt["C_ref"], impacto_h=capt["C"] - capt["C_ref"], metodo=capt["metodo"])
        fila["actividades_movidas"] = sum(1 for k, s in capt["pasivo"].items() if k in ref and s != ref[k].start_h)
        fila["_release"] = capt["release"]
        fila["_pasivo"] = capt["pasivo"]
    return fila


def domina(a: dict, b: dict) -> bool:
    return all(a.get(k, 0) >= v for k, v in b.items())


def analizar(filas: list[dict]) -> list[dict]:
    hallazgos = []
    con = [f for f in filas if "C_pasivo" in f]
    for i, f1 in enumerate(con):
        for f2 in con[i + 1:]:
            if f2["C_pasivo"] >= f1["C_pasivo"]:
                continue
            dom = domina(f2["_release"], f1["_release"])
            menores = sorted(k for k, v in f1["_release"].items() if f2["_release"].get(k, 0) < v)
            adelantadas = sorted(k for k, s in f2["_pasivo"].items() if s < f1["_pasivo"].get(k, s))
            hallazgos.append(dict(d1=f1["dias"], d2=f2["dias"], C1=f1["C_pasivo"], C2=f2["C_pasivo"],
                                  release_domina=dom, release_menores=menores[:20],
                                  n_release_menores=len(menores), n_adelantadas=len(adelantadas),
                                  adelantadas=adelantadas[:20],
                                  causa="algoritmo (esquema serial)" if dom else "entrada (restricciones)"))
    return hallazgos


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--linea-base", type=Path, required=True)
    ap.add_argument("--piso", type=int, default=6)
    ap.add_argument("--material", default="hormigón")
    ap.add_argument("--desde", type=int, default=0)
    ap.add_argument("--hasta", type=int, default=21)
    ap.add_argument("--orden", default="serial", help="serial | por_recurso (EngineConfig.passive_order)")
    ap.add_argument("--salida", type=Path, required=True)
    a = ap.parse_args()
    huella = schedule_hash(cargar(a.linea_base)[2])
    filas = []
    for d in range(a.desde, a.hasta + 1):
        f = corrida(a.linea_base, huella, a.piso, a.material, d, a.orden)
        filas.append(f)
        print(f"d={d:2d} {str(f.get('estado_normalizacion', f.get('error','')))[:40]:>10} lote={f.get('lote')} entrega {f.get('entrega_original')}"
              f"→{f.get('entrega_modificada')} disp={f.get('disponible_efectiva')} estado={f.get('estado')} "
              f"eventos={len(f.get('eventos', []))} nb={[e['not_before_h'] for e in f.get('eventos', [])][:3]} "
              f"C={f.get('C_pasivo')} impacto={f.get('impacto_h')} movidas={f.get('actividades_movidas')}", flush=True)
    hallazgos = analizar(filas)
    for h in hallazgos:
        print("NO MONÓTONO", {k: v for k, v in h.items() if k not in ("release_menores", "adelantadas")})
    a.salida.write_text(json.dumps(dict(huella_base=huella, orden=a.orden, piso=a.piso, material=a.material, filas=filas, hallazgos=hallazgos),
                                   ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
