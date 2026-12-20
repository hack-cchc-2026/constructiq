"""Habla natural (notas de voz transcritas por Whisper): frases reales del jefe de obra."""
from datetime import date
from itertools import count

import pytest

from .api import nueva_sesion
from .entrada import elegir_opcion
from .reporte import Categoria, ExtractorReglas, MensajeTerreno

HOY = date(2027, 3, 1)
FRASE_VOZ = "Oye, mira, lo que pasa es que el hormigón del piso número 6 viene atrasado en 5 días."


def extraer(texto):
    return ExtractorReglas().extraer(MensajeTerreno(mensaje_id="x", remitente="j", texto=texto), HOY)


def test_piso_numero_y_atraso_en_dias():
    r = extraer(FRASE_VOZ)
    assert (r.categoria, r.piso, r.dias_atraso) == (Categoria.ATRASO_DESPACHO, 6, 5)
    assert r.nueva_fecha_entrega is None  # «en 5 días» ya es el atraso, no una fecha de llegada


@pytest.mark.parametrize("texto", ["La entrega es el hormigón de muros del piso 6.",
                                   "el acero del sector 6", "el hormigón del piso número 6",
                                   "el hormigón del nivel 6 viene atrasado"])
def test_numero_de_piso_o_sector_no_es_fecha(texto):
    assert extraer(texto).nueva_fecha_entrega is None


def test_grua_mala_por_cinco_dias():
    r = extraer("la grúa está mala, no va a funcionar como por cinco días")
    assert (r.categoria, r.recurso, r.duracion_dias, r.inicio) == (Categoria.EQUIPO_DETENIDO, "grua", 5, HOY)


OPCIONES = {"HO-P6": {"material": "hormigon", "piso": 6, "elemento": "muros"},
            "HL-P6": {"material": "hormigon", "piso": 6, "elemento": "losa"}}


@pytest.mark.parametrize("texto,esperado", [
    ("HL-P6", "HL-P6"), ("es el ho-p6", "HO-P6"), ("el segundo", "HL-P6"), ("sí", None), ("no sé", None)])
def test_elegir_opcion_basico(texto, esperado):
    assert elegir_opcion(texto, OPCIONES) == esperado


def test_elegir_opcion_por_descripcion_y_si_ese():
    from backend.abastecimiento.modelos import TipoMaterial
    from .reporte import Elemento
    opciones = {"HO-P6": {"material": TipoMaterial.hormigon, "piso": 6, "elemento": Elemento.muros},
                "HL-P6": {"material": TipoMaterial.hormigon, "piso": 6, "elemento": Elemento.losa}}
    assert elegir_opcion("el de muros del 6", opciones) == "HO-P6"
    assert elegir_opcion("La entrega es el hormigón de losa del piso 6.", opciones) == "HL-P6"
    assert elegir_opcion("el hormigón del piso 6", opciones) is None  # no distingue: no se elige
    assert elegir_opcion("sí, ese", {"HO-P6": opciones["HO-P6"]}) == "HO-P6"
    assert elegir_opcion("sí, ese", opciones) is None  # dos opciones: «ese» no dice cuál


@pytest.fixture(scope="module")
def sesion_base():
    return nueva_sesion(baseline_s=5, time_budget_s=2)


def conversar(*textos):
    s = nueva_sesion(baseline_s=5, time_budget_s=2)
    ids = count()
    return [s.recibir(MensajeTerreno(mensaje_id=f"v{next(ids)}", remitente="jefe_obra", texto=t)) for t in textos]


@pytest.mark.slow
def test_caso_real_de_voz_completo():
    # Antes: preguntaba «¿De qué piso es?» y luego leía el 6 de «piso 6» como fecha (-31 días).
    (r,) = conversar(FRASE_VOZ)
    assert r.lote_id == "HO-P6" and r.novedad_registrada  # «hormigón» sin elemento: el de muros
    assert "(5 días de atraso)" in r.resumen and "(-" not in r.resumen


@pytest.mark.slow
def test_respuesta_el_de_muros_del_6_conserva_el_atraso():
    p, r = conversar("Oye, mira, el hormigón viene atrasado en 5 días.", "el de muros del 6")
    assert p.estado == "falta_dato" and "piso" in p.preguntas[0]
    assert r.lote_id == "HO-P6" and "(5 días de atraso)" in r.resumen


@pytest.mark.slow
def test_elige_la_losa_entre_las_opciones_ofrecidas():
    p, r = conversar("el hormigón viene atrasado en 5 días", "el de losa del piso 1")
    assert "HL-P1" in p.preguntas[0]  # la losa del piso 1 está entre las opciones ofrecidas
    assert r.lote_id == "HL-P1" and "(5 días de atraso)" in r.resumen
