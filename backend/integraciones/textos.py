"""Textos del chat para la demo: costo de cada opción, párrafo del ahorro y días del Gantt.

Solo capa de presentación. Los montos salen de lo que ya calculan el motor (prima adicional de cada
alternativa) y abastecimiento (``EscenarioAhorro``: costo diario evitable y ahorro en gastos
generales); aquí solo se suman y se redactan. El desglose va en el panel «Ver análisis del agente».

| Caso                         | Texto de la opción                     |
|------------------------------|----------------------------------------|
| Con atraso                   | «≈ $6,0 M por atraso» (+ «$X extra»)   |
| Con atraso, sin costo diario | «costo del atraso sin dato»            |
| Sin atraso                   | «$0 extra» o «$X extra»                |
| Prima desconocida            | «costo extra sin dato» (nunca «$0»)    |
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional

MEDIO_DIA_H = 12


def clp(monto: int) -> str:
    """$1.250.000"""
    return "$" + f"{monto:,}".replace(",", ".")


def numero(valor, decimales: int = 0) -> str:
    """Formato chileno: 42.453,25; sin decimales sobrantes (50, no 50,0000)."""
    d = Decimal(str(valor)).quantize(Decimal(1).scaleb(-decimales), rounding=ROUND_HALF_UP)
    entero, _, frac = f"{d:,.{decimales}f}".partition(".")
    frac = frac.rstrip("0")
    return entero.replace(",", ".") + ("," + frac if frac else "")


def millones(monto: int) -> str:
    """$6,0 M (un decimal)."""
    m = (Decimal(monto) / 1_000_000).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"${m} M".replace(".", ",")


def monto_corto(monto: int) -> str:
    """Millones con un decimal desde $1 M; bajo eso, el monto completo ($800.000)."""
    return millones(monto) if abs(monto) >= 1_000_000 else clp(monto)


def costo_atraso(atraso_h: float, diario: Optional[Decimal]) -> Optional[int]:
    """Días de atraso × costo diario evitable, en pesos enteros. ``None`` si no hay costo diario."""
    if diario is None:
        return None
    return int((Decimal(diario) * Decimal(str(max(0, atraso_h))) / 24).to_integral_value(rounding=ROUND_HALF_UP))


def costo_opcion(prima_clp: Optional[int], atraso_h: float, diario: Optional[Decimal]) -> tuple[Optional[int], str]:
    """(costo del atraso, texto) de una opción: costo total = prima adicional + costo del atraso.

    ``prima_clp`` None: prima desconocida (sin cotizar o sin tarifa); nunca se muestra como «$0».
    Una opción con atraso siempre muestra su costo del atraso, o que falta el dato: nunca solo «$0».
    """
    extra = "costo extra sin dato" if prima_clp is None else f"{monto_corto(prima_clp)} extra"
    if atraso_h <= 0:
        return 0, extra
    atraso = costo_atraso(atraso_h, diario)
    texto = "costo del atraso sin dato" if atraso is None else f"≈ {millones(atraso)} por atraso"
    return atraso, texto + (f" + {extra}" if prima_clp != 0 else "")


def cambios_opcion(cambios: Optional[int], pasivo: bool) -> Optional[str]:
    """«222 partidas se atrasan» al mantener el programa; «9 cambios» en las demás."""
    if cambios is None:
        return None
    if pasivo:
        return "1 partida se atrasa" if cambios == 1 else f"{cambios} partidas se atrasan"
    return "1 cambio" if cambios == 1 else f"{cambios} cambios"


def parrafo_ahorro(estimacion: dict) -> str:
    """«Recuperar los 7 días ahorra unos $6,0 M en gastos generales (supuesto: 50 % evitables).»

    ``estimacion``: la de ``EscenarioAhorro.estimar`` (con ``Integracion.estimacion_vigente``). Si
    trae un costo diario configurado, el supuesto es ese monto; si la opción atrasa más que mantener
    el programa, lo dice como sobrecosto. El detalle en UF queda en el panel de análisis.
    """
    horas = estimacion["horas_evitadas"]
    pesos = abs(estimacion["ahorro_bruto_clp_historico"])
    parametros = estimacion["parametros"]
    diario = parametros.get("costo_diario_clp")
    supuesto = (f"{clp(diario)} diarios" if diario is not None
                else f"{numero(parametros['evitable_pct'], 4)} % evitables")
    duracion = _duracion(abs(horas))
    if horas < 0:
        texto = f"La opción atrasa {duracion} más: suma unos {millones(pesos)} en gastos generales"
    else:
        texto = f"Recuperar {'el' if duracion == '1 día' else 'los'} {duracion} ahorra unos {millones(pesos)} en gastos generales"
    nota = f"{texto} (supuesto: {supuesto})."
    if estimacion.get("provisional"):
        nota += " Estimación provisional."
    return nota


def con_resumen_chat(estimacion: Optional[dict]) -> Optional[dict]:
    """La estimación de abastecimiento con ``resumen_chat`` (``parrafo_ahorro``) y ``detalle_chat``
    (``detalle_ahorro``, el detalle en UF) agregados. Chat y gerencia usan esta misma función, así entregan
    el mismo objeto; ``resumen`` (el texto de abastecimiento) se conserva."""
    if estimacion is None:
        return None
    return dict(estimacion, resumen_chat=parrafo_ahorro(estimacion), detalle_chat=detalle_ahorro(estimacion))


def detalle_ahorro(estimacion: dict) -> str:
    """El detalle en UF, en lenguaje simple: «Detalle: 7 días × 38,52 UF por día = 269,67 UF, unos $6.017.190
    al valor de la UF del contrato ($22.313,43). Supuesto: se evita el 50 % de los gastos generales.»"""
    horas = estimacion["horas_evitadas"]
    parametros = estimacion["parametros"]
    uf = numero(str(estimacion["ahorro_bruto_uf"]).lstrip("-"), 2)
    diario_uf = numero(estimacion["diario_evitable_uf"], 2)
    valor_uf = (f"al valor de la UF configurado (${numero(parametros['uf_base_clp'], 2)})"
                if parametros.get("uf_configurada") else
                f"al valor de la UF del contrato (${numero(parametros['uf_base_clp'], 2)})")
    if parametros.get("costo_diario_clp") is not None:
        supuesto = f"cada día de atraso cuesta {clp(parametros['costo_diario_clp'])} (dato del equipo)"
    else:
        supuesto = f"se evita el {numero(parametros['evitable_pct'], 4)} % de los gastos generales"
    concepto = "Detalle del sobrecosto" if horas < 0 else "Detalle"
    texto = (f"{concepto}: {_duracion(abs(horas))} × {diario_uf} UF por día = {uf} UF, unos "
             f"{clp(abs(estimacion['ahorro_bruto_clp_historico']))} {valor_uf}. Supuesto: {supuesto}.")
    if estimacion.get("provisional"):
        # Los motivos de abastecimiento son internos (horas, ids, campos): en pantalla va una frase simple.
        texto += " Estimación provisional: quedan entregas o cotizaciones por confirmar."
    return texto.strip()


def _duracion(horas: float) -> str:
    """Siempre en días: 168 h → «7 días», 36 h → «1,5 días»; nunca en horas."""
    d = round(horas / 24, 1)
    texto = f"{d:g}".replace(".", ",")
    return f"{texto} {'día' if d == 1 else 'días'}"


# ---------------------------------------------------------------------- Gantt
def dias_enteros(horas: float) -> int:
    """Días redondeados (medio día sube): 12 h → 1, 36 h → 2."""
    return int((Decimal(str(abs(horas))) / 24).to_integral_value(rounding=ROUND_HALF_UP))


def etiqueta_dias(horas: float) -> str:
    """«+4 d», «−2 d»; menos de medio día, «<1 d». Nunca horas ni decimales."""
    if not horas:
        return ""
    if abs(horas) < MEDIO_DIA_H:
        return "<1 d"
    return f"{'+' if horas > 0 else '−'}{dias_enteros(horas)} d"


def termino_texto(horas: float) -> str:
    """Resumen del término en el encabezado del Gantt: «sin cambios», «+7 días», «−1 día», «<1 día»."""
    if not horas:
        return "sin cambios"
    if abs(horas) < MEDIO_DIA_H:
        return "<1 día"
    d = dias_enteros(horas)
    return f"{'+' if horas > 0 else '−'}{d} {'día' if d == 1 else 'días'}"


# «24 h», «24.0 h», «1,5 h», «1.500 h», «36h»; no toca ids como «A3h» ni la palabra «horas».
_HORAS = re.compile(r"(?<![\w.,])(\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?) ?h\b")


def _a_numero(texto: str) -> float:
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", texto):     # formato chileno: 1.500 o 1.500,5
        texto = texto.replace(".", "")
    return float(texto.replace(",", "."))


def dias_de_horas(horas: float) -> str:
    """Una duración en días redondeados: 24 h → «1 día», 60 h → «3 días»; bajo medio día, «<1 día»."""
    if not horas:
        return "0 días"
    if abs(horas) < MEDIO_DIA_H:
        return "<1 día"
    d = dias_enteros(horas)
    return f"{d} {'día' if d == 1 else 'días'}"


def horas_en_dias(valor: Any, conservar: frozenset = frozenset()) -> Any:
    """Pasa a días cualquier «N h» de un texto, o de todos los textos de un dict o lista (las claves
    no se tocan, y tampoco lo que cuelga de las claves en ``conservar``). La gerencia lo aplica a todo
    lo que muestra: ninguna duración llega en horas, aunque venga redactada por otro módulo (p. ej. el
    borrador de abastecimiento)."""
    if isinstance(valor, str):
        return _HORAS.sub(lambda m: dias_de_horas(_a_numero(m.group(1))), valor)
    if isinstance(valor, dict):
        return {k: v if k in conservar else horas_en_dias(v, conservar) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [horas_en_dias(v, conservar) for v in valor]
    return valor
