from datetime import date, time

import pytest
from pydantic import ValidationError

from backend.abastecimiento.modelos import TipoMaterial
from .reporte import (Categoria, Elemento, EstadoCertificado, ExtractorReglas, Fenomeno, MensajeTerreno,
                      ReporteTerreno, extraer)

HOY = date(2027, 2, 13)  # sábado; día de la simulación "alertas" de abastecimiento


def reporte(texto, hoy=HOY):
    return extraer(MensajeTerreno(mensaje_id="M-1", remitente="jefe_obra", texto=texto), hoy)


def test_frase_de_la_demo_ho_p6():
    r = reporte("No llegó el hormigón del piso 6, la planta dice que llega en 2 días")
    assert r.categoria == Categoria.ENTREGA_NO_RECIBIDA
    assert r.material == TipoMaterial.hormigon
    assert r.piso == 6
    assert r.nueva_fecha_entrega == date(2027, 2, 15)
    assert r.dias_atraso is None  # el mensaje da la llegada, no el atraso respecto del compromiso
    assert r.fragmentos["nueva_fecha_entrega"] == "en 2 dias"
    assert r.reporte_id == "M-1" and r.reportado_por == "jefe_obra"
    assert r.fecha_referencia == HOY and r.extractor == "reglas-v1"


def test_lo_que_no_se_dice_queda_vacio():
    r = reporte("no llegó el hormigón de las 10 para la losa del 7")
    assert (r.material, r.piso, r.elemento) == (TipoMaterial.hormigon, 7, Elemento.losa)
    assert r.hora_programada == time(10, 0)
    assert r.sector is None and r.dias_atraso is None
    assert r.nueva_fecha_entrega is None and r.nueva_hora_entrega is None
    assert r.estado_certificado == EstadoCertificado.DESCONOCIDO


@pytest.mark.parametrize("texto, esperado", [
    ("el acero del piso 6 viene atrasado 3 días", 3),
    ("la acerera avisa dos días de atraso para el fierro del sexto piso", 2),
    ("hormigón piso 6 con un día de demora", 1),
])
def test_atraso_en_dias(texto, esperado):
    r = reporte(texto)
    assert r.categoria == Categoria.ATRASO_DESPACHO
    assert r.piso == 6 and r.dias_atraso == esperado


def test_atraso_de_cero_dias_se_pregunta_y_no_cae():
    """Antes «atrasado 0 días» levantaba ValidationError (dias_atraso > 0) y el chat respondía 500."""
    r = reporte("el hormigón del piso 6 viene atrasado 0 días")
    assert r.dias_atraso is None and r.piso == 6
    assert any("no indica un atraso" in a for a in r.ambiguedades)


def test_cantidad_vaga_no_se_convierte_en_numero():
    r = reporte("el hormigón del piso 6 viene con un par de días de atraso")
    assert r.categoria == Categoria.ATRASO_DESPACHO and r.dias_atraso is None


@pytest.mark.parametrize("texto, fecha", [
    ("no llegó el acero del piso 6, llega mañana", date(2027, 2, 14)),
    ("el hormigón del piso 6 llega pasado mañana", date(2027, 2, 15)),
    ("el acero del piso 6 llega el jueves", date(2027, 2, 18)),
    ("el acero del piso 6 llega el 16", date(2027, 2, 16)),
    ("el acero del piso 6 llega el 2", date(2027, 3, 2)),
    ("el acero del piso 6 llega el 3 de marzo", date(2027, 3, 3)),
    ("la acerera reprogramó el despacho del piso 6 para el 20", date(2027, 2, 20)),
])
def test_nueva_fecha_relativa_a_hoy(texto, fecha):
    assert reporte(texto).nueva_fecha_entrega == fecha


def test_mañana_como_parte_del_dia_no_es_fecha():
    r = reporte("el hormigón del piso 6 llega a las 11 de la mañana")
    assert r.nueva_fecha_entrega is None
    assert r.nueva_hora_entrega == time(11, 0)


def test_hora_ambigua_no_se_elige():
    r = reporte("no llegó el hormigón del piso 6, llega a eso de las 3")
    assert r.nueva_hora_entrega is None and r.hora_programada is None
    r = reporte("no llegó el hormigón del piso 6, llega a eso de las 3 de la tarde")
    assert r.nueva_hora_entrega == time(15, 0) and r.hora_programada is None


@pytest.mark.parametrize("texto, categoria, certificado", [
    ("rechazaron el ensayo del acero del piso 6", Categoria.ENSAYO_RECHAZADO, EstadoCertificado.RECHAZADO),
    ("el laboratorio dice que la muestra del fierro piso 6 salió mala", Categoria.ENSAYO_RECHAZADO,
     EstadoCertificado.RECHAZADO),
    ("llegó el acero del piso 6 pero falta el certificado", Categoria.CERTIFICADO_PENDIENTE,
     EstadoCertificado.PENDIENTE),
    ("ya tenemos el certificado del acero del piso 6", Categoria.CERTIFICADO_EMITIDO,
     EstadoCertificado.EMITIDO),
    ("llegó el acero del piso 7", Categoria.LLEGADA, EstadoCertificado.DESCONOCIDO),
    ("confirmaron la reposición del acero del piso 6 para el 16", Categoria.REPOSICION_CONFIRMADA,
     EstadoCertificado.DESCONOCIDO),
])
def test_categorias_de_materiales(texto, categoria, certificado):
    r = reporte(texto)
    assert r.categoria == categoria and r.estado_certificado == certificado
    assert r.material == TipoMaterial.acero


def test_reposicion_con_fecha():
    r = reporte("confirmaron la reposición del acero del piso 6 para el 16")
    assert r.nueva_fecha_entrega == date(2027, 2, 16) and r.piso == 6


def test_datos_contradictorios_no_se_eligen():
    r = reporte("no llegó el hormigón del piso 6 ni el del piso 7")
    assert r.piso is None
    assert any("6" in a and "7" in a for a in r.ambiguedades)
    r = reporte("no llegó ni el acero ni el hormigón del piso 6")
    assert r.material is None and r.piso == 6


def test_mensaje_no_reconocido():
    r = reporte("buenos días, todo normal en la obra")
    assert r.categoria == Categoria.DESCONOCIDA
    assert r.material is None and r.piso is None and r.fragmentos == {}


def test_modelo_rechaza_datos_sin_respaldo_en_el_texto():
    base = dict(reporte_id="M-2", texto_original="no llegó el hormigón", reportado_por="jefe_obra",
                fecha_referencia=HOY)
    ReporteTerreno(**base, material="hormigon", fragmentos={"material": "hormigón"})
    with pytest.raises(ValidationError, match="respaldo"):
        ReporteTerreno(**base, material="hormigon", piso=6, fragmentos={"material": "hormigon"})
    with pytest.raises(ValidationError, match="no aparece"):
        ReporteTerreno(**base, piso=6, fragmentos={"piso": "piso 6"})
    with pytest.raises(ValidationError):
        ReporteTerreno(**base, campo_extra=1)


def test_extractor_cumple_el_protocolo():
    class ExtractorFijo:
        nombre = "fijo"

        def extraer(self, mensaje, hoy):
            return ExtractorReglas().extraer(mensaje, hoy).model_copy(update={"extractor": self.nombre})

    m = MensajeTerreno(mensaje_id="M-3", remitente="jefe_obra", texto="llegó el acero del piso 6")
    assert extraer(m, HOY, ExtractorFijo()).extractor == "fijo"


@pytest.mark.parametrize("texto", ["El hormigón viene atrasado 2 días. Piso: 6",
                                   "El hormigón viene atrasado 2 días. Piso: el sexto"])
def test_respuesta_rotulada_a_la_pregunta_de_piso(texto):
    r = reporte(texto)
    assert r.piso == 6 and r.dias_atraso == 2 and r.material == TipoMaterial.hormigon


def test_respuesta_rotulada_de_nueva_entrega():
    assert reporte("El hormigón del piso 6 viene atrasado. Nueva entrega: el 16").nueva_fecha_entrega == date(2027, 2, 16)


# ---- Equipos y clima ------------------------------------------------------------------------
LUNES = date(2027, 3, 1)  # primer día de la obra


@pytest.mark.parametrize("texto, categoria, recurso, fenomeno, inicio, fin, duracion", [
    ("La grúa está parada hasta mañana", Categoria.EQUIPO_DETENIDO, "grua", None, LUNES, date(2027, 3, 2), None),
    ("Se cayó la grúa", Categoria.EQUIPO_DETENIDO, "grua", None, LUNES, None, None),
    ("La grúa no funciona por 2 días", Categoria.EQUIPO_DETENIDO, "grua", None, LUNES, None, 2),
    ("Llueve", Categoria.CLIMA, None, Fenomeno.lluvia, LUNES, None, None),
    ("Hay mucho viento, no se puede usar la grúa", Categoria.CLIMA, "grua", Fenomeno.viento, LUNES, None, None),
    # Un pronóstico para un día es la ventana de ese día.
    ("Mañana se pronostica lluvia", Categoria.CLIMA, None, Fenomeno.lluvia, date(2027, 3, 2), date(2027, 3, 3), None),
])
def test_frases_de_equipos_y_clima(texto, categoria, recurso, fenomeno, inicio, fin, duracion):
    r = reporte(texto, LUNES)
    assert r.categoria == categoria
    assert (r.recurso, r.fenomeno, r.inicio, r.fin, r.duracion_dias) == (recurso, fenomeno, inicio, fin, duracion)
    assert r.material is None and r.piso is None and r.dias_atraso is None
    for campo in ("recurso", "fenomeno", "inicio", "fin", "duracion_dias"):
        assert (getattr(r, campo) is not None) == (campo in r.fragmentos)  # todo dato con su trozo del texto


def test_lo_que_no_se_dice_de_la_grua_queda_vacio():
    r = reporte("Se cayó la grúa", LUNES)
    assert r.fin is None and r.duracion_dias is None  # no dice hasta cuándo: se pregunta
    assert reporte("La grúa está mala", LUNES).categoria == Categoria.EQUIPO_DETENIDO
    assert reporte("La grúa está trabajando bien", LUNES).categoria == Categoria.DESCONOCIDA  # no es detención


def test_respuesta_rotulada_de_hasta_cuando():
    r = reporte("Se cayó la grúa. Hasta: el jueves", LUNES)
    assert (r.inicio, r.fin) == (LUNES, date(2027, 3, 4)) and r.fragmentos["fin"] == "hasta: el jueves"
    assert reporte("Llueve. Hasta: por 2 días", LUNES).duracion_dias == 2


def test_el_material_tiene_prioridad_sobre_el_clima():
    r = reporte("Llueve y el hormigón del piso 6 viene atrasado 2 días", LUNES)
    assert r.categoria == Categoria.ATRASO_DESPACHO and r.fenomeno is None
