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


# ------------------------------------------------------------------ nunca afirmar algo falso
FRASE_13_AGO = "El hormigón del piso 6 llega con unos días de atraso y llegaría el 13 de agosto"


def test_fecha_con_mes_no_se_trunca():
    # Antes la ventana de 40 caracteres cortaba «el 13 de agosto» en «el 1» (y el chat decía «1 jul»).
    r = extraer(FRASE_13_AGO)
    assert r.nueva_fecha_entrega == date(2027, 8, 13) and r.fragmentos["nueva_fecha_entrega"] == "el 13 de agosto"


@pytest.mark.parametrize("texto", ["llega con unos días de atraso", "viene con algunos días de atraso",
                                   "trae varios días de atraso", "se atrasa un par de días",
                                   "viene con pocos días de atraso"])
def test_cantidad_vaga_no_es_un_numero(texto):
    r = extraer("el hormigón del piso 6 " + texto)
    assert r.dias_atraso is None and r.nueva_fecha_entrega is None


def test_la_fecha_explicita_gana_sobre_la_primera_ancla():
    r = extraer("el acero llega mañana, no, perdón, llega el 20 de marzo")
    assert r.nueva_fecha_entrega == date(2027, 3, 20)


@pytest.mark.slow
def test_caso_13_de_agosto_nunca_dice_no_hay_atraso():
    (r,) = conversar(FRASE_13_AGO)
    assert "no hay atraso" not in r.texto
    assert r.estado == "falta_dato" or "13 ago" in r.resumen


@pytest.mark.slow
def test_atraso_con_fecha_anterior_a_lo_comprometido_pregunta():
    s = nueva_sesion(baseline_s=5, time_budget_s=2)
    comprometida = s.svc.lotes["HO-P6"].fecha_entrega
    antes = comprometida.replace(day=1) if comprometida.day > 1 else comprometida
    meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
             "octubre", "noviembre", "diciembre"]
    texto = f"el hormigón del piso 6 viene atrasado, llega el {antes.day} de {meses[antes.month - 1]}"
    r = s.recibir(MensajeTerreno(mensaje_id="c1", remitente="jefe_obra", texto=texto))
    assert r.estado == "falta_dato" and "no hay atraso" not in r.texto
    assert "¿Cuál es la nueva fecha?" in r.texto and not r.novedad_registrada


# ------------------------------------------------------------------ semanas y «N días más»
@pytest.mark.parametrize("texto,dias", [("el acero viene atrasado una semana", 7),
                                        ("una semana de atraso en el hormigón del piso 6", 7),
                                        ("el hormigón viene atrasado dos semanas", 14),
                                        ("el hormigón del piso 6 se atrasa, son 7 días más", 7)])
def test_atraso_en_semanas_y_dias_mas(texto, dias):
    assert extraer(texto).dias_atraso == dias


@pytest.mark.parametrize("texto", ["el hormigón del piso 6 llega la próxima semana",
                                   "el hormigón viene atrasado, llega esta semana",
                                   "el acero viene atrasado, llega la otra semana"])
def test_proxima_o_esta_semana_no_son_siete_dias(texto):
    r = extraer(texto)
    assert r.dias_atraso is None and r.nueva_fecha_entrega is None


def test_en_7_dias_mas_es_fecha_desde_hoy_y_son_7_dias_mas_es_atraso():
    r = extraer("el hormigón llega en 7 días más")
    assert r.nueva_fecha_entrega == date(2027, 3, 8) and r.dias_atraso is None
    r = extraer("el hormigón se atrasa, son 7 días más")
    assert r.dias_atraso == 7 and r.nueva_fecha_entrega is None


def test_grua_por_una_semana():
    assert extraer("la grúa no funciona por una semana").duracion_dias == 7


@pytest.mark.slow
def test_unos_dias_pregunta_y_acepta_7_dias_mas():
    p, r = conversar("el hormigón del piso 6 viene con unos días de atraso", "7 días más")
    assert p.estado == "falta_dato" and "fecha" in p.texto
    assert r.lote_id == "HO-P6" and "(7 días de atraso)" in r.resumen


@pytest.mark.slow
def test_respuesta_en_7_dias_mas_es_fecha_desde_hoy():
    p, r = conversar("el hormigón del piso 6 viene con unos días de atraso", "en 7 días más")
    assert p.estado == "falta_dato"
    assert "no hay atraso" not in r.texto and "en 7 dias mas" in normalizar_texto(r.interpretado)


def normalizar_texto(t):
    from .reporte import normalizar
    return normalizar(t or "")


# ------------------------------------------------------------------ mensaje cortado y rango de días
def test_lluvia_lunes_y_martes_son_dos_dias():
    r = extraer("va a llover el lunes y martes")
    assert r.categoria == Categoria.CLIMA and (r.fin - r.inicio).days == 2


@pytest.mark.slow
def test_mensaje_cortado_pregunta_dias_o_fecha():
    p, r = conversar("el hormigón del sexto piso llega con una semana…", "el 13 de agosto")
    assert p.estado == "falta_dato" and "días de atraso" in p.preguntas[0] and "piso 6" in p.preguntas[0]
    assert "No identifiqué" not in p.texto
    assert r.lote_id == "HO-P6" and "13 ago" in r.resumen and "no hay atraso" not in r.texto


@pytest.mark.slow
def test_mensaje_cortado_acepta_7_dias_mas():
    _, r = conversar("el hormigón del sexto piso llega con una semana…", "7 días más")
    assert r.lote_id == "HO-P6" and "(7 días de atraso)" in r.resumen
