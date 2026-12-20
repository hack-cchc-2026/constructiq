"""Extractor con LLM: el LLM traduce, la validación descarta lo no respaldado y sin LLM quedan las reglas.

Sin red: el backend es un doble que devuelve el JSON que devolvería el modelo.
"""
import json
from datetime import date
from itertools import count

import pytest

from backend.abastecimiento.modelos import TipoMaterial

from .api import nueva_sesion
from .extractor_llm import CAMPOS, BackendProveedor, backend_desde_entorno, Contexto, ExtractorLLM, catalogo_de
from .reporte import Categoria, Elemento, MensajeTerreno, normalizar

HOY = date(2027, 3, 1)
FRASE_VOZ = "Oye, mira, lo que pasa es que el hormigón del piso número 6 viene atrasado en 5 días."
GRUA = "la grúa está mala, no va a funcionar como por cinco días"


def vacio(**datos) -> dict:
    base = {k: None for k in CAMPOS}
    base.update(tipo="NINGUNO", no_llego=False)
    base.update(datos)
    return base


def d(valor, fragmento):
    return {"valor": valor, "fragmento": fragmento}


class Doble:
    """Backend de prueba: responde según el texto que recibe; registra cada prompt."""
    nombre = "doble"

    def __init__(self, respuestas):
        self.respuestas = respuestas  # lista de (trozo del prompt, json) o una excepción
        self.prompts = []

    def traducir(self, prompt, timeout_s):
        self.prompts.append(prompt)
        if isinstance(self.respuestas, Exception):
            raise self.respuestas
        texto = prompt.split("<texto>")[-1]
        for clave, js in self.respuestas:
            if clave in texto:
                return js
        return vacio()


def msg(texto, i="x"):
    return MensajeTerreno(mensaje_id=i, remitente="jefe_obra", texto=texto)


RESP_VOZ = vacio(tipo="SUPPLY_DELAY", material=d("hormigon", "hormigón"), piso=d(6, "piso número 6"),
                 dias_atraso=d(5, "atrasado en 5 días"))
RESP_GRUA = vacio(tipo="RESOURCE_UNAVAILABLE", recurso=d("grua", "grúa"), inicio=d(HOY.isoformat(), "está mala"),
                  duracion_dias=d(5, "como por cinco días"))


def test_traduce_la_frase_de_voz_con_respaldo():
    r = ExtractorLLM(Doble([("piso número 6", RESP_VOZ)])).extraer(msg(FRASE_VOZ), HOY)
    assert (r.categoria, r.material, r.piso, r.dias_atraso) == (Categoria.ATRASO_DESPACHO, TipoMaterial.hormigon, 6, 5)
    assert r.extractor == "llm-doble" and r.descartes_llm == []


def test_grua_mala_por_cinco_dias():
    r = ExtractorLLM(Doble([("grúa", RESP_GRUA)])).extraer(msg(GRUA), HOY)
    assert (r.categoria, r.recurso, r.inicio, r.duracion_dias) == (Categoria.EQUIPO_DETENIDO, "grua", HOY, 5)


def test_descarta_lo_que_el_texto_no_respalda():
    inventado = vacio(tipo="SUPPLY_DELAY", material=d("hormigon", "hormigón"),
                      piso=d(6, "piso 6"),                          # no está en el texto
                      dias_atraso=d(6, "piso número 6"),            # el 6 del piso no son días
                      nueva_fecha=d("2027-03-06", "piso número 6"))  # ni una fecha
    r = ExtractorLLM(Doble([("piso", inventado)])).extraer(msg(FRASE_VOZ), HOY)
    assert r.piso is None and r.dias_atraso is None and r.nueva_fecha_entrega is None
    assert len(r.descartes_llm) == 3 and r.material == TipoMaterial.hormigon


@pytest.mark.parametrize("falla", [TimeoutError("lento"), RuntimeError("sin red"), ValueError("JSON inválido")])
def test_sin_llm_usa_las_reglas(falla):
    e = ExtractorLLM(Doble(falla))
    r = e.extraer(msg(FRASE_VOZ), HOY)
    assert r.extractor == "reglas-v1" and r.piso == 6 and r.dias_atraso == 5 and e.ultimo_error


def test_tipo_desconocido_vuelve_a_las_reglas():
    r = ExtractorLLM(Doble([("piso", {"tipo": "INVENTADO"})])).extraer(msg(FRASE_VOZ), HOY)
    assert r.extractor == "reglas-v1"


def test_tipo_no_conectado_queda_marcado():
    js = vacio(tipo="DURATION_CHANGE")
    r = ExtractorLLM(Doble([("moldaje", js)])).extraer(msg("el moldaje está rindiendo la mitad"), HOY)
    assert r.categoria == Categoria.DESCONOCIDA and r.evento_no_conectado.startswith("DURATION_CHANGE")


def test_lote_elegido_debe_existir_y_completa_los_datos():
    catalogo = [{"lote_id": "HO-P6", "nombre": "hormigón de muros del piso 6", "material": TipoMaterial.hormigon,
                 "piso": 6, "elemento": Elemento.muros, "entrega": "6 ago"}]
    texto = "Oye, el hormigón viene atrasado en 5 días. el de muros del 6"
    js = vacio(tipo="SUPPLY_DELAY", lote_id=d("HO-P6", "el de muros del 6"), dias_atraso=d(5, "atrasado en 5 días"))
    r = ExtractorLLM(Doble([("muros", js)]), lambda: catalogo).extraer(msg(texto), HOY)
    assert (r.material, r.piso, r.elemento, r.dias_atraso) == (TipoMaterial.hormigon, 6, Elemento.muros, 5)
    assert r.texto_original == texto and all(f in normalizar(texto) for f in r.fragmentos.values())
    js["lote_id"] = d("XX-P9", "el de muros del 6")
    r = ExtractorLLM(Doble([("muros", js)]), lambda: catalogo).extraer(msg(texto), HOY)
    assert r.piso is None and any("XX-P9" in x for x in r.descartes_llm)


def test_prompt_lleva_pregunta_y_opciones_sin_catalogo():
    doble = Doble([])
    ctx = Contexto(catalogo=[{"lote_id": "HO-P6", "nombre": "hormigón de muros del piso 6", "entrega": "6 ago"}],
                   pregunta="¿De qué piso es?", opciones=["HO-P1", "HL-P1"], texto_anterior="el hormigón viene atrasado")
    ExtractorLLM(doble).extraer(msg("el de muros del 6"), HOY, ctx)
    p = doble.prompts[0]
    assert "HO-P6: hormigón de muros del piso 6" not in p and "6 ago" not in p and "¿De qué piso es?" in p and "HO-P1, HL-P1" in p
    assert "2027-03-01" in p


def test_nvidia_compacto():
    class Cliente:
        name = "nvidia"

        def chat(self, mensajes, tools, timeout_s):
            assert timeout_s == 2 and tools is None
            assert sum(len(m["content"]) for m in mensajes) < 3500
            return {"content": json.dumps(RESP_VOZ), "finish_reason": "stop"}

    r = ExtractorLLM(BackendProveedor(Cliente())).extraer(msg(FRASE_VOZ), HOY)
    assert r.extractor == "llm-nvidia" and r.piso == 6 and r.dias_atraso == 5


def test_modelo_independiente(monkeypatch):
    monkeypatch.setenv("CONSTRUCTIQ_EXTRACTOR", "nvidia")
    monkeypatch.setenv("NVIDIA_API_KEY", "prueba")
    monkeypatch.setenv("NVIDIA_CHAT_MODEL", "chat")
    monkeypatch.setenv("NVIDIA_EXTRACTOR_MODEL", "otro")
    assert backend_desde_entorno().proveedor.model == "otro"
    monkeypatch.delenv("NVIDIA_EXTRACTOR_MODEL")
    assert backend_desde_entorno().proveedor.model == "chat"
    monkeypatch.delenv("NVIDIA_API_KEY")
    assert backend_desde_entorno() is None


def test_pausa_y_recuperacion(monkeypatch):
    from . import extractor_llm
    from types import SimpleNamespace
    ahora = 100
    monkeypatch.setattr(extractor_llm, "reloj", SimpleNamespace(monotonic=lambda: ahora))
    doble = Doble(TimeoutError())
    e = ExtractorLLM(doble)
    assert e.extraer(msg(FRASE_VOZ), HOY).extractor == "reglas-v1"
    doble.respuestas = [("", RESP_VOZ)]
    ahora += 59
    assert e.extraer(msg(FRASE_VOZ), HOY).extractor == "reglas-v1"
    assert len(doble.prompts) == e.omitidas_pausa == 1
    ahora += 1
    assert e.extraer(msg(FRASE_VOZ), HOY).extractor.startswith("llm-")
    assert len(doble.prompts) == 2


@pytest.mark.parametrize("respuesta", [
    {"content": '{"tipo":"NINGUNO"}', "finish_reason": "length"},
    {"content": '{"tipo":"NINGUNO","no_llego":"false"}'},
    {"content": 'texto {"tipo":"NINGUNO"}'},
    {"content": '{"tipo":"NINGUNO","orden":"aprobar"}'},
])
def test_salida_invalida_vuelve_a_reglas(respuesta):
    class Cliente:
        def chat(self, *args, **kwargs):
            return respuesta

    e = ExtractorLLM(BackendProveedor(Cliente()))
    assert e.extraer(msg(FRASE_VOZ), HOY).extractor == "reglas-v1"


# ------------------------------------------------------------------ conversación en el canal
def conversar(doble, *textos):
    s = nueva_sesion(baseline_s=5, time_budget_s=2)
    s.extractor = ExtractorLLM(doble, catalogo_de(s.svc))
    ids = count()
    return [s.recibir(msg(t, f"l{next(ids)}")) for t in textos]


@pytest.mark.slow
def test_canal_conserva_el_atraso_y_toma_la_opcion_elegida():
    primero = "Oye, mira, el hormigón viene atrasado en 5 días."
    doble = Doble([
        ("el de muros del 6", vacio(tipo="SUPPLY_DELAY", lote_id=d("HO-P6", "el de muros del 6"),
                                    dias_atraso=d(5, "atrasado en 5 días"))),
        ("atrasado", vacio(tipo="SUPPLY_DELAY", material=d("hormigon", "hormigón"),
                           dias_atraso=d(5, "atrasado en 5 días"))),
    ])
    p, r = conversar(doble, primero, "sí, el de muros del 6")
    assert p.estado == "falta_dato" and "piso" in p.preguntas[0]
    assert doble.prompts == []  # los dos turnos se resolvieron por reglas
    assert r.lote_id == "HO-P6" and "(5 días de atraso)" in r.resumen


@pytest.mark.slow
def test_canal_dice_con_honestidad_lo_que_no_reprograma():
    (r,) = conversar(Doble([("moldaje", vacio(tipo="DURATION_CHANGE"))]), "el moldaje está rindiendo la mitad")
    assert r.estado == "falta_dato" and "no puedo reprogramar" in r.resumen and not r.novedad_registrada


def test_una_semana_respalda_siete_dias_y_unos_dias_no_respalda_uno():
    texto = "el acero viene atrasado una semana"
    js = vacio(tipo="SUPPLY_DELAY", material=d("acero", "acero"), dias_atraso=d(7, "atrasado una semana"))
    r = ExtractorLLM(Doble([("acero", js)])).extraer(msg(texto), HOY)
    assert r.dias_atraso == 7
    texto = "el acero viene con unos días de atraso"
    js = vacio(tipo="SUPPLY_DELAY", material=d("acero", "acero"), dias_atraso=d(1, "unos días de atraso"))
    r = ExtractorLLM(Doble([("acero", js)])).extraer(msg(texto), HOY)
    assert r.dias_atraso is None
