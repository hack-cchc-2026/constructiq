"""La gerencia dice lo mismo que el chat: ahorro, costo total de las opciones, nombres y término.

Solo presentación: los textos salen de textos.py y nombres.py, los mismos del chat. Caso de 2 pisos
(HO-P2 atrasado 20 días), como test_gerencia.py.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("constructiq.adapters.caso_base_adapter")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from .api import crear_router
from .gantt import crear_router_gantt
from .gerencia import crear_router_gerencia
from .msproject import fecha_termino
from .test_gerencia import aprobar, enviar, resumen, sesion, sin_codigo  # noqa: F401 (fixture sesion)
from .test_api import opcion_a_aprobar

JEFE = {"remitente": "jefe_obra"}
# Jerga que un gerente no tiene por qué entender (punto 5).
JERGA = re.compile(r"orden vigente|pasivo|CLP históricos|histórico|prima|holgura|Menor perturbaci|"
                   r"\d h\b|alcance logístico|del motor", re.IGNORECASE)


@pytest.fixture
def cliente(sesion):
    """Chat, Gantt y gerencia sobre la misma sesión."""
    app = FastAPI()
    for router in (crear_router(lambda: sesion), crear_router_gantt(lambda: sesion),
                   crear_router_gerencia(lambda: sesion)):
        app.include_router(router)
    return TestClient(app)


def _visible(r):
    """Los textos (valores, no nombres de campos) que muestra la gerencia. Quedan fuera los ids y
    ``estimacion_gg``, salvo ``resumen_chat`` y ``detalle_chat``: su ``resumen`` es el texto de
    abastecimiento, que se conserva por compatibilidad y la pantalla ya no muestra."""
    textos = []

    def juntar(x, clave=None):
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "estimacion_gg" and isinstance(v, dict):
                    textos.extend(v.get(c, "") for c in ("resumen_chat", "detalle_chat"))
                elif k not in ("referencia", "lote", "material", "tipo", "estado", "semaforo"):
                    juntar(v, k)
        elif isinstance(x, list):
            for v in x:
                juntar(v, clave)
        elif isinstance(x, str):
            textos.append(x)
    juntar({k: r[k] for k in ("estado", "visor", "riesgos", "desviaciones", "acciones", "presupuesto")})
    return "\n".join(textos)


def test_ahorro_costos_y_nombres_iguales_al_chat(sesion, cliente):
    chat = enviar(cliente)
    r = resumen(cliente)
    pendiente = next(a for a in r["acciones"] if a["estado"] == "pendiente_de_decision")

    # 1. Ahorro: el mismo objeto que el chat, con el párrafo nuevo y el detalle en UF en chico.
    assert pendiente["estimacion_gg"] == chat["estimacion_gg"]
    if chat["estimacion_gg"]:
        gg = pendiente["estimacion_gg"]
        assert re.fullmatch(r"Recuperar (el|los) [\d,]+ días? ahorra unos \$\d+,\d M en gastos generales "
                            r"\(supuesto: .+\)\.( Estimación provisional\.)?", gg["resumen_chat"]), gg["resumen_chat"]
        assert gg["detalle_chat"].startswith("Detalle: ") and " UF" in gg["detalle_chat"]
        assert "CLP" not in gg["detalle_chat"] and "Ahorro bruto" not in gg["resumen_chat"]

    # 2. Costo total de cada opción: el mismo texto del chat; con atraso, nunca solo «$0».
    assert [o["costo_texto"] for o in pendiente["opciones"]] == [o["costo_texto"] for o in chat["alternativas"]]
    for o in pendiente["opciones"]:
        assert o["costo_texto"], o
        if o["dias"] and o["dias"] > 0:
            assert "por atraso" in o["costo_texto"] or "costo del atraso sin dato" in o["costo_texto"], o
            assert not re.fullmatch(r"\$0( extra)?", o["costo_texto"]), o
    rec = next((o for o in pendiente["opciones"] if o["recomendada"]), pendiente["opciones"][0])
    assert pendiente["costo_texto"] == rec["costo_texto"]

    # 3. Nombres: los mismos nombres amigables del chat (la gerencia deja el código en chico).
    assert [sin_codigo(o["nombre"]) for o in pendiente["opciones"]] == [o["nombre"] for o in chat["alternativas"]]

    # 5. Sin jerga en lo que se ve.
    assert not JERGA.search(_visible(r)), JERGA.search(_visible(r))


def test_termino_de_gerencia_y_gantt_coinciden_tras_aprobar(sesion, cliente):
    """Punto 4: una sola función (msproject.fecha_termino) para el Gantt del chat y la gerencia."""
    antes = cliente.get("/terreno/plan/gantt", params=JEFE).json()
    assert resumen(cliente)["estado"]["termino_vigente"] == antes["termino_nuevo"]

    chat = enviar(cliente)
    opcion = opcion_a_aprobar(chat)
    aprobar(cliente, chat, opcion)
    r = resumen(cliente)
    g = cliente.get("/terreno/plan/gantt", params=JEFE).json()
    assert g["version"] == r["version"] == 2
    assert r["estado"]["termino_vigente"] == g["termino_nuevo"]
    assert r["estado"]["termino_base"] == g["termino_antes"]  # una sola aprobación: el plan base es el anterior
    proyecto, programa = sesion.motor.ws.project, sesion.motor.ws.approved
    assert g["termino_nuevo"] == fecha_termino(proyecto, programa.makespan_h).isoformat()

    # La decisión aprobada: el mismo costo total que tenía la opción en el chat.
    aprobada = next(a for a in r["acciones"] if a["estado"] == "aprobada")
    assert aprobada["costo_texto"] == opcion["costo_texto"]
    assert not JERGA.search(_visible(r)), JERGA.search(_visible(r))


def test_fecha_termino_en_la_zona_del_proyecto():
    """Fin a las 23:00 del 24 en Chile (UTC−3) es el 24, aunque en UTC ya sea el 25."""
    chile = timezone(timedelta(hours=-3))
    proyecto = SimpleNamespace(start=datetime(2028, 3, 1, 0, 0, tzinfo=chile))
    horas = (datetime(2028, 3, 24, 23, 0, tzinfo=chile) - proyecto.start).total_seconds() / 3600
    assert fecha_termino(proyecto, horas).isoformat() == "2028-03-24"


def test_ninguna_duracion_en_horas_aunque_otro_modulo_la_redacte_asi(cliente, monkeypatch):
    """El borrador de abastecimiento dice «se mueve el término de obra en 24 h» cuando el lote ya mueve
    el término (depende del programa base de cada máquina). La gerencia lo muestra en días."""
    from . import gerencia
    original = gerencia.informe

    def con_horas(svc):
        datos = original(svc)
        for t in datos["tareas"]:
            t["dato_pendiente"] = f"Desde el 3 de marzo se mueve el término de obra en 24 h. {t['dato_pendiente']}"
            t["accion"] = f"{t['accion']} (holgura 36.0 h)"
        return datos
    monkeypatch.setattr(gerencia, "informe", con_horas)
    r = cliente.get("/terreno/gerencia/resumen").json()
    gestiones = [a for a in r["acciones"] if a["tipo"] == "abastecimiento"]
    assert gestiones, "el caso debe tener al menos una gestión de abastecimiento"
    for a in gestiones:
        assert "se mueve el término de obra en 1 día." in a["detalle"]
        assert "36.0 h" not in a["titulo"] and "2 días" in a["titulo"]
    assert not re.search(r"\d ?h\b", _visible(r)), re.search(r"\d ?h\b", _visible(r))


def test_la_pantalla_de_gerencia_usa_los_textos_del_chat(cliente):
    html = cliente.get("/terreno/gerencia").text
    for esperado in ("a.estimacion_gg.resumen_chat", "a.estimacion_gg.detalle_chat", "o.costo_texto"):
        assert esperado in html
    for jerga in ("de holgura", "sin holgura", "Motor calibrado", "Alternativas del motor", "alcance logístico",
                  "pesos de referencia", "alternativas aprobadas"):
        assert jerga not in html, jerga
