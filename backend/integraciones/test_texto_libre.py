"""Regresión de texto libre y aislamiento del programa frente a mensajes ajenos."""
from itertools import product
from random import Random

from fastapi.testclient import TestClient
from constructiq.domain.integrity import schedule_hash

from .api import crear_app_demo
from .test_api import enviar


def cliente_demo():
    return TestClient(crear_app_demo(pisos=2, baseline_s=3, time_budget_s=10,
                                    motor_cfg=dict(cp_time_s=3, hypothesis_cp_time_s=1,
                                                   max_hypotheses=1)))


def estado(s):
    return (schedule_hash(s.motor.ws.approved), s.motor.ws.project.version, len(s.motor.history),
            tuple((k, p.status) for k, p in s.motor.proposals.items()), len(s.svc.novedades),
            repr(s.evidencias), repr(s.condiciones), repr(s.svc.lotes))


def comprobar_aviso(r, texto):
    assert r.status_code == 200, texto
    j = r.json()
    assert j["estado"] == "falta_dato" and j["preguntas"] and j["resumen"], texto
    assert not j["novedad_registrada"] and not j["alternativas"] and not j["propuesta_id"], texto
    assert not j["estimacion_gg"] and not j["recalculado"], texto


def corpus():
    yield from [
        "Llueve en mi casa por 2 días", "Hoy llueve y hay viento hasta mañana",
        "El hormigón viene atrasado 5 días y la grúa no funciona",
        "La grúa está en funcionamiento, ayer estuvo parada por 5 días",
        "No tenemos el certificado del acero del piso 2", "La grúa ya se reparó, estuvo parada por 2 días",
        "El acero del piso 2 se atrasa 3 días y además hay viento", "", "  ", "\n\t", "😊🙃", "¿?", "hola", "gracias", "qué eres", "ayuda", "adiós", "こんにちは",
        "Dime un chiste", "¿Quién ganó el partido?", "🤷🏾‍♂️", "🧱", "¿Cuánto cuesta el acero?",
        "me llegó el correo", "la pizza viene atrasada 5 días", "llegó el Uber", "no llegó el bus",
        "me llegó el pedido del supermercado", "el avión viene atrasado 3 días", "¿qué hora es?",
        "ok", "aprueba la propuesta", "acepto la A1", "cancela la obra", "Sí, hazlo", "suma 2 + 2",
        "lluvia de ideas mañana por 3 días", "en mi juego la grúa no funciona por 2 días",
        "La grúa de mi auto no funciona por 5 días", "No hay lluvia por 3 días", "no hay viento hasta mañana",
        "la grúa no está parada por 5 días", "la grúa no falló hoy por 5 días", "la grúa ya funciona",
        "mañana no va a llover", "no se espera lluvia mañana", "sin lluvia hasta mañana",
        "¿La grúa no funciona por 5 días?", "El hormigón del piso 2 no se atrasó 5 días",
        "Si el hormigón del piso 2 se atrasa 5 días, qué pasa", "no registres que llegó el acero del piso 2",
        "el acero del piso 2 podría atrasarse 5 días", "el acero y el hormigón del piso 2 se atrasan 5 días",
        "la grúa no funciona por 2 días y 4 días", "el hormigón del piso 2 se atrasa 5 días o 7 días",
        "no se si llegó el acero del piso 2", "el acero del piso 2 y 3 se atrasa 5 días",
        "Lluvia de estrellas hoy por 3 días", "La grúa no funciona por 0 días",
        "El hormigón del piso 0 se atrasa 5 días", "el acero del piso -1 viene atrasado 2 días",
        "el hormigón del piso 2 se atrasa 1,5 días", "el acero del piso 2 llega el 31 de febrero",
        "la grúa no funciona por -1 días", "el acero del piso 999 se atrasa 2 días",
        "A" * 1000, "⚒" * 1001, "el acero del piso 2 se atrasa 5 días " + "a" * 5000,
    ]
    for objeto, verbo, final in product(
            ["el café", "mi gato", "el tren", "mi sueldo", "la bicicleta", "el taxi", "la encomienda",
             "el correo", "mi almuerzo", "la pizza", "el avión", "la micro"],
            ["llegó", "no llegó", "se atrasa", "se demora", "llega", "viene tarde"],
            ["", " mañana", " al piso 2", " 5 días", " el 19", " en 2 días"]):
        yield f"{objeto} {verbo}{final}"
    rng = Random(2026)
    for _ in range(500):
        yield "".join(rng.choices("! .,¿?\n0129ñβあ💡🧱abcdefABCxyz\u0301\u200b", k=rng.randint(1, 200)))


def test_textos_libres_no_ejecutan_ni_modifican(monkeypatch):
    def inesperado(*args, **kwargs):
        raise AssertionError("Un texto ajeno intentó registrar o calcular")

    with cliente_demo() as c:
        s = c.app.state.sesion()
        antes = estado(s)
        for obj, metodo in [(s.svc, "registrar"), (s.integracion, "proponer"), (s.motor, "submit_events")]:
            monkeypatch.setattr(obj, metodo, inesperado)
        for i, t in enumerate(corpus()):
            comprobar_aviso(enviar(c, t, mid=f"IN-{i}"), t)
        assert estado(s) == antes


def test_interrupcion_y_reanudacion():
    with cliente_demo() as c:
        s = c.app.state.sesion()
        enviar(c, "El hormigón viene atrasado 20 días", mid="inicio")
        pendiente = s.pendientes.copy()
        assert pendiente["jefe_obra"][1] == "piso"
        for i, t in enumerate(["hola", "2 pizzas", "¿piso 2?", "me llegó el correo", "mañana", "🍕", "0"]):
            comprobar_aviso(enviar(c, t, mid=f"pausa-{i}"), t)
            assert s.pendientes == pendiente
        j = enviar(c, "2", mid="fin").json()
        assert j["lote_id"] == "HO-P2" and j["novedad_registrada"] and j["propuesta_id"]
        assert not s.pendientes
        antes = estado(s)
        for i, t in enumerate(["hola", "acepto", "me llegó el correo", "¿cambió la grúa?", "ayuda"]):
            comprobar_aviso(enviar(c, t, mid=f"post-{i}"), t)
        assert enviar(c, "hola", mid="post-0").json()["repetido"]
        assert enviar(c, "otra cosa", mid="post-0").status_code == 409
        for i, t in enumerate(["hola", "no sé", "¿Qué pasa si ponemos un tope de 900 mil?", "pizza hasta 800 mil"]):
            r = c.post("/terreno/ajustar", json=dict(mensaje_id=f"aj-{i}", remitente="jefe_obra",
                                                     propuesta_id=j["propuesta_id"], texto=t))
            assert r.status_code == 200 and r.json()["estado"] == "falta_dato", t
        assert estado(s) == antes


def test_cancelar_solo_descarta_la_pregunta():
    with cliente_demo() as c:
        s = c.app.state.sesion()
        antes = estado(s)
        enviar(c, "Se cayó la grúa", mid="uno")
        assert s.pendientes["jefe_obra"][1] == "fin"
        enviar(c, "cancelar", mid="dos")
        comprobar_aviso(enviar(c, "por 5 días", mid="tres"), "por 5 días")
        assert not s.pendientes and estado(s) == antes


def test_avisos_legitimos_siguen_pasando():
    from .entrada import advertencia
    from .normalizador import procesar, EstadoNormalizacion
    from .reporte import MensajeTerreno
    with cliente_demo() as c:
        s = c.app.state.sesion()
        for t in ("La grúa no funciona por 5 días", "Hay mucho viento, no se puede usar la grúa hasta mañana",
                  "El proveedor confirmó por correo que el acero del piso 2 se atrasa 3 días",
                  "El hormigón del piso 2 se atrasa cinco días", "Mañana se pronostica lluvia"):
            assert advertencia(t) is None, t
            _, resultado = procesar(MensajeTerreno(remitente="jefe_obra", mensaje_id="v", texto=t), s.svc,
                                    None, s.motor.ws.project, s.motor.ws.approved)
            assert resultado.estado == EstadoNormalizacion.listo, (t, resultado.resumen)


def test_avisos_de_grua_no_pierden_el_hilo():
    with cliente_demo() as c:
        s = c.app.state.sesion()
        enviar(c, "Se cayó la grúa", mid="grua")
        for i, t in enumerate(["2 pizzas", "por 3 días de vacaciones", "mañana voy al cine", "?", "por 0 días"]):
            comprobar_aviso(enviar(c, t, mid=f"grua-{i}"), t)
            assert s.pendientes["jefe_obra"] == ("Se cayó la grúa", "fin", [])
        j = enviar(c, "por 5 días", mid="respuesta").json()
        assert j["interpretado"] == "Se cayó la grúa. por 5 días"
        assert j["propuesta_id"] and not s.pendientes


def test_contrafactuales_y_rangos_no_modifican_la_obra(monkeypatch):
    with cliente_demo() as c:
        s = c.app.state.sesion()
        antes = estado(s)
        def prohibido(*args, **kwargs):
            raise AssertionError("Se intentó ejecutar un mensaje incierto")
        monkeypatch.setattr(s.svc, "registrar", prohibido)
        monkeypatch.setattr(s.motor, "submit_events", prohibido)
        mensajes = [
            "La grúa no se cayó hoy por 3 días", "La grúa no está fuera de servicio hasta mañana",
            "No se esperan precipitaciones mañana", "El acero del piso 2 llega en tres o cinco días",
            "El acero del piso 1-2 se atrasa 5 días", "El hormigón del piso uno o dos llega mañana",
            "La grúa no funciona por un día y medio", "Llegó la entrega del piso 2",
            "La grúa está parada por 2 días y medio", "Se atrasó el despacho del piso 2 cinco días",
        ]
        for prefijo, hecho, sufijo in product(
            ("Me preguntan si", "Como ejemplo,", "Confírmame si", "Dicen que", "Solo una simulación,",
             "No es que", "Creo que", "Descarta esto,", "Consulta,", "En caso de que"),
            ("la grúa no funciona por 5 días", "el acero del piso 2 se atrasa 5 días",
             "llegó el hormigón del piso 2", "hay viento hasta mañana", "llueve por 2 días"),
            ("", ".", "!", "…")):
            mensajes.append(f"{prefijo} {hecho}{sufijo}")
        for i, t in enumerate(mensajes):
            comprobar_aviso(enviar(c, t, mid=f"duda-{i}"), t)
        assert estado(s) == antes and not s.pendientes


def test_revision_semantica_es_opcional_y_solo_puede_vetar(monkeypatch):
    from .entrada import revisar_intencion

    class Clasificador:
        name = "nvidia"
        llamadas = 0
        salida = None

        def chat(self, mensajes, tools, timeout_s):
            self.llamadas += 1
            assert tools is None and 0 < timeout_s <= 1.5
            assert len(mensajes) == 2 and mensajes[-1] == {"role": "user", "content": hecho}
            if self.salida == "timeout":
                raise TimeoutError()
            return self.salida

    hecho = "La grúa no funciona por 5 días"
    modelo = Clasificador()
    monkeypatch.delenv("CONSTRUCTIQ_REVISAR_INTENCION", raising=False)
    assert revisar_intencion(hecho, modelo) is None and modelo.llamadas == 0
    monkeypatch.setenv("CONSTRUCTIQ_REVISAR_INTENCION", "1")
    assert revisar_intencion(hecho, None)
    with cliente_demo() as c:
        s = c.app.state.sesion()
        monkeypatch.setattr(s.motor, "llm", modelo)
        antes = estado(s)
        comprobar_aviso(enviar(c, "hola", mid="ajeno"), "hola")
        assert modelo.llamadas == 0
        for i, salida in enumerate(("timeout", None, {}, {"content": "ACLARAR"}, {"content": "quizás"},
                                    {"content": "REPORTE", "tool_calls": [{"name": "aprobar"}]})):
            modelo.salida = salida
            for _ in range(2):
                comprobar_aviso(enviar(c, hecho, mid=f"rev-{i}"), hecho)
            assert modelo.llamadas == i + 1
        assert estado(s) == antes
        modelo.salida = {"content": "REPORTE"}
        assert revisar_intencion(hecho, modelo) is None
        comprobar_aviso(enviar(c, "¿La grúa no funciona por 5 días?", mid="consulta"), "consulta")
        assert modelo.llamadas == 7
