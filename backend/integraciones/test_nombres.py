"""Traducción de códigos a nombres amigables (solo presentación)."""
import pytest

from .nombres import LIMITE_CHAT, humanizar, nombre, presentar, presentar_chat, texto_chat


@pytest.mark.parametrize("codigo,completo,corto", [
    ("HO-P6", "Hormigón de muros, piso 6", "Hormigón muros P6"),
    ("HL-P2", "Hormigón de losa, piso 2", "Hormigón losa P2"),
    ("AC-P6", "Acero, piso 6", "Acero P6"),
    ("P07-LOS2-hormigon_losa", "Hormigón de losa, piso 7, sector 2", "Hormigón losa P7-S2"),
    ("P02-MUR1-hormigon_muros", "Hormigón de muros, piso 2, sector 1", "Hormigón muros P2-S1"),
    ("P03-MUR5-moldaje_muros", "Moldaje de muros, piso 3, sector 5", "Moldaje muros P3-S5"),
    ("P03-LOS1-moldaje_losa", "Moldaje de losa, piso 3, sector 1", "Moldaje losa P3-S1"),
    ("P12-MUR4-enfierradura_muros", "Enfierradura de muros, piso 12, sector 4", "Enfierradura muros P12-S4"),
    ("P02-LOS3-enfierradura_losa", "Enfierradura de losa, piso 2, sector 3", "Enfierradura losa P2-S3"),
    ("P05-MUR2-descimbre_muros", "Descimbre de muros, piso 5, sector 2", "Descimbre muros P5-S2"),
    ("hormigon_losa_piso_4", "Hormigón de losa, piso 4", "Hormigón losa P4"),
])
def test_nombres_de_lotes_y_partidas(codigo, completo, corto):
    assert nombre(codigo) == completo
    assert nombre(codigo, corto=True) == corto


def test_lo_que_no_reconoce_vuelve_igual():
    for x in ("SIM-BOD-DEMO", "A1", "P07-LOS2-algo_raro", "HO-6", ""):
        assert nombre(x) == x
        assert humanizar(x) == x


def test_alternativas_con_tildes_y_claras():
    assert humanizar("Mantener orden vigente (pasivo)") == "Mantener el programa actual"
    assert humanizar("Reprogramación verificada") == "Reprogramación verificada"
    assert humanizar("Menor perturbacion (plazo <= optimo + 24 h)") == "Mínimos cambios (hasta 1 día más que el óptimo)"
    assert humanizar("Menor perturbacion (plazo <= optimo + 72 h)") == "Mínimos cambios (hasta 3 días más que el óptimo)"
    assert humanizar("Menor perturbacion (plazo <= optimo + 36 h)") == "Mínimos cambios (hasta 1,5 días más que el óptimo)"
    # Una sola pasada: el nombre amigable no se vuelve a traducir.
    assert humanizar(humanizar("Menor perturbacion (plazo <= optimo + 72 h)")) == \
        "Mínimos cambios (hasta 3 días más que el óptimo)"
    assert humanizar("Hormigon de alta resistencia inicial") == "Hormigón de alta resistencia inicial"
    assert humanizar("Adelantar despacho del lote HL-P2") == "Adelantar despacho del lote Hormigón de losa, piso 2"


def test_humanizar_dentro_de_un_texto_con_codigo_y_glosario():
    texto = "HO-P6: entrega del 6 ago pasa al 11 ago. Partida P07-LOS2-hormigon_losa."
    assert humanizar(texto) == ("Hormigón de muros, piso 6: entrega del 6 ago pasa al 11 ago. "
                                "Partida Hormigón de losa, piso 7, sector 2.")
    glosario = {}
    assert humanizar(texto, codigo=True, glosario=glosario).startswith("Hormigón de muros, piso 6 (HO-P6): entrega")
    assert glosario == {"Hormigón de muros, piso 6": "HO-P6",
                        "Hormigón de losa, piso 7, sector 2": "P07-LOS2-hormigon_losa"}


def test_no_repite_el_piso_en_la_lista_de_entregas():
    raw = "Las próximas entregas son: piso 1 (HO-P1, entrega 8 mar), piso 2 (HL-P2, entrega 2 abr)."
    assert humanizar(raw) == ("Las próximas entregas son: Hormigón de muros, piso 1 (entrega 8 mar), "
                              "Hormigón de losa, piso 2 (entrega 2 abr).")
    assert "Hormigón muros P1 (entrega 8 mar)" in humanizar(raw, corto=True)


def test_texto_del_chat_se_abrevia_si_pasa_el_limite():
    corto = "Atraso en HO-P6 y AC-P6."
    texto, glosario = texto_chat(corto)
    assert texto == "Atraso en Hormigón de muros, piso 6 y Acero, piso 6." and glosario["Acero, piso 6"] == "AC-P6"
    largo = "HO-P6 " + "relleno " * 70 + "P07-LOS2-hormigon_losa"
    assert len(humanizar(largo)) > LIMITE_CHAT
    texto, glosario = texto_chat(largo)
    assert texto.startswith("Hormigón muros P6 ") and texto.endswith("Hormigón losa P7-S2")
    assert glosario == {"Hormigón muros P6": "HO-P6", "Hormigón losa P7-S2": "P07-LOS2-hormigon_losa"}


def test_presentar_deja_los_ids_y_llena_los_nombres():
    datos = {"id": "A0", "lote": "HO-P6", "lote_nombre": None, "partida": "P07-LOS2-hormigon_losa",
             "partida_nombre": None, "propuesta_id": "PR-1",
             "nombre": "Mantener orden vigente (pasivo)", "detalle": "HO-P6 llega tarde",
             "lista": ["AC-P6", {"texto": "HL-P2"}], "dias": 3}
    salida = presentar(datos)
    assert (salida["id"], salida["lote"], salida["partida"], salida["propuesta_id"]) == \
           ("A0", "HO-P6", "P07-LOS2-hormigon_losa", "PR-1")
    assert salida["lote_nombre"] == "Hormigón de muros, piso 6"
    assert salida["partida_nombre"] == "Hormigón de losa, piso 7, sector 2"
    assert salida["nombre"] == "Mantener el programa actual"
    assert salida["detalle"] == "Hormigón de muros, piso 6 (HO-P6) llega tarde"
    assert salida["lista"] == ["Acero, piso 6 (AC-P6)", {"texto": "Hormigón de losa, piso 2 (HL-P2)"}]
    assert salida["dias"] == 3
    assert datos["lote_nombre"] is None  # no modifica la entrada


def test_presentar_chat_mantiene_lote_id_y_entrega_glosario():
    datos = {"estado": "propuesta", "mensaje_id": "M1", "propuesta_id": "PR-1", "lote_id": "HO-P6",
             "resumen": "HO-P6: entrega del 6 ago pasa al 11 ago.", "texto": "HO-P6: entrega del 6 ago pasa al 11 ago.\n"
             "1) Mantener orden vigente (pasivo): 7 días", "preguntas": ["¿De qué piso? (HO-P1)"], "descartadas": []}
    salida = presentar_chat(datos)
    assert salida["lote_id"] == "HO-P6" and salida["lote_nombre"] == "Hormigón de muros, piso 6"
    assert salida["texto"].startswith("Hormigón de muros, piso 6: entrega")
    assert "Mantener el programa actual" in salida["texto"] and "HO-P6" not in salida["texto"]
    assert salida["codigos"] == {"Hormigón de muros, piso 6": "HO-P6"}
    assert salida["preguntas"] == ["¿De qué piso? (Hormigón de muros, piso 1)"]


def test_presentar_chat_abrevia_solo_el_texto_y_no_el_resumen():
    """El resumen es la causa que muestra la gerencia: no depende del largo del texto del chat."""
    resumen = "HO-P1: entrega del 8 mar pasa al 28 mar (20 días de atraso)."
    texto = resumen + "\n" + "relleno " * 80 + "P07-LOS2-hormigon_losa"
    assert len(humanizar(texto)) > LIMITE_CHAT
    salida = presentar_chat({"estado": "propuesta", "lote_id": "HO-P1", "resumen": resumen, "texto": texto,
                             "preguntas": [], "descartadas": []})
    assert salida["texto"].startswith("Hormigón muros P1: entrega")
    assert salida["resumen"] == "Hormigón de muros, piso 1: entrega del 8 mar pasa al 28 mar (20 días de atraso)."
    assert salida["codigos"]["Hormigón muros P1"] == "HO-P1"
    assert salida["codigos"]["Hormigón de muros, piso 1"] == "HO-P1"
