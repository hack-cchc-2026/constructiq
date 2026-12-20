"""Canal de terreno de punta a punta: mensaje -> abastecimiento -> motor -> aprobación.

Usa el caso base con 2 pisos (HO-P2) para que corra rápido; la demo con 12 pisos y HO-P6 está
en la prueba marcada como slow.

Las fechas de los lotes salen de la línea base de CP-SAT, que no es determinista con límite de
tiempo (con el CPU cargado cambia el programa). Por eso las pruebas leen las fechas de la sesión
en vez de suponerlas.
"""
import json
import re
from datetime import date, datetime, timedelta

import pytest

pytest.importorskip("constructiq.adapters.caso_base_adapter")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from constructiq.domain.models import DisruptionEvent, EventType
from .api import crear_app_demo, crear_router, nueva_sesion
from .canal import NOMBRE_MANTENER, SesionTerreno, SolicitudAprobacion
from .config import ConfigCalculo, ConfigTerreno
from .nombres import nombre
from .normalizador import fecha_corta
from .reporte import MensajeTerreno

MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
         "octubre", "noviembre", "diciembre")

# Programa base reproducible: CP-SAT con limite en tiempo determinista (el de reloj, holgado, no corta
# antes). Con limite por reloj la base variaba segun la maquina y cambiaba la holgura de los lotes.
RAPIDO = dict(pisos=2, motor_cfg=dict(cp_time_s=30, hypothesis_cp_time_s=1, max_hypotheses=1,
                                      cp_deterministic_time=1.0),
              baseline_s=30, time_budget_s=10)
FRASE_DEMO = "El hormigón del piso 2 viene atrasado 2 días"
# Las pruebas que exigen una propuesta usan un atraso grande. Con 2 días, según la línea base
# (CP-SAT con límite de tiempo, el CPU cargado) puede haber holgura y la respuesta es "sin_cambios".
ATRASO_CON_IMPACTO = 20
FRASE_PROPUESTA = f"El hormigón del piso 2 viene atrasado {ATRASO_CON_IMPACTO} días"


@pytest.fixture
def app():
    return crear_app_demo(**RAPIDO)


@pytest.fixture
def cliente(app):
    return TestClient(app)


def enviar(cliente, texto, mid="WA-0001", remitente="jefe_obra"):
    return cliente.post("/terreno/mensaje", json=dict(mensaje_id=mid, remitente=remitente, texto=texto))


def entrega(cliente, lote_id) -> date:
    """Fecha comprometida del lote en la sesión vigente."""
    lotes = cliente.get("/terreno/demo/lotes").json()["lotes"]
    return date.fromisoformat(next(l for l in lotes if l["id"] == lote_id)["fecha_entrega"])


def opcion_a_aprobar(chat):
    """La recomendada o, si nada gana días al pasivo, la única opción: «Mantener el programa actual»."""
    recomendada = next((o for o in chat["alternativas"] if o["recomendada"]), None)
    if recomendada is not None:
        return recomendada
    assert [o["nombre"] for o in chat["alternativas"]] == [NOMBRE_MANTENER]
    return chat["alternativas"][0]


def test_demo_de_punta_a_punta(cliente):
    r = enviar(cliente, FRASE_PROPUESTA)
    assert r.status_code == 200
    chat = r.json()
    assert chat["estado"] == "propuesta" and chat["lote_id"] == "HO-P2" and chat["novedad_registrada"]
    assert f"{ATRASO_CON_IMPACTO} días de atraso" in chat["resumen"]
    assert 1 <= len(chat["alternativas"]) <= 3
    primera = chat["alternativas"][0]
    assert primera["opcion"] == 1 and primera is opcion_a_aprobar(chat)
    assert all({"dias_atraso", "costo_clp", "alternativa_id"} <= set(o) for o in chat["alternativas"])
    assert len(chat["texto"]) < 600 and "Toca una opción" in chat["texto"]
    # Costo total de cada opción (prima + atraso valorizado): con días de atraso, nunca solo «$0».
    for o in chat["alternativas"]:
        if o["dias_atraso"] > 0:
            assert "por atraso" in o["costo_texto"] and o["costo_atraso_clp"] > 0, o
        else:
            assert o["costo_texto"].endswith("extra"), o
        if o["alternativa_id"] == "A0":
            assert o["cambios_texto"].endswith(("partidas se atrasan", "partida se atrasa")), o
        assert f", {o['costo_texto']}" in chat["texto"]
    assert not any(re.search(r"días?( de atraso)?, \$0(,|$| \()", l) for l in chat["texto"].splitlines())
    if chat["estimacion_gg"]:
        assert chat["estimacion_gg"]["resumen_chat"].startswith("Recuperar ")
        assert "UF" not in chat["estimacion_gg"]["resumen_chat"]
    panel = cliente.get(f"/terreno/propuesta/{chat['propuesta_id']}/analisis",
                        params={"remitente": "jefe_obra"}).json()
    assert panel["costo_diario_clp"] and any(s.startswith("Costo de cada opción en el chat") for s in panel["supuestos"])
    assert all(c["costo_atraso_clp"] is not None for c in panel["costos"])

    # Reintento del mismo mensaje: misma respuesta, sin registrar otra novedad.
    otra = enviar(cliente, FRASE_PROPUESTA).json()
    assert otra["repetido"] and otra["propuesta_id"] == chat["propuesta_id"]
    lotes = cliente.get("/terreno/demo/lotes").json()["lotes"]
    assert [l for l in lotes if l["id"] == "HO-P2"][0]["en_riesgo"]

    toque = dict(propuesta_id=chat["propuesta_id"], alternativa_id=primera["alternativa_id"],
                 remitente="jefe_obra")
    a = cliente.post("/terreno/aprobar", json=toque)
    assert a.status_code == 200 and a.json()["version"] == 2
    assert "Aprobado por Jefe de obra (demo)" in a.json()["texto"]
    assert cliente.post("/terreno/aprobar", json=toque).json()["repetido"]
    # Abastecimiento restringe todas las partidas del lote a su llegada (7a2bc2e): tras aprobar y
    # conciliar, ninguna partida de HO-P2 queda antes del hormigón.
    lotes = cliente.get("/terreno/demo/lotes").json()["lotes"]
    assert not [l for l in lotes if l["id"] == "HO-P2"][0]["en_riesgo"]
    assert chat["descartadas"] == []


def test_reintento_no_duplica_la_novedad():
    sesion = nueva_sesion(**RAPIDO)
    app = FastAPI()
    app.include_router(crear_router(lambda: sesion))
    cliente = TestClient(app)
    enviar(cliente, FRASE_DEMO)
    assert enviar(cliente, FRASE_DEMO).json()["repetido"]
    assert len(sesion.svc.novedades) == 1


def aviso_de_planta(cliente, lote_id="HO-P2", dias=2) -> tuple[str, date, date]:
    """«La planta avisa que … llega el <entrega comprometida + dias>», con la fecha de la sesión."""
    comprometida = entrega(cliente, lote_id)
    nueva = comprometida + timedelta(days=dias)
    piso = int(lote_id.split("P")[-1])
    texto = f"La planta avisa que el hormigón del piso {piso} llega el {nueva.day} de {MESES[nueva.month - 1]}"
    return texto, comprometida, nueva


def test_planta_avisa_nueva_fecha(cliente):
    texto, comprometida, nueva = aviso_de_planta(cliente, dias=ATRASO_CON_IMPACTO)
    chat = enviar(cliente, texto).json()
    assert chat["estado"] == "propuesta" and chat["lote_id"] == "HO-P2"
    assert (f"{fecha_corta(comprometida)} pasa al {fecha_corta(nueva)} ({ATRASO_CON_IMPACTO} días de atraso)"
            in chat["resumen"])


def test_sin_piso_pregunta_en_vez_de_inventar(cliente):
    chat = enviar(cliente, "No llegó el hormigón").json()
    assert chat["estado"] == "falta_dato" and not chat["novedad_registrada"]
    assert "Hormigón de muros, piso 1" in chat["preguntas"][0] and "Hormigón de muros, piso 2" in chat["preguntas"][0]
    assert "HO-P1" not in chat["preguntas"][0]
    assert chat["propuesta_id"] is None and chat["alternativas"] == []


def test_sin_piso_usa_la_entrega_en_transito(cliente):
    # Dos días antes de la entrega de HO-P1, esa es la única entrega de hormigón en tránsito.
    comprometida = entrega(cliente, "HO-P1")
    inicio = date.fromisoformat(cliente.get("/terreno/demo/lotes").json()["hoy"])
    fecha = max(inicio, comprometida - timedelta(days=2))
    hoy = cliente.post("/terreno/demo/reiniciar", json={"fecha": fecha.isoformat()}).json()["hoy"]
    assert hoy == fecha.isoformat()
    chat = enviar(cliente, "No llegó el hormigón").json()
    assert chat["estado"] == "falta_dato" and chat["lote_id"] == "HO-P1"
    assert fecha_corta(comprometida) in chat["preguntas"][0]


def test_remitente_no_autorizado(cliente):
    r = enviar(cliente, FRASE_DEMO, remitente="+56900000000")
    assert r.status_code == 403
    assert not any(l["en_riesgo"] for l in cliente.get("/terreno/demo/lotes").json()["lotes"])
    r = cliente.post("/terreno/aprobar", json=dict(propuesta_id="x", alternativa_id="A1",
                                                   remitente="+56900000000"))
    assert r.status_code == 403


def test_mismo_id_con_otro_texto(cliente):
    enviar(cliente, "No llegó el hormigón")
    assert enviar(cliente, FRASE_DEMO).status_code == 409


def test_propuesta_reemplazada_no_se_aprueba(cliente):
    primera = enviar(cliente, FRASE_PROPUESTA, mid="WA-1").json()
    assert primera["estado"] == "propuesta"
    # Segundo imprevisto, de hormigón de otro piso (el acero exigirá un corte de bodega con el
    # PR #8 de abastecimiento): basta con que deje una propuesta nueva que reemplace la primera.
    texto, _, _ = aviso_de_planta(cliente, "HO-P1", dias=ATRASO_CON_IMPACTO)
    segunda = enviar(cliente, texto, mid="WA-2").json()
    assert segunda["estado"] == "propuesta" and segunda["lote_id"] == "HO-P1"
    assert segunda["propuesta_id"] != primera["propuesta_id"]
    toque = dict(propuesta_id=primera["propuesta_id"],
                 alternativa_id=primera["alternativas"][0]["alternativa_id"], remitente="jefe_obra")
    r = cliente.post("/terreno/aprobar", json=toque)
    assert r.status_code == 409 and "recalcular" in r.json()["detail"]


def test_reiniciar_deja_la_sesion_limpia(cliente):
    enviar(cliente, FRASE_DEMO)
    estado = cliente.post("/terreno/demo/reiniciar").json()
    assert estado["hoy"] == "2027-03-01" and not any(l["en_riesgo"] for l in estado["lotes"])
    assert not enviar(cliente, FRASE_DEMO).json()["repetido"]
    assert cliente.post("/terreno/demo/reiniciar", json={"fecha": "2027-01-01"}).status_code == 400


def test_config_desde_entorno(monkeypatch):
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_REMITENTES", "+56911111111=Ana Pérez; jefe_obra")
    config = ConfigTerreno.desde_entorno()
    assert config.remitentes == {"+56911111111": "Ana Pérez", "jefe_obra": "jefe_obra"}
    assert not config.autorizado("otro")


def test_aprobar_evento_directo_al_motor_y_conciliar():
    """Camino de grúa o clima: la propuesta no sale de Integracion.proponer."""
    sesion: SesionTerreno = nueva_sesion(**RAPIDO)
    motor = sesion.motor
    evento = DisruptionEvent(id="EV-GRUA", type=EventType.RESOURCE_UNAVAILABLE, effective_h=0,
                             magnitude={"resource_id": "grua", "start_h": 24, "end_h": 120},
                             evidence=["prueba"], confidence=0.9, base_version=1)
    propuesta = motor.submit_events([evento], cut_h=0, time_budget_s=10)
    alternativa = next(a for a in propuesta.alternatives if a.approvable)
    r = sesion.aprobar(SolicitudAprobacion(propuesta_id=propuesta.id, alternativa_id=alternativa.id,
                                           remitente="jefe_obra"))
    assert r.version == motor.ws.project.version == 2
    assert sesion.integracion.version == 2  # abastecimiento conciliado con el programa nuevo


def test_flujo_completo_de_un_evento_de_grua():
    """Aviso de grúa por el chat: pregunta lo que falta, el motor propone y la aprobación concilia."""
    sesion: SesionTerreno = nueva_sesion(**RAPIDO)
    app = FastAPI()
    app.include_router(crear_router(lambda: sesion))
    cliente = TestClient(app)
    novedades = len(sesion.svc.novedades)

    pregunta = enviar(cliente, "Se cayó la grúa", mid="WA-1").json()
    assert pregunta["estado"] == "falta_dato" and not pregunta["novedad_registrada"]
    assert pregunta["preguntas"] == ["¿Hasta cuándo estará detenida la grúa? Por ejemplo: «hasta mañana» "
                                     "o «por 2 días»."]

    # 10 días de grúa detenida al partir la obra siempre mueven el programa.
    chat = enviar(cliente, "por 10 días", mid="WA-2").json()
    assert chat["interpretado"] == "Se cayó la grúa. por 10 días"
    assert chat["estado"] == "propuesta", chat
    assert chat["resumen"].startswith("Grúa detenida desde hoy; vuelve a operar el ")
    assert not chat["novedad_registrada"] and chat["lote_id"] is None
    assert len(sesion.svc.novedades) == novedades  # nada se registra en abastecimiento
    propuesta = sesion.motor.proposals[chat["propuesta_id"]]
    assert "EV-WA-2" in propuesta.event_ids
    evento = next(e for e in sesion.motor.open_events() if e.id == "EV-WA-2")
    assert evento.type == EventType.RESOURCE_UNAVAILABLE and evento.magnitude["resource_id"] == "grua"
    proyecto = sesion.motor.ws.project
    vuelve = datetime.combine(sesion.svc.hoy + timedelta(days=10), datetime.min.time(), tzinfo=proyecto.start.tzinfo)
    assert evento.magnitude["end_h"] == (vuelve - proyecto.start).total_seconds() / 3600  # 00:00 del día 10
    assert propuesta.id not in sesion.integracion.revisiones_propuestas  # no salió de Integracion.proponer

    # Un reintento del mismo mensaje no vuelve a calcular.
    assert enviar(cliente, "por 10 días", mid="WA-2").json()["repetido"]

    opcion = chat["alternativas"][0]
    a = cliente.post("/terreno/aprobar", json=dict(propuesta_id=chat["propuesta_id"],
                                                   alternativa_id=opcion["alternativa_id"], remitente="jefe_obra"))
    assert a.status_code == 200, a.text
    assert a.json()["version"] == sesion.motor.ws.project.version == 2
    assert sesion.integracion.version == 2  # abastecimiento conciliado con el programa nuevo
    grua = next(r for r in sesion.motor.ws.project.resources if r.id == "grua")
    assert any(u.event_id == "EV-WA-2" for u in grua.unavailability)


def test_aprobacion_directa_respeta_el_veto_de_abastecimiento():
    """El veto de abastecimiento también rige para eventos directos al motor (guardián registrado)."""
    from backend.abastecimiento.modelos import AtrasoDespacho
    from .canal import Conflicto, opciones

    sesion: SesionTerreno = nueva_sesion(**RAPIDO)
    evento = DisruptionEvent(id="EV-GRUA", type=EventType.RESOURCE_UNAVAILABLE, effective_h=0,
                             magnitude={"resource_id": "grua", "start_h": 24, "end_h": 120},
                             evidence=["prueba"], confidence=0.9, base_version=1)
    propuesta = sesion.motor.submit_events([evento], cut_h=0, time_budget_s=10)
    # Después de calcular, el hormigón del piso 2 se atrasa 20 días: las alternativas lo usan antes.
    sesion.svc.registrar(AtrasoDespacho(lote_id="HO-P2", fecha=sesion.svc.hoy, dias=20))
    vetos = sesion._vetos(propuesta)
    # HO-P2 tiene que estar entre los vetados. No se exige que sea el único: la propuesta de la grúa
    # sale directo del motor, sin las restricciones de suministro, y según la línea base puede
    # adelantar partidas de otros lotes antes de su entrega (justo lo que el veto atrapa).
    assert "HO-P2" in {f["lote"] for filas in vetos.values() for f in filas}
    assert not opciones(propuesta, vetos)
    alternativa = next(a for a in propuesta.alternatives if a.approvable)
    with pytest.raises(Conflicto, match="Veto de abastecimiento"):
        sesion.aprobar(SolicitudAprobacion(propuesta_id=propuesta.id, alternativa_id=alternativa.id,
                                           remitente="jefe_obra"))
    assert sesion.motor.ws.project.version == 1


# Escenario funcional de 12 pisos, independiente del hardware: línea base y CP-SAT con tiempo
# determinista y límites de reloj holgados, con la búsqueda de recuperación rápida. Aquí no se exige
# latencia: eso es benchmark (test_benchmark_demo.py, marcador benchmark, fuera del CI).
DOCE_PISOS = dict(motor_cfg=dict(cp_time_s=60, hypothesis_cp_time_s=2, max_hypotheses=1, n_orders=4,
                                 cp_deterministic_time=3.0, fast_recovery=True, fast_hint="base",
                                 fast_recovery_stop=True),
                  baseline_s=120, time_budget_s=120)
ATRASO_DEMO = 5
FRASE_DEMO_12_PISOS = f"El hormigón del piso 6 viene atrasado {ATRASO_DEMO} días"


@pytest.mark.slow
def test_demo_ho_p6_con_doce_pisos():
    """HO-P6 con impacto pasivo: la reprogramación lo recupera a costo 0, verificada y aprobable."""
    import time
    from constructiq.domain.integrity import schedule_hash
    from constructiq.domain.models import VerificationStatus
    from constructiq.verification.independent_validator import verify_schedule

    sesion = nueva_sesion(**DOCE_PISOS)
    inicio = time.perf_counter()
    chat = sesion.recibir(MensajeTerreno(mensaje_id="HO-P6-demo", remitente="jefe_obra", texto=FRASE_DEMO_12_PISOS))
    print(f"propuesta HO-P6 en {time.perf_counter() - inicio:.1f} s (informativo, no se exige)")
    assert chat.estado == "propuesta" and chat.lote_id == "HO-P6"
    assert chat.descartadas == []                                              # sin vetos
    propuesta = sesion.motor.proposals[chat.propuesta_id]
    impacto = propuesta.passive_makespan_h - propuesta.baseline_makespan_h
    assert impacto > 0                                                         # el atraso sí impacta
    # identidad de la alternativa recuperadora: la recomendada, ofrecida primero, no es el pasivo
    rec = next(a for a in propuesta.alternatives if a.id == propuesta.recommended_id)
    o = chat.alternativas[0]
    assert o.recomendada and o.alternativa_id == rec.id and rec.id != "A0"
    assert rec.schedule.method.startswith("CP-SAT")
    if rec.id == "A1" and rec.schedule.method.endswith("recuperacion_rapida"):   # se explica como tal
        assert "búsqueda rápida" in chat.nota_calculo and "sin tiempo" not in chat.nota_calculo
    # recuperación efectiva, costo incremental cero, verificación independiente, sin evidencia pendiente
    assert rec.makespan_h <= propuesta.baseline_makespan_h and rec.recovered_h >= impacto
    assert o.dias_atraso == 0 and rec.cost_clp == 0 and o.costo_clp == 0
    assert rec.schedule.verification_status == VerificationStatus.PASSED
    assert rec.approvable and rec.missing_evidence == []
    proyecto = sesion.motor.proposal_projects(propuesta.id)[rec.id]
    assert verify_schedule(proyecto, rec.schedule, reference=propuesta.original_schedule).passed
    # aprobación válida e integridad del programa aprobado
    a = sesion.aprobar(SolicitudAprobacion(propuesta_id=chat.propuesta_id, alternativa_id=rec.id,
                                           remitente="jefe_obra"))
    assert a.version == 2
    # el programa aprobado es exactamente el de la alternativa, sellado con la versión nueva
    sellado = rec.schedule.model_copy(update={"project_version": 2})
    assert schedule_hash(sesion.motor.ws.approved) == schedule_hash(sellado)
    assert sesion.motor.history[-1]["schedule_hash"] == schedule_hash(sellado)
    assert verify_schedule(sesion.motor.ws.project, sesion.motor.ws.approved).passed


# ---- Chat web y respuestas a preguntas ------------------------------------------------------
def test_chat_web_se_sirve(cliente):
    r = cliente.get("/terreno/chat")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    html = r.text
    for esperado in ("El agente está evaluando alternativas y verificando que se puedan ejecutar",
                     "La grúa no funciona por 5 días", "/terreno/mensaje", "/terreno/aprobar",
                     "/terreno/demo/reiniciar", "#FF6B1A", "#43C6DB", "#050607", "Mona Sans"):
        assert esperado in html


def test_respuesta_a_la_pregunta_completa_el_reporte(cliente):
    pregunta = enviar(cliente, f"El hormigón viene atrasado {ATRASO_CON_IMPACTO} días", mid="WA-1").json()
    assert pregunta["estado"] == "falta_dato" and "piso" in pregunta["preguntas"][0]
    chat = enviar(cliente, "2", mid="WA-2").json()
    assert chat["interpretado"] == f"El hormigón viene atrasado {ATRASO_CON_IMPACTO} días. Piso: 2"
    assert chat["estado"] == "propuesta" and chat["lote_id"] == "HO-P2"


def test_mensaje_completo_no_se_mezcla_con_la_pregunta_anterior(cliente):
    enviar(cliente, "No llegó el hormigón", mid="WA-1")
    texto, _, _ = aviso_de_planta(cliente)
    chat = enviar(cliente, texto, mid="WA-2").json()
    # Lo que importa es que no se mezcle con la pregunta: se analiza solo y registra la novedad.
    # Con 2 días puede haber holgura en la línea base, así que vale "propuesta" o "sin_cambios".
    assert chat["interpretado"] is None and chat["lote_id"] == "HO-P2" and chat["novedad_registrada"]
    assert chat["estado"] in ("propuesta", "sin_cambios")


def test_no_llego_sin_piso_y_respuesta(cliente):
    enviar(cliente, "No llegó el hormigón", mid="WA-1")
    chat = enviar(cliente, "el 2", mid="WA-2").json()
    # La entrega de HO-P2 aún no vence (el reloj va en el inicio de la obra): no se inventa un atraso.
    assert chat["interpretado"] == "No llegó el hormigón. Piso: el 2"
    assert chat["estado"] == "falta_dato" and chat["lote_id"] == "HO-P2"
    assert fecha_corta(entrega(cliente, "HO-P2")) in chat["preguntas"][0]


def test_config_de_tiempos(monkeypatch):
    from .config import ConfigCalculo
    assert ConfigCalculo.desde_entorno() == ConfigCalculo(time_budget_s=10, cp_time_s=8, hypothesis_cp_time_s=1,
                                                          recuperacion_rapida=True)
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_TIEMPO_S", "3,5")
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_CP_S", "8")
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_HIPOTESIS_S", "2")
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_RECUPERACION_RAPIDA", "0")
    config = ConfigCalculo.desde_entorno()
    assert config.time_budget_s == 3.5 and config.motor_cfg() == dict(cp_time_s=8, hypothesis_cp_time_s=2)
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_RECUPERACION_RAPIDA", "1")
    assert ConfigCalculo.desde_entorno().motor_cfg()["fast_recovery"] is True
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_CP_S", "rápido")
    with pytest.raises(ValueError, match="CONSTRUCTIQ_TERRENO_CP_S"):
        ConfigCalculo.desde_entorno()
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_CP_S", "0")
    with pytest.raises(ValueError, match="mayor que cero"):
        ConfigCalculo.desde_entorno()


def test_chat_con_nombres_amigables_y_ids_con_codigos(cliente):
    """La capa HTTP traduce los textos; los ids y el glosario conservan los códigos."""
    chat = enviar(cliente, FRASE_PROPUESTA).json()
    assert chat["lote_id"] == "HO-P2" and chat["lote_nombre"] == "Hormigón de muros, piso 2"
    # Nombre completo o, si el texto con nombres completos pasa de 600 caracteres (depende del
    # diagnóstico del cálculo), el abreviado; nunca el código.
    assert ("Hormigón de muros, piso 2" in chat["texto"] or "Hormigón muros P2" in chat["texto"])
    assert "HO-P2" not in chat["texto"]
    assert chat["codigos"]["Hormigón de muros, piso 2"] == "HO-P2"
    assert "pasivo" not in chat["texto"] and len(chat["texto"]) <= 600
    assert all(o["alternativa_id"].startswith(("A", "S", "H")) for o in chat["alternativas"])
    panel = cliente.get(f"/terreno/propuesta/{chat['propuesta_id']}/analisis", params={"remitente": "jefe_obra"}).json()
    assert any(r["tipo"] == "suministro" and r["detalle"].startswith("Hormigón de muros, piso 2 (HO-P2)")
               for r in panel["restricciones"])
    assert all(d["lote_nombre"] == nombre(d["lote"]) for d in panel["dependencias"])
    assert "orden vigente (pasivo)" not in json.dumps(panel, ensure_ascii=False)
    aprobada = cliente.post("/terreno/aprobar", json=dict(
        propuesta_id=chat["propuesta_id"], alternativa_id=opcion_a_aprobar(chat)["alternativa_id"],
        remitente="jefe_obra")).json()
    assert "Aprobado por" in aprobada["texto"] and "pasivo" not in aprobada["texto"]
