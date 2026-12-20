"""Nombres amigables para la demo: una sola traducción de los códigos internos a lenguaje de obra.

Solo capa de presentación. Los ids (lotes, partidas, alternativas), los endpoints, el XML de MS Project
y el motor siguen usando los códigos; ``api.py`` y el router de gerencia traducen los textos al responder.

| Código                      | Nombre completo                       | Corto (chat)          |
|-----------------------------|---------------------------------------|-----------------------|
| ``HO-P6``                   | Hormigón de muros, piso 6             | Hormigón muros P6     |
| ``HL-P2``                   | Hormigón de losa, piso 2              | Hormigón losa P2      |
| ``AC-P6``                   | Acero, piso 6                         | Acero P6              |
| ``P07-LOS2-hormigon_losa``  | Hormigón de losa, piso 7, sector 2    | Hormigón losa P7-S2   |
| ``hormigon_muros_piso_6``   | Hormigón de muros, piso 6             | Hormigón muros P6     |

El código queda a la vista: con ``codigo=True`` el texto trae «Nombre (CÓDIGO)» (los paneles lo muestran
en chico) y ``glosario`` devuelve nombre → código para el texto corto del chat, que lo muestra al pasar
el mouse.
"""
from __future__ import annotations

import re
from typing import Any, Optional

LIMITE_CHAT = 600  # caracteres del texto del chat: si el texto con nombres completos lo supera, se abrevia

_LOTES = {"HO": ("Hormigón de muros", "Hormigón muros"), "HL": ("Hormigón de losa", "Hormigón losa"),
          "AC": ("Acero", "Acero")}
_TIPOS = {  # tipo de partida del motor → (completo, corto)
    "hormigon_muros": ("Hormigón de muros", "Hormigón muros"), "hormigon_losa": ("Hormigón de losa", "Hormigón losa"),
    "moldaje_muros": ("Moldaje de muros", "Moldaje muros"), "moldaje_losa": ("Moldaje de losa", "Moldaje losa"),
    "enfierradura_muros": ("Enfierradura de muros", "Enfierradura muros"),
    "enfierradura_losa": ("Enfierradura de losa", "Enfierradura losa"),
    "descimbre_muros": ("Descimbre de muros", "Descimbre muros"), "descimbre_losa": ("Descimbre de losa", "Descimbre losa"),
    "curado": ("Curado", "Curado"),
}
_ALTERNATIVAS = {  # etiqueta del motor → nombre claro (con tildes)
    "Mantener orden vigente (pasivo)": "Mantener el programa actual",
    "Cambio a proveedor de hormigon B": "Cambio a proveedor de hormigón B",
    "Hormigon de alta resistencia inicial": "Hormigón de alta resistencia inicial",
    "Turno extendido (L-V +2 h, sab 08-13)": "Turno extendido (lunes a viernes +2 h, sábado de 8 a 13 h)",
}

_LOTE = r"\b(HO|HL|AC)-P(\d+)\b"
_PARTIDA = r"\bP(\d{2})-(MUR|LOS)(\d+)-([a-z_]+)\b"
_PARTIDA_LOTE = r"\b([a-z]+_(?:muros|losa))_piso_(\d+)\b"  # nombre de partida en abastecimiento
_MENOR = r"Menor perturbacion \(plazo <= optimo \+ (\d+(?:[.,]\d+)?) h\)"
_TODO = re.compile("|".join(f"(?P<{n}>{p})" for n, p in
                            [("lote", _LOTE), ("partida", _PARTIDA), ("plote", _PARTIDA_LOTE), ("menor", _MENOR)]))
_PISO_Y_LOTE = re.compile(r"piso \d+ \(((?:HO|HL|AC)-P\d+), ")
_ETIQUETAS = re.compile("|".join(re.escape(k) for k in sorted(_ALTERNATIVAS, key=len, reverse=True)))
CODIGO_EN_TEXTO = r"(?:(?:HO|HL|AC)-P\d+|P\d{2}-(?:MUR|LOS)\d+-[a-z_]+|[a-z]+_(?:muros|losa)_piso_\d+)"  # para los HTML


def _lote(m: re.Match, corto: bool) -> Optional[str]:
    m = re.fullmatch(_LOTE, m.group("lote"))
    base = _LOTES[m.group(1)][1 if corto else 0]
    return f"{base} P{m.group(2)}" if corto else f"{base}, piso {m.group(2)}"


def _partida(m: re.Match, corto: bool) -> Optional[str]:
    m = re.fullmatch(_PARTIDA, m.group("partida"))
    tipo = _TIPOS.get(m.group(4))
    if tipo is None:
        return None
    piso, sector = int(m.group(1)), int(m.group(3))
    return f"{tipo[1]} P{piso}-S{sector}" if corto else f"{tipo[0]}, piso {piso}, sector {sector}"


def _partida_lote(m: re.Match, corto: bool) -> Optional[str]:
    m = re.fullmatch(_PARTIDA_LOTE, m.group("plote"))
    tipo = _TIPOS.get(m.group(1))
    if tipo is None:
        return None
    return f"{tipo[1]} P{m.group(2)}" if corto else f"{tipo[0]}, piso {m.group(2)}"


def nombre(codigo: str, *, corto: bool = False) -> str:
    """Nombre de un lote o de una partida; un código que no reconoce vuelve igual."""
    m = _TODO.fullmatch(codigo or "")
    if m is None:
        return codigo
    return _traducir(m, corto) or codigo


def _traducir(m: re.Match, corto: bool) -> Optional[str]:
    if m.group("lote"):
        return _lote(m, corto)
    if m.group("partida"):
        return _partida(m, corto)
    if m.group("plote"):
        return _partida_lote(m, corto)
    return None


def _dias_sobre(horas: str) -> str:
    """Holgura de «Menor perturbación» en días: 24 → «1 día», 72 → «3 días», 36 → «1,5 días»."""
    d = round(float(horas.replace(",", ".")) / 24, 1)
    texto = f"{d:g}".replace(".", ",")
    return f"{texto} {'día' if d == 1 else 'días'}"


def nombre_alternativa(etiqueta: str) -> str:
    """«Mantener orden vigente (pasivo)» → «Mantener el programa actual». Lo que no conoce vuelve igual."""
    return humanizar(etiqueta)


def humanizar(texto: str, *, corto: bool = False, codigo: bool = False,
              glosario: Optional[dict[str, str]] = None) -> str:
    """Reemplaza los códigos que aparecen dentro de un texto. Se aplica una sola vez, al responder.

    ``corto``: nombres abreviados (chat). ``codigo``: deja el código al lado, «Nombre (HO-P6)» (paneles).
    ``glosario``: si se pasa, se llena con nombre mostrado → código.
    """
    if not texto:
        return texto

    def cambiar(m: re.Match) -> str:
        if m.group("menor"):
            horas = re.fullmatch(_MENOR, m.group("menor")).group(1)
            return f"Mínimos cambios (hasta {_dias_sobre(horas)} más que el óptimo)"
        amigable = _traducir(m, corto)
        if amigable is None:
            return m.group(0)
        if glosario is not None:
            glosario[amigable] = m.group(0)
        return f"{amigable} ({m.group(0)})" if codigo else amigable

    # «piso 1 (HO-P1, entrega 8 mar)»: el nombre ya dice el piso, no se repite.
    texto = _PISO_Y_LOTE.sub(r"\1 (", texto)
    texto = _TODO.sub(cambiar, texto)
    return _ETIQUETAS.sub(lambda m: _ALTERNATIVAS[m.group(0)], texto)


def texto_chat(texto: str) -> tuple[str, dict[str, str]]:
    """Texto del chat con nombres completos; si pasa de ``LIMITE_CHAT`` caracteres, con los abreviados.

    Devuelve además el glosario (nombre mostrado → código) para mostrar el código al pasar el mouse.
    """
    glosario: dict[str, str] = {}
    completo = humanizar(texto, glosario=glosario)
    if len(completo) <= LIMITE_CHAT:
        return completo, glosario
    glosario = {}
    return humanizar(texto, corto=True, glosario=glosario), glosario


# Campos que son ids o códigos: se dejan como están. A cada uno le corresponde ``<campo>_nombre``.
_ID_CON_NOMBRE = ("lote", "lote_id", "partida")
_IDS = {"id", "alternativa_id", "propuesta_id", "mensaje_id", "referencia", "huella", "alternativa", "tipo",
        "estado", "fuente", "agente", "nivel", "semaforo"}


def presentar(datos: Any, *, codigo: bool = True) -> Any:
    """Traduce los textos de un dict o lista (``model_dump``): ids intactos, ``*_nombre`` completos.

    Los campos ``lote``, ``lote_id`` y ``partida`` conservan su código; si el modelo trae el campo
    ``<campo>_nombre``, se llena con el nombre completo. El resto de los textos se humaniza con el código
    al lado. Una sola pasada: no se vuelve a aplicar sobre un resultado.
    """
    if isinstance(datos, dict):
        salida = {}
        for k, v in datos.items():
            if k in _ID_CON_NOMBRE or k in _IDS:
                salida[k] = v
            else:
                salida[k] = presentar(v, codigo=codigo)
        for k in _ID_CON_NOMBRE:
            if f"{k}_nombre" in salida and isinstance(datos.get(k), str):
                salida[f"{k}_nombre"] = nombre(datos[k])
        return salida
    if isinstance(datos, list):
        return [presentar(v, codigo=codigo) for v in datos]
    if isinstance(datos, str):
        return humanizar(datos, codigo=codigo)
    return datos



_TEXTOS_COMPLETOS = ("resumen", "interpretado", "nota_calculo")


def presentar_chat(datos: dict) -> dict:
    """Respuesta del chat: solo ``texto`` (y lo que va dentro de él: preguntas y descartadas) se abrevia
    si el texto con nombres completos pasa de 600 caracteres. ``resumen``, ``interpretado`` y
    ``nota_calculo`` van siempre con nombres completos, sin código: la gerencia usa el resumen como
    causa y no debe depender del largo del texto del chat. ``codigos`` lleva el código de cada nombre
    mostrado (para el mouse). El resto (diagnóstico, vetos…) va con nombres completos y el código al lado.
    """
    salida = presentar(datos)
    texto, glosario = texto_chat(datos["texto"])
    corto = len(humanizar(datos["texto"])) > LIMITE_CHAT
    salida["texto"] = texto
    for campo in _TEXTOS_COMPLETOS:
        if isinstance(datos.get(campo), str):
            salida[campo] = humanizar(datos[campo], glosario=glosario)
    for campo in ("preguntas", "descartadas"):  # van dentro del texto: mismo criterio que él
        salida[campo] = [humanizar(t, corto=corto) for t in datos.get(campo, [])]
    salida["codigos"] = glosario
    if datos.get("lote_id"):
        salida["lote_nombre"] = nombre(datos["lote_id"])
    return salida
