"""Regresiones de auditoría. Ninguna consulta usa una API real."""
from threading import Event
from time import monotonic

import pytest

from .api import nueva_sesion
from .extractor_llm import ExtractorLLM, catalogo_de
from .test_extractor_llm import Doble, FRASE_VOZ, HOY, d, msg, vacio
from .test_texto_libre import estado


@pytest.fixture
def sesion(monkeypatch):
    s = nueva_sesion(pisos=2, baseline_s=3, time_budget_s=2)

    def prohibido(*args, **kwargs):
        pytest.fail("Un mensaje ambiguo intentó registrar una novedad o recalcular")

    monkeypatch.setattr(s.svc, "registrar", prohibido)
    monkeypatch.setattr(s.integracion, "proponer", prohibido)
    monkeypatch.setattr(s.motor, "submit_events", prohibido)
    return s


@pytest.mark.parametrize("respuesta", [
    "HO-P10", "HO-P100", "HO-P1 y HO-P2", "no es HO-P1", "no es el segundo", "el segundo no",
    "no, el segundo es otro", "no es el de muros del 1", "¿es el segundo?", "el segundo o el primero",
    "sí, ese", "no sé", "no es el piso 2", "ninguno", "HO-P1 y HL-P1",
])
def test_opcion_no_confirmada(sesion, respuesta):
    s = sesion
    s.recibir(msg("El hormigón viene atrasado en 5 días", "a"))
    pendiente = s.pendientes["jefe_obra"]
    assert "HO-P1" in pendiente[2] and len(pendiente[2]) > 1
    antes = estado(s)
    r = s.recibir(msg(respuesta, "b"))
    assert r.estado == "falta_dato" and not r.novedad_registrada
    assert s.pendientes["jefe_obra"] == pendiente and estado(s) == antes


@pytest.mark.parametrize("texto,datos", [
    ("El hormigón del piso 2 se atrasa 5 días", dict(material=d("acero", "hormigón"))),
    ("La losa se atrasa 5 días", dict(elemento=d("muros", "losa"))),
    ("El hormigón del piso 2 está atrasado", dict(dias_atraso=d(2, "2"))),
    ("El hormigón del piso 2 está atrasado", dict(nueva_fecha=d("2027-08-17", "2"))),
    ("El hormigón del sector 5 está atrasado", dict(dias_atraso=d(5, "5"))),
    ("Se atrasa 5 días", dict(lote_id=d("HL-P2", "texto inexistente"))),
    ("Se atrasa 5 días", dict(lote_id=d("HL-P2", "5 días"))),
    ("Se atrasa 5 días", dict(piso=d(5, "5"))),
    ("El hormigón del piso 2 llega mañana", dict(nueva_fecha=d("2030-01-01", "mañana"))),
    ("El hormigón del piso 2 se atrasa 5 días", dict(dias_atraso=d(5.9, "5 días"))),
    ("El acero del piso 2 se atrasa 5 días", dict(lote_id=d("HL-P2", "acero del piso 2"))),
    ("Hay lluvia", dict(tipo="WEATHER", fenomeno=d("viento", "lluvia"))),
    ("Llega el camión", dict(tipo="RESOURCE_UNAVAILABLE", recurso=d("grua", "camión"))),
    ("Llegó el acero", dict(tipo="CERTIFICATE_RECEIVED")),
])
def test_datos_sin_respaldo(sesion, texto, datos):
    js = vacio(**{"tipo": "SUPPLY_DELAY", **datos})
    e = ExtractorLLM(Doble([("", js)]), catalogo_de(sesion.svc))
    r = e.extraer(msg(texto), HOY)
    assert r.descartes_llm and r.texto_original == texto and not e.ultimo_error


def test_descartes_impiden_escritura_y_doble_consulta(sesion, monkeypatch):
    s = sesion
    antes = estado(s)
    salida = vacio(tipo="SUPPLY_DELAY", material=d("acero", "hormigón"),
                   piso=d(2, "piso 2"), dias_atraso=d(5, "5 días"))
    doble = Doble([("", salida)])
    s.extractor = ExtractorLLM(doble, catalogo_de(s.svc))
    monkeypatch.setattr("backend.integraciones.canal.revisar_intencion",
                        lambda *args: pytest.fail("consulta duplicada"))
    r = s.recibir(msg("Se corre 5 días el hormigón del piso 2"))
    assert len(doble.prompts) == 1 and r.estado == "falta_dato"
    assert "verificar" in r.resumen and estado(s) == antes


def test_timeout_no_espera_al_proveedor_ni_acumula_trabajo():
    liberar, termino = Event(), Event()
    llamadas = []

    class Lento:
        def traducir(self, *args):
            llamadas.append(1)
            liberar.wait(4)
            termino.set()
            return vacio()

    e = ExtractorLLM(Lento(), timeout_s=0.05)
    inicio = monotonic()
    try:
        for _ in range(2):
            r = e.extraer(msg(FRASE_VOZ), HOY)
            assert r.piso == 6 and r.dias_atraso == 5 and e.ultimo_error == "TimeoutError"
        assert monotonic() - inicio < 1
    finally:
        liberar.set()
    assert termino.wait(2) and len(llamadas) == 1
    assert r.extractor == "reglas-v1" and e.ultimo_error == "TimeoutError"


def test_llm_resuelve_giro_coloquial_sin_segunda_consulta(monkeypatch):
    s = nueva_sesion(pisos=2, baseline_s=3, time_budget_s=2)
    monkeypatch.setattr(s.integracion, "proponer", lambda *a, **k: {"estado": "sin_cambios"})
    monkeypatch.setattr("backend.integraciones.canal.revisar_intencion",
                        lambda *args: pytest.fail("consulta duplicada"))
    texto = "Se corre 5 días el hormigón del piso 2"
    doble = Doble([("", vacio(tipo="SUPPLY_DELAY", material=d("hormigon", "hormigón"),
                              piso=d(2, "piso 2"), dias_atraso=d(5, "5 días")))])
    s.extractor = ExtractorLLM(doble, catalogo_de(s.svc))
    n = len(s.svc.novedades)
    r = s.recibir(msg(texto))
    assert r.lote_id == "HO-P2" and r.novedad_registrada
    assert s.recibir(msg(texto)).repetido
    assert len(doble.prompts) == 1 and len(s.svc.novedades) == n + 1


def test_opcion_valida_preserva_mensajes_literales(monkeypatch):
    s = nueva_sesion(pisos=2, baseline_s=3, time_budget_s=2)
    monkeypatch.setattr(s.integracion, "proponer", lambda *a, **k: {"estado": "sin_cambios"})
    primero = "El hormigón se atrasa 5 días."
    s.recibir(msg(primero, "inicio"))
    codigo = s.pendientes["jefe_obra"][2][1]
    r = s.recibir(msg("el segundo", "fin"))
    assert r.novedad_registrada and r.lote_id == codigo
    assert s.svc.novedades[-1].nota.endswith(primero + " | el segundo")
    assert not s.pendientes and not s.turnos
