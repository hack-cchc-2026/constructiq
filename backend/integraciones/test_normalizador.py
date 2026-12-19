"""Normalizador sobre el escenario "alertas" de Alexis (13 feb 2027).

En ese escenario, el aviso de la planta del 13 mueve la entrega de HO-P6 del 17 al 19 y deja
2 días de impacto (README de abastecimiento). Aquí el mismo aviso llega por el canal de terreno.
"""
from datetime import date, timedelta

import pytest

from backend.abastecimiento.caso import servicio_base
from backend.abastecimiento.logistica import informe, simular
from backend.abastecimiento.modelos import (AtrasoDespacho, EnsayoRechazado, ReposicionConfirmada,
                                            TipoMaterial)
from .normalizador import EstadoNormalizacion as E
from .normalizador import Normalizador, Resultado, procesar
from .reporte import MensajeTerreno, extraer


def alertas_sin_aviso_ho_p6():
    """simular("alertas") sin el atraso de HO-P6, que aquí lo informa el jefe de obra."""
    svc = servicio_base()
    dia = svc.lote("AC-P6").fecha_necesaria

    def registrar(novedad):
        svc.avanzar_hasta(novedad.fecha)
        svc.registrar(novedad)

    registrar(EnsayoRechazado(lote_id="AC-P6", fecha=dia - timedelta(days=2)))
    registrar(AtrasoDespacho(lote_id="AC-P7", fecha=dia, dias=3))
    return svc


def mensaje(texto, mid="WA-0001"):
    return MensajeTerreno(mensaje_id=mid, remitente="jefe_obra", texto=texto)


def normalizar(svc, texto):
    return procesar(mensaje(texto), svc)[1]


@pytest.fixture
def svc():
    s = alertas_sin_aviso_ho_p6()
    assert s.hoy == date(2027, 2, 13)
    assert s.lote("HO-P6").fecha_entrega == date(2027, 2, 17)
    return s


@pytest.mark.parametrize("texto", [
    "La planta avisa que el hormigón del piso 6 llega el 19",
    "El hormigón del piso 6 viene atrasado 2 días",
])
def test_demo_ho_p6_reproduce_los_dos_dias_de_alexis(svc, texto):
    r = normalizar(svc, texto)
    assert r.estado == E.listo and r.lote_id == "HO-P6"
    assert r.novedad == AtrasoDespacho(lote_id="HO-P6", fecha=date(2027, 2, 13), dias=2, nota=r.novedad.nota)
    assert "terreno:WA-0001" in r.evidencia
    assert "abastecimiento:HO-P6 entrega comprometida 2027-02-17" in r.evidencia

    eventos = svc.registrar(r.novedad)
    assert [(e.lote_id, e.dias_atraso) for e in eventos] == [("HO-P6", 2)]
    # Mismo estado e impacto que el escenario verificado por Alexis.
    alexis = simular("alertas")
    assert svc.lote("HO-P6").fecha_entrega == alexis.lote("HO-P6").fecha_entrega == date(2027, 2, 19)
    impacto = {t["lote"]: t["atraso"] for t in informe(svc)["tareas"]}
    assert impacto["HO-P6"] == {t["lote"]: t["atraso"] for t in informe(alexis)["tareas"]}["HO-P6"] == 2


def test_dias_se_calculan_contra_la_fecha_comprometida(svc):
    """"En 2 días" con el reloj en el 13 es el 15: antes del compromiso del 17, no es atraso."""
    r = normalizar(svc, "El hormigón del piso 6 llega en 2 días")
    assert r.estado == E.sin_cambios and r.novedad is None
    assert "15 feb" in r.resumen and "17 feb" in r.resumen


def test_no_llego_antes_de_la_fecha_comprometida_pregunta(svc):
    r = normalizar(svc, "No llegó el hormigón del piso 6, la planta dice que llega en 2 días")
    assert r.estado == E.falta_dato and r.lote_id == "HO-P6"
    assert "17 feb" in r.preguntas[0]


def test_reloj_desfasado_se_rechaza(svc):
    reporte = extraer(mensaje("El hormigón del piso 6 llega el 19"), date(2027, 2, 17))
    with pytest.raises(ValueError, match="reloj"):
        Normalizador(svc).normalizar(reporte)


def test_atraso_repetido_el_mismo_dia_pregunta_si_es_el_mismo():
    svc = simular("alertas")  # la planta ya informó hoy 2 días para HO-P6
    r = normalizar(svc, "El hormigón del piso 6 viene atrasado 2 días")
    assert r.estado == E.falta_dato and r.novedad is None
    assert "mismo atraso" in r.preguntas[0]
    # Con la fecha, se ve que es el mismo aviso: no hay nada nuevo que registrar.
    assert normalizar(svc, "El hormigón del piso 6 llega el 19").estado == E.sin_cambios


def test_falta_fecha_pregunta_por_la_nueva_entrega(svc):
    r = normalizar(svc, "El hormigón del piso 6 viene atrasado")
    assert r.estado == E.falta_dato
    assert "nueva fecha" in r.preguntas[0] and "HO-P6" in r.preguntas[0]


def test_dias_y_fecha_contradictorios(svc):
    r = normalizar(svc, "el hormigón del piso 6 viene atrasado 3 días, llega el 19")
    assert r.estado == E.falta_dato and "3 días" in r.preguntas[0]


def test_losa_no_tiene_lote_de_hormigon(svc):
    r = normalizar(svc, "No llegó el hormigón de la losa del 6")
    assert r.estado == E.falta_dato and "muros" in r.preguntas[0]


def test_sin_piso_consulta_abastecimiento_antes_de_preguntar(svc):
    r = normalizar(svc, "El hormigón viene atrasado 2 días")
    assert r.estado == E.falta_dato and "HO-P6" in r.preguntas[0]  # sugiere la próxima entrega
    svc.avanzar_hasta(date(2027, 2, 15))  # HO-P6 queda en tránsito: única entrega de hormigón
    r = normalizar(svc, "El hormigón viene atrasado 2 días")
    assert r.estado == E.listo and r.lote_id == "HO-P6" and r.novedad.dias == 2
    assert any("única entrega" in e for e in r.evidencia)


def test_sin_material_pregunta_cual(svc):
    r = normalizar(svc, "rechazaron el ensayo del piso 6")
    assert r.estado == E.falta_dato
    assert "AC-P6" in r.preguntas[0] and "HO-P6" in r.preguntas[0]


def test_piso_sin_lote(svc):
    r = normalizar(svc, "El hormigón del piso 40 viene atrasado 2 días")
    assert r.estado == E.falta_dato and "piso 40" in r.preguntas[0]


def test_mensaje_no_reconocido(svc):
    r = normalizar(svc, "buenos días, todo normal")
    assert r.estado == E.falta_dato and r.preguntas


def test_ensayo_de_un_lote_que_no_ha_llegado(svc):
    r = normalizar(svc, "rechazaron el ensayo del acero del piso 7")
    assert r.estado == E.falta_dato and "AC-P7" in r.preguntas[0]


def test_ensayo_ya_rechazado_no_se_repite(svc):
    assert normalizar(svc, "rechazaron el ensayo del acero del piso 6").estado == E.sin_cambios


def test_reposicion_ac_p6_coincide_con_escenario_reposicion(svc):
    r = normalizar(svc, "Confirmaron la reposición del acero del piso 6 para el 16")
    assert r.estado == E.listo
    assert isinstance(r.novedad, ReposicionConfirmada)
    alexis = simular("reposicion")
    assert r.novedad.nueva_fecha_entrega == alexis.lote("AC-P6").fecha_entrega == date(2027, 2, 16)


def test_hormigon_no_lleva_certificado(svc):
    svc.avanzar_hasta(date(2027, 2, 21))
    r = normalizar(svc, "falta el certificado del hormigón del piso 6")
    assert r.estado == E.falta_dato and "acero" in r.preguntas[0]


def test_resultado_se_serializa_para_la_api(svc):
    r = normalizar(svc, "El hormigón del piso 6 viene atrasado 2 días")
    copia = Resultado.model_validate_json(r.model_dump_json())
    assert copia == r and copia.novedad.tipo == "atraso_despacho"
    assert r.novedad.lote_id == "HO-P6" and svc.lote("HO-P6").material == TipoMaterial.hormigon


# ---- Segundo caso de demo: "No llegó el hormigón" (sin piso) -------------------------------
def test_no_llego_sin_piso_sin_entregas_en_transito_pregunta(svc):
    r = normalizar(svc, "No llegó el hormigón")
    assert r.estado == E.falta_dato and r.lote_id is None and r.novedad is None
    assert "¿De qué piso" in r.preguntas[0] and "HO-P6" in r.preguntas[0]


def test_no_llego_sin_piso_una_entrega_en_transito_la_usa(svc):
    svc.avanzar_hasta(date(2027, 2, 15))  # HO-P6 (17 feb) queda en tránsito
    r = normalizar(svc, "No llegó el hormigón")
    assert r.lote_id == "HO-P6" and any("única entrega" in e for e in r.evidencia)
    assert r.estado == E.falta_dato and "17 feb" in r.preguntas[0]  # aún no vence: no se inventa atraso


def test_no_llego_sin_piso_varias_entregas_en_transito_pregunta_cual(svc):
    svc.lote("HO-P7").fecha_entrega = date(2027, 2, 14)  # dos entregas de hormigón en tránsito
    svc.lote("HO-P6").fecha_entrega = date(2027, 2, 15)
    r = normalizar(svc, "No llegó el hormigón")
    assert r.estado == E.falta_dato and r.lote_id is None
    assert "HO-P6" in r.preguntas[0] and "HO-P7" in r.preguntas[0]


# ---- Equipos y clima: DisruptionEvent directo al motor ----------------------------------------
from datetime import datetime, time
from math import ceil

from constructiq.domain.models import DataStatus, EventType
from constructiq.planning.events import validate_event


@pytest.fixture(scope="module")
def proyecto():
    """Proyecto del caso base (2 pisos), sin resolver: basta para validar eventos."""
    from backend.abastecimiento.caso import cargar
    from constructiq.adapters.caso_base_adapter import build_from_caso_base
    caso = cargar()
    caso["demo"]["pisos_tipo"] = 2
    return build_from_caso_base(caso)[0]


def hora(proyecto, dia):
    """Horas del proyecto a las 00:00 de ``dia``, calculadas aparte de normalizador.py."""
    inicio = datetime.combine(dia, time.min, tzinfo=proyecto.start.tzinfo)
    return max(0, ceil((inicio - proyecto.start).total_seconds() / 3600))


def obra(proyecto):
    """Abastecimiento con el reloj en el inicio de la obra, como la sesión de la demo."""
    svc = servicio_base()
    svc.avanzar_hasta(proyecto.start.date())
    return svc


def evento(svc, proyecto, texto):
    return procesar(mensaje(texto), svc, proyecto=proyecto)[1]


def test_grua_parada_hasta_manana(proyecto):
    svc = obra(proyecto)
    r = evento(svc, proyecto, "La grúa está parada hasta mañana")
    assert r.estado == E.listo and r.novedad is None and r.lote_id is None
    ev = r.evento
    corte = max(proyecto.status_h, hora(proyecto, svc.hoy))
    assert ev.type == EventType.RESOURCE_UNAVAILABLE and ev.affected_ids == ["grua"]
    assert ev.magnitude == {"resource_id": "grua", "start_h": corte,
                            "end_h": hora(proyecto, svc.hoy + timedelta(days=1))}
    assert ev.effective_h == corte and ev.base_version == proyecto.version and ev.source == "terreno"
    assert ev.evidence == ["terreno:WA-0001"] and ev.id == "EV-WA-0001"
    assert validate_event(proyecto, ev).status == DataStatus.READY
    assert r.resumen.startswith("Grúa detenida desde hoy; vuelve a operar el ")


def test_grua_por_dos_dias(proyecto):
    svc = obra(proyecto)
    ev = evento(svc, proyecto, "La grúa no funciona por 2 días").evento
    assert ev.magnitude["end_h"] == hora(proyecto, svc.hoy + timedelta(days=2))


def test_pronostico_de_lluvia_detiene_el_hormigonado(proyecto):
    svc = obra(proyecto)
    r = evento(svc, proyecto, "Mañana se pronostica lluvia")
    ev = r.evento
    manana = svc.hoy + timedelta(days=1)
    assert ev.type == EventType.WEATHER and ev.magnitude == {
        "resource_ids": ["hor"], "start_h": hora(proyecto, manana),
        "end_h": hora(proyecto, manana + timedelta(days=1))}
    # El recurso expuesto es un criterio del equipo, no un dato del mensaje: queda en la evidencia.
    assert any(e.startswith("criterio:lluvia detiene hor") for e in r.evidencia)
    assert "se detiene el hormigonado" in r.resumen
    assert validate_event(proyecto, ev).status == DataStatus.READY


def test_viento_con_la_grua_nombrada(proyecto):
    svc = obra(proyecto)
    r = evento(svc, proyecto, "Hay mucho viento, no se puede usar la grúa hasta mañana")
    assert r.evento.type == EventType.WEATHER and r.evento.magnitude["resource_ids"] == ["grua"]
    assert not any(e.startswith("criterio:") for e in r.evidencia)  # lo dijo el mensaje


@pytest.mark.parametrize("texto, falta, pregunta", [
    ("Se cayó la grúa", "fin", "¿Hasta cuándo estará detenida la grúa?"),
    ("Llueve", "fin", "¿Hasta cuándo se espera la lluvia?"),
    ("Hay mucho viento, no se puede usar la grúa", "fin", "¿Hasta cuándo se espera el viento?"),
    ("La grúa estará parada hasta el viernes", "inicio", "¿Desde cuándo está detenida la grúa?"),
    ("La grúa está parada hasta mañana, por 3 días", "fin", "¿Cuál es el correcto?"),
])
def test_lo_que_no_dice_el_mensaje_se_pregunta(proyecto, texto, falta, pregunta):
    r = evento(obra(proyecto), proyecto, texto)
    assert r.estado == E.falta_dato and r.evento is None and r.falta == falta
    assert pregunta in r.preguntas[0]


def test_eventos_sin_proyecto_del_motor():
    with pytest.raises(ValueError, match="proyecto vigente del motor"):
        normalizar(servicio_base(), "Se cayó la grúa hasta mañana")


def test_detencion_antes_de_que_parta_la_obra_no_cambia_nada(proyecto):
    svc = servicio_base()  # el reloj de abastecimiento parte antes que la obra
    assert svc.hoy < proyecto.start.date()
    r = evento(svc, proyecto, "La grúa está parada hasta mañana")
    assert r.estado == E.sin_cambios and r.evento is None and "no lo cambia" in r.resumen
