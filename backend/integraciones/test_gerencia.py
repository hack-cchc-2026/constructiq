"""Vista de gerencia: cada bloque sale de la sesión (motor) y de abastecimiento, y cambia al aprobar.

Usa el caso base con 2 pisos, como test_api.py. Las fechas y términos se leen del motor (la línea
base de CP-SAT cambia según la máquina) y las propuestas usan un atraso de 20 días, que siempre
tiene impacto.
"""
import json
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest

pytest.importorskip("constructiq.adapters.caso_base_adapter")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.abastecimiento.logistica import informe
from backend.abastecimiento.presupuesto import presupuesto

from .api import crear_app_demo, crear_router, nueva_sesion
from .nombres import nombre
from .test_api import opcion_a_aprobar


def sin_codigo(texto):
    """El panel muestra «Nombre (HO-P2)»; el chat, solo el nombre."""
    return re.sub(r" \((?:HO|HL|AC)-P\d+\)", "", texto)
from .gerencia import (CALIBRACION, CASO_BASE, MAX_RIESGOS, _riesgo, costo_diario_desde_entorno,
                       crear_router_gerencia, fecha_larga, valor_uf_desde_entorno)

RAPIDO = dict(pisos=2, motor_cfg=dict(cp_time_s=2, hypothesis_cp_time_s=1, max_hypotheses=1),
              baseline_s=2, time_budget_s=10)
FRASE_PROPUESTA = "El hormigón del piso 2 viene atrasado 20 días"
BLOQUES = ("Estado del programa", "Visor de la obra", "Principales riesgos de desviación",
           "Principales desviaciones", "Propuestas de acción de mejora", "Presupuesto", "Caso real")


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
    """Piso -> (inicio_h, fin_h), calculado aparte de gerencia.py."""
    tramos, salida = programa.by_id(), {}
    for a in proyecto.activities:
        if a.floor is not None:
            s = tramos[a.id]
            a0, b0 = salida.get(a.floor, (s.start_h, s.end_h))
            salida[a.floor] = (min(a0, s.start_h), max(b0, s.end_h))
    return salida


def en_fecha(proyecto, horas):
    return proyecto.start + timedelta(hours=horas)


def avance_programado(proyecto, programa, hoy):
    """Avance ponderado por duración a las 00:00 de ``hoy``: total y por piso."""
    ahora = max(0, (datetime.combine(hoy, time.min, tzinfo=proyecto.start.tzinfo) - proyecto.start)
                .total_seconds() / 3600)
    tramos, hecho, peso = programa.by_id(), {}, {}
    for a in proyecto.activities:
        if a.floor is None:
            continue
        s = tramos[a.id]
        largo = max(1, s.end_h - s.start_h)
        hecho[a.floor] = hecho.get(a.floor, 0) + min(max(ahora - s.start_h, 0), largo)
        peso[a.floor] = peso.get(a.floor, 0) + largo
    total = round(100 * sum(hecho.values()) / sum(peso.values()), 1)
    return total, {p: round(100 * hecho[p] / peso[p], 1) for p in peso}


def enviar(cliente, texto=FRASE_PROPUESTA, mensaje_id="WA-1"):
    chat = cliente.post("/terreno/mensaje", json=dict(mensaje_id=mensaje_id, remitente="jefe_obra",
                                                      texto=texto)).json()
    assert chat["estado"] == "propuesta", chat
    return chat


def aprobar(cliente, chat, opcion):
    a = cliente.post("/terreno/aprobar", json=dict(propuesta_id=chat["propuesta_id"],
                                                   alternativa_id=opcion["alternativa_id"], remitente="jefe_obra"))
    assert a.status_code == 200, a.text


# ---------------------------------------------------------------------- panel
def test_panel_tiene_los_bloques_en_orden(cliente):
    r = cliente.get("/terreno/gerencia")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    posiciones = [r.text.index(f'aria-label="{b}') for b in BLOQUES]
    assert posiciones == sorted(posiciones), "los bloques deben ir en el orden pedido, con el caso real al final"
    for esperado in ("/terreno/gerencia/resumen", "INTERVALO_MS = 4000", "Avance programado a la fecha",
                     "Pendiente de decisión", "Sin dato", "Piso afectado", "<svg", "#FF6B1A", "Mona Sans"):
        assert esperado in r.text


# ---------------------------------------------------------------------- 1 y 2 con el plan base
def test_estado_y_visor_con_el_plan_base(sesion, cliente):
    r = resumen(cliente)
    proyecto, programa = sesion.motor.ws.project, sesion.motor.ws.approved
    assert r["version"] == 1 and r["hoy"] == str(sesion.svc.hoy)

    termino = str(en_fecha(proyecto, programa.makespan_h).date())
    assert r["estado"] == dict(semaforo="verde", titular="Al día", dias=0, termino_vigente=termino,
                               termino_base=termino, pendiente_dias=None)

    v = r["visor"]
    esperado = pisos(proyecto, programa)
    total, por_piso = avance_programado(proyecto, programa, sesion.svc.hoy)
    assert v["total_pisos"] == len(esperado) == 2 and [p["piso"] for p in v["pisos"]] == sorted(esperado)
    assert v["tipo_avance"] == "programado" and v["avance_pct"] == total
    assert v["rotulo"].startswith(f"Avance programado al {fecha_larga(sesion.svc.hoy)}")
    for p in v["pisos"]:
        a, b = esperado[p["piso"]]
        assert p["inicio"][:16] == en_fecha(proyecto, a).isoformat()[:16]
        assert p["fin"][:16] == p["fin_base"][:16] == en_fecha(proyecto, b).isoformat()[:16]
        assert p["avance_pct"] == por_piso[p["piso"]] and p["atraso_dias"] == 0
        assert p["estado"] == ("terminado" if p["avance_pct"] >= 100 else
                               "en_curso" if p["avance_pct"] > 0 else "pendiente")
        assert not p["afectado"] and not p["imprevisto_abierto"]
    assert r["desviaciones"] == []
    assert all(a["tipo"] == "abastecimiento" and a["estado"] == "sugerida" for a in r["acciones"])


def test_avance_programado_avanza_con_el_reloj_de_la_sesion():
    base = nueva_sesion(**RAPIDO)
    proyecto, programa = base.motor.ws.project, base.motor.ws.approved
    inicio_p1 = en_fecha(proyecto, pisos(proyecto, programa)[1][0]).date()
    sesion = nueva_sesion(fecha=inicio_p1 + timedelta(days=5), **RAPIDO)
    v = resumen(_cliente(sesion))["visor"]
    proyecto, programa = sesion.motor.ws.project, sesion.motor.ws.approved
    total, por_piso = avance_programado(proyecto, programa, sesion.svc.hoy)
    assert 0 < v["avance_pct"] == total < 100
    piso1 = v["pisos"][0]
    assert piso1["avance_pct"] == por_piso[1] > 0 and piso1["estado"] == "en_curso"
    assert v["pisos_terminados"] == sum(x >= 100 for x in por_piso.values())


def _partida_esperada(proyecto, programa, piso, hoy):
    """Partida en curso a las 00:00 de ``hoy`` (la que empezó primero) o la próxima, calculada aparte."""
    ahora = max(0, (datetime.combine(hoy, time.min, tzinfo=proyecto.start.tzinfo) - proyecto.start)
                .total_seconds() / 3600)
    tramos = programa.by_id()
    del_piso = [(tramos[a.id].start_h, tramos[a.id].end_h, a.id) for a in proyecto.activities if a.floor == piso]
    en_curso = [(s, i) for s, e, i in del_piso if s <= ahora < e]
    return min(en_curso or [(s, i) for s, e, i in del_piso if s >= ahora], default=(None, None))[1]


@pytest.mark.parametrize("dias_desde_inicio", [None, 5])
def test_visor_trae_fechas_planificadas_y_la_partida_con_nombre(dias_desde_inicio):
    """Lo que muestra la ficha del visor 3D al pasar el mouse por un piso."""
    base = nueva_sesion(**RAPIDO)
    if dias_desde_inicio is None:
        sesion = base
    else:
        proyecto, programa = base.motor.ws.project, base.motor.ws.approved
        inicio_p1 = en_fecha(proyecto, pisos(proyecto, programa)[1][0]).date()
        sesion = nueva_sesion(fecha=inicio_p1 + timedelta(days=dias_desde_inicio), **RAPIDO)
    v = resumen(_cliente(sesion))["visor"]
    proyecto, programa = sesion.motor.ws.project, sesion.motor.ws.approved
    esperado = pisos(proyecto, programa)
    for p in v["pisos"]:
        inicio, _ = esperado[p["piso"]]
        # Sin aprobaciones, el plan base es el programa vigente.
        assert p["inicio_base"][:16] == p["inicio"][:16] == en_fecha(proyecto, inicio).isoformat()[:16]
        if p["estado"] == "terminado":
            assert p["actividad"] is None
            continue
        codigo = _partida_esperada(proyecto, programa, p["piso"], sesion.svc.hoy)
        # Nombre amigable con el código al lado (nombres.presentar), como el resto del panel.
        m = re.fullmatch(r"(.+), piso (\d+), sector (\d+) \((P\d{2}-(?:MUR|LOS)\d+-[a-z_]+)\)", p["actividad"])
        assert m and m.group(4) == codigo and int(m.group(2)) == p["piso"], p["actividad"]
    if dias_desde_inicio is not None:
        assert v["pisos"][0]["estado"] == "en_curso" and v["pisos"][0]["actividad"]


def test_el_visor_3d_se_sirve_sin_internet(cliente):
    """visor3d.js y three.js vendorizado, servidos como módulos JS; nada desde un CDN."""
    panel = cliente.get("/terreno/gerencia").text
    assert '<script type="module" src="/terreno/gerencia/static/visor3d.js">' in panel
    assert not re.search(r"<script[^>]+src=\"https?://", panel), "ningún script desde internet"
    modulos = {"visor3d.js": 'from "./vendor/three/three.module.min.js"',
               "vendor/three/three.module.min.js": 'from"./three.core.min.js"',
               "vendor/three/three.core.min.js": 'const t="180"'}
    for ruta, contiene in modulos.items():
        r = cliente.get(f"/terreno/gerencia/static/{ruta}")
        assert r.status_code == 200, ruta
        assert r.headers["content-type"].startswith("text/javascript"), r.headers["content-type"]
        assert contiene in r.text and "cdn" not in r.text[:2000].lower()
    for fuera in ("vendor/three/LICENSE", "../gerencia.py", "..%2Fgerencia.py", "otro.js"):
        assert cliente.get(f"/terreno/gerencia/static/{fuera}").status_code == 404, fuera


# ---------------------------------------------------------------------- 3. riesgos
def test_riesgos_leen_la_holgura_de_abastecimiento(sesion, cliente):
    riesgos = resumen(cliente)["riesgos"]
    assert 3 <= len(riesgos) <= MAX_RIESGOS
    lotes = {f["id"]: f for f in sesion.svc.resumen_lotes()}
    for r in riesgos:
        curva = sesion.integracion.sensibilidad.lote(r["lote"])
        fila = lotes[r["lote"]]
        assert r["holgura_dias"] == curva["holgura_dias"]
        assert r["fecha_limite"] == (str(curva["fecha_limite_sin_impacto"])
                                     if curva["fecha_limite_sin_impacto"] else None)
        assert r["fecha_necesaria"] == str(fila["fecha_necesaria"]) and r["material"] == fila["material"]
        assert not r["en_riesgo"] and not r["impacto_dias"]
        if r["holgura_dias"]:
            # El panel muestra el nombre amigable con el código al lado (nombres.presentar).
            assert r["lote_nombre"] == nombre(r["lote"])
            assert r["texto"] == (f"{nombre(r['lote'])} ({r['lote']}) puede atrasarse hasta el "
                                  f"{fecha_larga(curva['fecha_limite_sin_impacto'])} sin mover el término")
    # Sin impactos, primero los de menos holgura.
    holguras = [r["holgura_dias"] for r in riesgos]
    assert holguras == sorted(holguras)


def test_textos_y_semaforos_de_un_riesgo():
    fila = dict(id="HO-P7", material="hormigon", en_riesgo=False, fecha_necesaria=date(2027, 8, 5),
                fecha_disponible_estimada=date(2027, 8, 5))
    curva = dict(holgura_dias=7, fecha_limite_sin_impacto=date(2027, 8, 12), impacto_actual_h=0)
    r = _riesgo(fila, curva)
    assert r.piso == 7 and r.semaforo == "verde"
    assert r.texto == "HO-P7 puede atrasarse hasta el 12 de agosto sin mover el término"
    assert _riesgo(fila, curva | dict(holgura_dias=2)).semaforo == "ambar"  # poca holgura
    assert _riesgo(fila, curva | dict(holgura_dias=0, fecha_limite_sin_impacto=date(2027, 8, 5))).texto == (
        "HO-P7 no tiene margen: tiene que llegar a más tardar el 5 de agosto")
    assert "no tiene holgura" in _riesgo(fila, curva | dict(holgura_dias=0, fecha_limite_sin_impacto=None)).texto
    mueve = _riesgo(fila | dict(en_riesgo=True), curva | dict(impacto_actual_h=168))
    assert mueve.semaforo == "rojo" and mueve.impacto_dias == 7
    assert mueve.texto == "HO-P7 ya mueve el término 7 días: tenía que llegar a más tardar el 12 de agosto"
    assert _riesgo(fila | dict(en_riesgo=True), curva).semaforo == "ambar"  # en riesgo, absorbido
    assert _riesgo(fila | dict(en_riesgo=True), None).semaforo == "ambar"


# ---------------------------------------------------------------------- 1 a 6 con una propuesta
def test_propuesta_pendiente_y_luego_aprobada(sesion, cliente):
    chat = enviar(cliente)
    propuesta = sesion.motor.proposals[chat["propuesta_id"]]
    sin_decidir = dias(max(0, propuesta.passive_makespan_h - propuesta.baseline_makespan_h))
    r = resumen(cliente)

    # 1. Estado: todavía al día, con lo que cuesta no decidir.
    assert r["estado"]["titular"] == "Al día" and r["estado"]["pendiente_dias"] == sin_decidir

    # 3. Riesgos: HO-P2 primero, con el impacto que calcula abastecimiento.
    ho_p2 = r["riesgos"][0]
    curva = sesion.integracion.sensibilidad.lote("HO-P2")
    assert ho_p2["lote"] == "HO-P2" and ho_p2["en_riesgo"]
    assert ho_p2["impacto_dias"] == (dias(curva["impacto_actual_h"]) if curva["impacto_actual_h"] else None)
    if ho_p2["impacto_dias"]:
        assert ho_p2["semaforo"] == "rojo" and ho_p2["texto"].startswith("Hormigón de muros, piso 2 (HO-P2) ya mueve el término")

    # 2. Visor: el piso 2 queda resaltado (lote en riesgo y motivo de la propuesta).
    piso2 = r["visor"]["pisos"][1]
    assert piso2["piso"] == 2 and piso2["afectado"] and piso2["en_riesgo"]
    # El visor 3D lo pinta naranjo con pulso: imprevisto sin resolver, solo en ese piso.
    assert [p["piso"] for p in r["visor"]["pisos"] if p["imprevisto_abierto"]] == [2]

    # 5. Acciones: la propuesta pendiente de decisión con las mismas opciones que el chat.
    pendiente = r["acciones"][0]
    assert (pendiente["tipo"], pendiente["estado"], pendiente["referencia"]) == (
        "replanificacion", "pendiente_de_decision", chat["propuesta_id"])
    assert [(o["nombre"], o["dias"], o["costo_clp"], o["recomendada"]) for o in pendiente["opciones"]] == [
        (o["nombre"], o["dias_atraso"], o["costo_clp"], o["recomendada"]) for o in chat["alternativas"]]
    assert "Jefe de obra (demo)" in pendiente["aprueba"] and sin_codigo(pendiente["detalle"]) == chat["resumen"]
    # Y la gestión de abastecimiento del lote, con su responsable (logistica.informe).
    tarea = next(t for t in informe(sesion.svc)["tareas"] if t["lote"] == "HO-P2")
    gestion = next(a for a in r["acciones"] if a["tipo"] == "abastecimiento" and a["referencia"] == "HO-P2")
    assert gestion["estado"] == "sugerida" and gestion["responsable"] == tarea["responsable"]
    assert gestion["titulo"] == f"{tarea['accion']}: Hormigón de muros, piso 2 (HO-P2)" and gestion["costo_texto"] == "Sin dato"

    # 6. Presupuesto: materiales en riesgo según abastecimiento; sin presupuesto base, "Sin dato".
    p = r["presupuesto"]
    materiales = presupuesto(sesion.svc, {})
    assert p["materiales_base_uf"] == materiales["base_uf"] and p["materiales_en_riesgo_uf"] == materiales["en_riesgo_uf"]
    assert Decimal(p["materiales_en_riesgo_uf"]) > 0
    assert p["base_clp"] is None and p["base_fuente"].startswith("Sin dato") and p["vigente_clp"] is None

    # El jefe aprueba desde el chat: el panel cambia en la siguiente lectura.
    opcion = opcion_a_aprobar(chat)
    aprobar(cliente, chat, opcion)
    r = resumen(cliente)
    proyecto, base, vigente = sesion.motor.ws.project, propuesta.original_schedule, sesion.motor.ws.approved
    assert r["version"] == 2

    # 1. Estado contra el plan base (versión 1).
    desvio = dias(vigente.makespan_h - base.makespan_h)
    e = r["estado"]
    assert e["dias"] == desvio and e["pendiente_dias"] is None
    assert e["termino_base"] == str(en_fecha(proyecto, base.makespan_h).date())
    assert e["termino_vigente"] == str(en_fecha(proyecto, vigente.makespan_h).date())
    assert e["titular"] == (f"Atrasado {desvio:g} {'día' if desvio == 1 else 'días'}".replace(".", ",")
                            if desvio > 0 else "Al día" if desvio == 0 else e["titular"])
    assert e["semaforo"] == ("verde" if desvio <= 0 else "rojo" if desvio > 7 else "ambar")

    # 4. Desviaciones: los pisos que terminan después que en el plan base, con días y causa.
    antes, ahora = pisos(proyecto, base), pisos(proyecto, vigente)
    # Mismo criterio que gerencia: atraso redondeado a días > 0. Un piso que CP-SAT deja unas horas
    # tarde redondea a 0 y no es una desviación (antes la prueba lo esperaba y fallaba a veces).
    atrasados = {n: d for n in ahora if (d := dias(ahora[n][1] - antes[n][1])) > 0}
    assert {d["piso"]: d["dias"] for d in r["desviaciones"]} == atrasados
    for d in r["desviaciones"]:
        esperada = chat["resumen"] if d["piso"] == 2 else "Reprogramación por Hormigón de muros, piso 2 (HO-P2)."
        assert any(esperada in (sin_codigo(c) if d["piso"] == 2 else c) and "versión 2" in c for c in d["causas"]), d
    # 2. Visor: los mismos pisos, atrasados; el piso 2 sigue resaltado como el afectado. El atraso del
    # visor lleva signo: un piso que la reprogramación adelanta queda negativo (no es una desviación).
    for p in r["visor"]["pisos"]:
        assert p["atraso_dias"] == dias(ahora[p["piso"]][1] - antes[p["piso"]][1])
        if p["piso"] in atrasados:
            assert p["estado"] == "atrasado"
        # La ficha del visor 3D: fechas planificadas del plan base y vigentes del programa aprobado.
        assert p["inicio_base"][:16] == en_fecha(proyecto, antes[p["piso"]][0]).isoformat()[:16]
        assert p["fin_base"][:16] == en_fecha(proyecto, antes[p["piso"]][1]).isoformat()[:16]
        assert p["inicio"][:16] == en_fecha(proyecto, ahora[p["piso"]][0]).isoformat()[:16]
    assert r["visor"]["pisos"][1]["afectado"]
    # Sin propuestas abiertas, el imprevisto queda resuelto salvo que el lote siga en riesgo.
    assert all(p["imprevisto_abierto"] == p["en_riesgo"] for p in r["visor"]["pisos"])

    # 5. Acciones: ya no hay nada pendiente de decisión; la decisión aprobada con su costo.
    assert not any(a["estado"] == "pendiente_de_decision" for a in r["acciones"])
    aprobada = next(a for a in r["acciones"] if a["estado"] == "aprobada")
    primas = next(x.cost_clp for x in propuesta.alternatives if x.id == opcion["alternativa_id"])
    assert aprobada["titulo"] == f"{opcion['nombre']} (versión 2)" and aprobada["costo_clp"] == primas
    assert aprobada["aprueba"] == "Aprobada por Jefe de obra (demo)"

    # 6. Presupuesto: cambios aprobados; el atraso sin costo diario queda "Sin dato".
    p = r["presupuesto"]
    assert p["cambios_aprobados_clp"] == primas
    if desvio > 0:
        assert p["desviacion_clp"] is None and p["semaforo"] == "gris"
        assert any("Falta el costo diario" in n for n in p["notas"])
    # Con los supuestos del equipo (costo diario y valor UF) se valoriza todo.
    p = resumen(_cliente(sesion, costo_diario_clp=1_000_000, valor_uf_clp=38_000))["presupuesto"]
    base_clp = round(Decimal(materiales["base_uf"]) * 38_000)
    desviacion = primas + round(max(desvio, 0) * 1_000_000)
    assert p["base_clp"] == base_clp and p["desviacion_clp"] == desviacion
    assert p["vigente_clp"] == base_clp + desviacion
    assert p["desviacion_pct"] == round(100 * desviacion / base_clp, 1)


def test_las_desviaciones_distinguen_el_piso_afectado_del_arrastre(sesion, cliente):
    chat = enviar(cliente, "El hormigón del piso 1 viene atrasado 20 días")
    aprobar(cliente, chat, opcion_a_aprobar(chat))
    r = resumen(cliente)
    afectados = [p["piso"] for p in r["visor"]["pisos"] if p["afectado"]]
    assert 1 in afectados
    if any(d["piso"] == 1 for d in r["desviaciones"]):
        assert r["desviaciones"][0]["piso"] == 1  # primero el piso que originó el atraso
    for d in r["desviaciones"]:
        if d["piso"] == 1:
            assert sin_codigo(d["causas"][0]).startswith(chat["resumen"])
        else:
            assert d["causas"][0].startswith("Arrastre de Hormigón de muros, piso 1 (HO-P1).")


# ---------------------------------------------------------------------- caso real y configuración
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


@pytest.mark.parametrize("nombre, leer", [("CONSTRUCTIQ_COSTO_DIARIO_CLP", costo_diario_desde_entorno),
                                          ("CONSTRUCTIQ_VALOR_UF_CLP", valor_uf_desde_entorno)])
def test_supuestos_desde_el_entorno(monkeypatch, nombre, leer):
    monkeypatch.delenv(nombre, raising=False)
    assert leer() is None
    monkeypatch.setenv(nombre, "2.500.000")
    assert leer() == 2_500_000
    for malo in ("mucho", "0", "-5"):
        monkeypatch.setenv(nombre, malo)
        with pytest.raises(ValueError, match=nombre):
            leer()


def test_la_app_de_demo_expone_la_gerencia(monkeypatch):
    monkeypatch.delenv("CONSTRUCTIQ_VALOR_UF_CLP", raising=False)
    monkeypatch.setenv("CONSTRUCTIQ_GG_UF_BASE_CLP", "22313.43")
    demo = TestClient(crear_app_demo(**RAPIDO))
    assert demo.get("/terreno/gerencia").status_code == 200
    r = demo.get("/terreno/gerencia/resumen")
    assert r.status_code == 200 and r.json()["version"] == 1
    p = r.json()["presupuesto"]
    ref = p["referencia"]
    assert ref["pisos"] == 2 and len(ref["partidas"]) == 6
    total = sum(Decimal(x["cantidad"]) * Decimal(x["precio_uf"]) for x in ref["partidas"])
    assert Decimal(ref["total_uf"]) == total
    assert p["base_clp"] == p["vigente_clp"] == round(total * Decimal("22313.43"))
    assert Decimal(p["materiales_base_uf"]) + 2 * (1042 * Decimal(".42") + 570 * Decimal(".40")) == total


def test_presupuesto_parcial_respeta_datos_explicitos_y_faltantes(sesion):
    from .gerencia import _presupuesto
    proyecto = sesion.motor.ws.project.model_copy(deep=True)
    svc = sesion.svc
    p = _presupuesto(proyecto, svc, 150, 7, None, None, 2)
    assert p.atraso_clp == svc.escenario_ahorro.estimar(0, 168, 0)["ahorro_bruto_clp_historico"]
    assert p.vigente_clp == p.base_clp + 150 + p.atraso_clp
    p = _presupuesto(proyecto, svc, 0, 2, 100, 35000, 2)
    assert p.atraso_clp == 200 and p.base_clp == round(Decimal(p.referencia["total_uf"]) * 35000)
    svc.precios_unitarios_uf.pop("moldaje_muros_m2")
    assert _presupuesto(proyecto, svc, 0, 0, None, None, 2).base_clp is None
    proyecto.budget.limit_clp = 900000000
    assert _presupuesto(proyecto, svc, 0, 0, None, None, 2).base_clp == 900000000


def test_alcance_excluye_pisos_ajenos_y_detecta_lote_faltante(sesion):
    from backend.abastecimiento.presupuesto import presupuesto_parcial
    from .gerencia import _presupuesto
    svc = sesion.svc

    def panel():
        return _presupuesto(sesion.motor.ws.project, svc, 0, 0, None, None, 2)

    base = panel()
    svc.lotes["HL-P3"] = svc.lotes["HL-P2"].model_copy(update={"id": "HL-P3"})
    assert panel() == base
    assert presupuesto_parcial(svc, presupuesto(svc, {}), 2, Decimal("22313.43")) == base.referencia
    del svc.lotes["HL-P2"]
    assert panel().referencia is None
    assert _presupuesto(sesion.motor.ws.project, svc, 0, 0, None, 35000, 2).base_clp is None


@pytest.mark.parametrize("valor", [None, "NaN", -1, 0, "erróneo"])
def test_vigas_invalidas_no_publican_seis_partidas(sesion, valor):
    from .gerencia import _presupuesto
    svc = sesion.svc
    svc.cantidades_por_piso_tipo["hormigon_vigas_m3"]["valor"] = valor
    assert "HL-P1" in presupuesto(svc, {})["excluidos"]
    assert _presupuesto(sesion.motor.ws.project, svc, 0, 0, None, None, 2).referencia is None


@pytest.mark.parametrize("diario", [None, 1000001])
def test_gerencia_y_chat_comparten_uf_y_costo_diario(monkeypatch, diario):
    from .gerencia import _presupuesto
    from backend.abastecimiento.ahorro import resumen_ahorro
    monkeypatch.setenv("CONSTRUCTIQ_VALOR_UF_CLP", "35.000")
    monkeypatch.setenv("CONSTRUCTIQ_GG_UF_BASE_CLP", "22313.43")
    monkeypatch.delenv("CONSTRUCTIQ_COSTO_DIARIO_CLP", raising=False)
    if diario:
        monkeypatch.setenv("CONSTRUCTIQ_COSTO_DIARIO_CLP", str(diario))
    s = nueva_sesion(**RAPIDO)
    p = _presupuesto(s.motor.ws.project, s.svc, 0, 0.5, diario, 35000, 2)
    gg = s.svc.escenario_ahorro.estimar(0, 12, 0)
    assert Decimal(p.referencia["uf_clp"]) == Decimal(gg["parametros"]["uf_base_clp"]) == 35000
    assert p.atraso_clp == gg["ahorro_bruto_clp_historico"]
    assert "CLP de referencia" in resumen_ahorro(gg)
    if diario:
        assert p.atraso_clp == 500001
        assert "1000001 CLP" in resumen_ahorro(gg)
