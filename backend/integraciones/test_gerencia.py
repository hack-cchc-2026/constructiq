"""Vista de gerencia: el resumen sale de la sesión y de abastecimiento, y cambia al aprobar.

Usa el caso base con 2 pisos, como test_api.py. Las fechas y términos se leen del motor (la línea
base de CP-SAT cambia según la máquina) y las propuestas usan un atraso de 20 días, que siempre
tiene impacto.
"""
import json
from datetime import date, timedelta

import pytest

pytest.importorskip("constructiq.adapters.caso_base_adapter")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from .api import crear_app_demo, crear_router, nueva_sesion
from .gerencia import CALIBRACION, CASO_BASE, MAX_LOTES, _lote, costo_diario_desde_entorno, crear_router_gerencia

RAPIDO = dict(pisos=2, motor_cfg=dict(cp_time_s=2, hypothesis_cp_time_s=1, max_hypotheses=1),
              baseline_s=2, time_budget_s=10)
FRASE_PROPUESTA = "El hormigón del piso 2 viene atrasado 20 días"


@pytest.fixture
def sesion():
    return nueva_sesion(**RAPIDO)


def _cliente(sesion, **kw):
    app = FastAPI()
    app.include_router(crear_router(lambda: sesion))
    app.include_router(crear_router_gerencia(lambda: sesion, **kw))
    return TestClient(app)


@pytest.fixture
def cliente(sesion):
    return _cliente(sesion)


def resumen(cliente):
    r = cliente.get("/terreno/gerencia/resumen")
    assert r.status_code == 200, r.text
    return r.json()


def dias(horas):
    d = round(horas / 24, 1)
    return int(d) if d == int(d) else d


def pisos(proyecto, programa):
    tramos, salida = programa.by_id(), {}
    for a in proyecto.activities:
        if a.floor is not None:
            s = tramos[a.id]
            a0, b0 = salida.get(a.floor, (s.start_h, s.end_h))
            salida[a.floor] = (min(a0, s.start_h), max(b0, s.end_h))
    return salida


def aprobar_propuesta(cliente):
    chat = cliente.post("/terreno/mensaje", json=dict(mensaje_id="WA-1", remitente="jefe_obra",
                                                      texto=FRASE_PROPUESTA)).json()
    assert chat["estado"] == "propuesta"
    return chat


def test_panel_se_sirve(cliente):
    r = cliente.get("/terreno/gerencia")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    for esperado in ("/terreno/gerencia/resumen", "#050607", "#FF6B1A", "#43C6DB", "Mona Sans",
                     "INTERVALO_MS", "Caso real"):
        assert esperado in r.text


def test_resumen_con_el_plan_base(sesion, cliente):
    r = resumen(cliente)
    proyecto, programa = sesion.motor.ws.project, sesion.motor.ws.approved
    k = r["indicadores"]
    assert r["version"] == 1 and r["hoy"] == str(sesion.svc.hoy)
    termino = str((proyecto.start + timedelta(hours=programa.makespan_h)).date())
    assert k["desvio"] == dict(semaforo="verde", dias=0, termino_base=termino, termino_vigente=termino,
                               pendiente_dias=None)
    assert k["costo"]["semaforo"] == "verde" and k["costo"]["clp"] == 0
    assert k["decisiones"] | dict(ultimas_aprobadas=[], por_decidir=[]) == dict(
        semaforo="verde", aprobadas=0, pendientes=0, ultimas_aprobadas=[], por_decidir=[])

    # Lotes: sin riesgos, las próximas entregas con su holgura (de Integracion.sensibilidad).
    lotes = k["lotes"]
    assert lotes["semaforo"] == "verde" and lotes["en_riesgo"] == 0
    assert 1 <= len(lotes["lotes"]) <= MAX_LOTES
    necesarias = [l["fecha_necesaria"] for l in lotes["lotes"]]
    assert necesarias == sorted(necesarias)
    for l in lotes["lotes"]:
        curva = sesion.integracion.sensibilidad.lote(l["lote"])
        assert l["holgura_dias"] == curva["holgura_dias"] and not l["en_riesgo"]
        assert l["fecha_limite"] == (str(curva["fecha_limite_sin_impacto"]) if curva["fecha_limite_sin_impacto"] else None)

    # Gantt: sin aprobaciones solo está el plan vigente, por piso.
    g = r["gantt"]
    assert g["anterior"] is None and g["pisos_cambiados"] == [] and g["version"] == 1
    esperado = pisos(proyecto, programa)
    assert [p["piso"] for p in g["vigente"]] == sorted(esperado)
    for p in g["vigente"]:
        a, b = esperado[p["piso"]]
        assert p["inicio"][:16] == (proyecto.start + timedelta(hours=a)).isoformat()[:16]
        assert p["fin"][:16] == (proyecto.start + timedelta(hours=b)).isoformat()[:16]


def test_caso_real_sale_del_caso_base_y_de_la_calibracion(cliente):
    c = resumen(cliente)["caso_real"]
    caso = json.loads(CASO_BASE.read_text(encoding="utf-8"))
    calibracion = json.loads(CALIBRACION.read_text(encoding="utf-8"))
    assert (c["plazo_planificado_meses"], c["plazo_real_meses"]) == (18, 23)
    assert (c["rendimiento_proyectado_pisos_mes"], c["rendimiento_real_pisos_mes"]) == (2, 1.33)
    assert c["plazo_real_meses"] == caso["resultado_real"]["plazo_real_meses"]
    medido = next(x for x in calibracion["resultados"] if x["config"] == c["motor_cuadrillas"])
    assert c["motor_pisos_mes"] == medido["pisos_por_mes"] == 1.33 and c["motor_cuadrillas"] == "2-2-1-1"
    assert "validar" in c["nota"] and c["obra"].startswith("Edificio Brisas de Costa Laguna")


def test_propuesta_pendiente_y_luego_aprobada(sesion, cliente):
    chat = aprobar_propuesta(cliente)
    propuesta = sesion.motor.proposals[chat["propuesta_id"]]
    k = resumen(cliente)["indicadores"]
    impacto = dias(max(0, propuesta.passive_makespan_h - propuesta.baseline_makespan_h))
    assert k["decisiones"]["semaforo"] == "ambar" and k["decisiones"]["pendientes"] == 1
    pendiente = k["decisiones"]["por_decidir"][0]
    assert pendiente["propuesta_id"] == chat["propuesta_id"] and pendiente["resumen"] == chat["resumen"]
    assert pendiente["impacto_dias"] == impacto and k["desvio"]["pendiente_dias"] == impacto
    assert k["desvio"]["dias"] == 0  # todavía no se aprueba nada
    ho_p2 = k["lotes"]["lotes"][0]
    assert ho_p2["lote"] == "HO-P2" and ho_p2["en_riesgo"] and k["lotes"]["en_riesgo"] >= 1
    if ho_p2["impacto_dias"]:
        assert ho_p2["semaforo"] == "rojo" and k["lotes"]["semaforo"] == "rojo"
        assert f"Mueve el término {dias(ho_p2['impacto_dias'] * 24)} días" in ho_p2["texto"]

    opcion = chat["alternativas"][0]
    a = cliente.post("/terreno/aprobar", json=dict(propuesta_id=chat["propuesta_id"],
                                                   alternativa_id=opcion["alternativa_id"], remitente="jefe_obra"))
    assert a.status_code == 200
    r = resumen(cliente)
    k = r["indicadores"]
    assert r["version"] == 2
    assert k["decisiones"]["aprobadas"] == 1 and k["decisiones"]["pendientes"] == 0
    assert k["decisiones"]["semaforo"] == "verde"
    ultima = k["decisiones"]["ultimas_aprobadas"][0]
    assert (ultima["alternativa"], ultima["responsable"], ultima["version"]) == (
        opcion["nombre"], "Jefe de obra (demo)", 2)

    # Desvío contra el plan base (versión 1): el programa que reemplazó la aprobación.
    base, vigente = propuesta.original_schedule, sesion.motor.ws.approved
    desvio = dias(vigente.makespan_h - base.makespan_h)
    assert k["desvio"]["dias"] == desvio and k["desvio"]["pendiente_dias"] is None
    assert k["desvio"]["semaforo"] == ("verde" if desvio <= 0 else "rojo" if desvio > 7 else "ambar")

    # Sin costo diario de la obra no se valoriza el atraso, y se dice.
    primas = next(x.cost_clp for x in propuesta.alternatives if x.id == opcion["alternativa_id"])
    if desvio > 0:
        assert k["costo"]["semaforo"] == "gris" and k["costo"]["clp"] == (primas or None)
        assert "Falta el costo diario" in k["costo"]["detalle"]
        con_costo = resumen(_cliente(sesion, costo_diario_clp=1_000_000))["indicadores"]["costo"]
        assert con_costo["clp"] == round(desvio * 1_000_000) + primas
        assert con_costo["costo_diario_clp"] == 1_000_000

    # Antes y después: el plan anterior es el de la versión 1; se marcan los pisos que cambiaron.
    g = r["gantt"]
    antes, ahora = pisos(sesion.motor.ws.project, base), pisos(sesion.motor.ws.project, vigente)
    assert g["anterior"] is not None and len(g["anterior"]) == len(g["vigente"]) == len(ahora)
    assert g["pisos_cambiados"] == sorted(p for p in ahora if ahora[p] != antes[p])
    assert g["alternativa"] == opcion["nombre"] and g["aprobado_por"] == "Jefe de obra (demo)"


def test_textos_y_semaforos_de_un_lote():
    fila = dict(id="HO-P3", material="hormigon", en_riesgo=False, fecha_necesaria=date(2027, 5, 10),
                fecha_disponible_estimada=date(2027, 5, 10))
    curva = dict(holgura_dias=3, fecha_limite_sin_impacto=date(2027, 5, 13), impacto_actual_h=0)
    l = _lote(fila, curva)
    assert l.semaforo == "verde" and l.texto == "Puede atrasarse hasta 3 días (llegar el 13-05) sin mover el término"
    assert _lote(fila, curva | dict(holgura_dias=1)).texto.startswith("Puede atrasarse hasta 1 día ")
    assert _lote(fila, curva | dict(holgura_dias=0, fecha_limite_sin_impacto=date(2027, 5, 10))).texto == (
        "Sin margen: tiene que llegar a más tardar el 10-05")
    assert _lote(fila, curva | dict(holgura_dias=0, fecha_limite_sin_impacto=None)).texto.startswith("Sin holgura")
    riesgo = _lote(fila | dict(en_riesgo=True), curva | dict(impacto_actual_h=48))
    assert riesgo.semaforo == "rojo" and riesgo.texto == "Mueve el término 2 días con la llegada estimada"
    assert _lote(fila | dict(en_riesgo=True), curva).semaforo == "ambar"  # en riesgo, absorbido por la holgura
    assert _lote(fila | dict(en_riesgo=True), None).semaforo == "ambar"


def test_costo_diario_desde_entorno(monkeypatch):
    monkeypatch.delenv("CONSTRUCTIQ_COSTO_DIARIO_CLP", raising=False)
    assert costo_diario_desde_entorno() is None
    monkeypatch.setenv("CONSTRUCTIQ_COSTO_DIARIO_CLP", "2.500.000")
    assert costo_diario_desde_entorno() == 2_500_000
    for malo in ("mucho", "0", "-5"):
        monkeypatch.setenv("CONSTRUCTIQ_COSTO_DIARIO_CLP", malo)
        with pytest.raises(ValueError, match="CONSTRUCTIQ_COSTO_DIARIO_CLP"):
            costo_diario_desde_entorno()


def test_la_app_de_demo_expone_la_gerencia():
    demo = TestClient(crear_app_demo(**RAPIDO))
    assert demo.get("/terreno/gerencia").status_code == 200
    r = demo.get("/terreno/gerencia/resumen")
    assert r.status_code == 200 and r.json()["version"] == 1
