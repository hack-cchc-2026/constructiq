"""Reporte de terreno: lo que dice el mensaje del jefe de obra, y nada más.

Flujo: MensajeTerreno (texto tal como llega) -> Extractor -> ReporteTerreno.

El reporte es el formato del canal, distinto del DisruptionEvent del motor: el normalizador
traduce entre ambos. Cubre materiales (lote, atraso, llegada, certificado) y, desde ahora, equipos
y clima: la grúa detenida y la lluvia o el viento, con el día en que parte y el día en que termina. Aquí no se consulta ninguna fuente ni se completa nada. Lo que el
mensaje no dice queda en None, y cada dato extraído guarda en ``fragmentos`` el trozo del
texto del que salió. El modelo rechaza un dato sin fragmento, o con un fragmento que no
aparece en el texto: así un extractor (de reglas o con LLM) no puede inventar valores.

Para sumar un extractor con LLM, implementar el protocolo ``Extractor``. Puede usar
``ReporteTerreno.model_json_schema()`` como esquema de salida y debe devolver el modelo
validado. Si el LLM falla, conviene volver a ``ExtractorReglas`` para que la demo no
dependa de la red.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta
from enum import Enum
from typing import Literal, Optional, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.abastecimiento.modelos import TipoMaterial


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MensajeTerreno(_Base):
    """Mensaje tal como llega desde el chat. ``mensaje_id`` se procesa una sola vez."""
    mensaje_id: str = Field(min_length=1)
    remitente: str = Field(min_length=1)
    texto: str  # El canal devuelve ayuda también para texto vacío.
    recibido_en: Optional[datetime] = None
    audio_ref: Optional[str] = None


class Categoria(str, Enum):
    ENTREGA_NO_RECIBIDA = "ENTREGA_NO_RECIBIDA"
    ATRASO_DESPACHO = "ATRASO_DESPACHO"
    LLEGADA = "LLEGADA"
    ENSAYO_RECHAZADO = "ENSAYO_RECHAZADO"
    CERTIFICADO_PENDIENTE = "CERTIFICADO_PENDIENTE"
    CERTIFICADO_EMITIDO = "CERTIFICADO_EMITIDO"
    REPOSICION_CONFIRMADA = "REPOSICION_CONFIRMADA"
    NUEVA_FECHA_ENTREGA = "NUEVA_FECHA_ENTREGA"  # "llega el 19", sin decir que es atraso
    EQUIPO_DETENIDO = "EQUIPO_DETENIDO"  # la grúa no funciona: RESOURCE_UNAVAILABLE en el motor
    CLIMA = "CLIMA"  # lluvia o viento: WEATHER en el motor
    DESCONOCIDA = "DESCONOCIDA"


# Categorías que no son de material: van al motor como DisruptionEvent, sin pasar por abastecimiento.
CATEGORIAS_EVENTO = (Categoria.EQUIPO_DETENIDO, Categoria.CLIMA)


class Elemento(str, Enum):
    muros = "muros"
    losa = "losa"
    vigas = "vigas"
    escalera = "escalera"


class Fenomeno(str, Enum):
    lluvia = "lluvia"
    viento = "viento"


class EstadoCertificado(str, Enum):
    DESCONOCIDO = "DESCONOCIDO"
    PENDIENTE = "PENDIENTE"
    EMITIDO = "EMITIDO"
    RECHAZADO = "RECHAZADO"


# Datos que salen del texto y por eso exigen un fragmento que los respalde.
CAMPOS_EXTRAIDOS = ("material", "piso", "elemento", "sector", "hora_programada",
                    "dias_atraso", "nueva_fecha_entrega", "nueva_hora_entrega",
                    "recurso", "fenomeno", "inicio", "fin", "duracion_dias")


class ReporteTerreno(_Base):
    reporte_id: str
    categoria: Categoria = Categoria.DESCONOCIDA
    material: Optional[TipoMaterial] = None
    piso: Optional[int] = Field(default=None, ge=1)
    elemento: Optional[Elemento] = None
    sector: Optional[str] = None
    hora_programada: Optional[time] = None
    dias_atraso: Optional[int] = Field(default=None, gt=0)
    nueva_fecha_entrega: Optional[date] = None
    nueva_hora_entrega: Optional[time] = None
    estado_certificado: EstadoCertificado = EstadoCertificado.DESCONOCIDO
    # Equipos y clima. ``fin`` es el día en que se vuelve a trabajar ("hasta mañana": mañana).
    recurso: Optional[Literal["grua"]] = None
    fenomeno: Optional[Fenomeno] = None
    inicio: Optional[date] = Field(None, description="Día en que parte la detención")
    fin: Optional[date] = Field(None, description="Día en que se vuelve a trabajar")
    duracion_dias: Optional[int] = Field(None, gt=0, description="«por 2 días», sin fecha de término")
    texto_original: str
    turnos_anteriores: tuple[str, ...] = ()
    audio_ref: Optional[str] = None
    reportado_por: str
    recibido_en: Optional[datetime] = None
    fecha_referencia: date = Field(description="Día usado para resolver 'mañana' o 'el jueves'")
    fragmentos: dict[str, str] = Field(default_factory=dict,
                                       description="Trozo del texto (normalizado) de cada dato")
    ambiguedades: list[str] = Field(default_factory=list,
                                    description="Lo que el mensaje dice de forma contradictoria")
    extractor: str = ""
    evento_no_conectado: Optional[str] = Field(
        None, description="Imprevisto que el extractor reconoce pero el canal aún no reprograma")
    descartes_llm: list[str] = Field(default_factory=list,
                                     description="Datos del LLM descartados por no estar respaldados en el texto")

    @model_validator(mode="after")
    def _respaldado_por_el_texto(self):
        textos = [normalizar(t) for t in (*self.turnos_anteriores, self.texto_original)]
        for campo in CAMPOS_EXTRAIDOS:
            if getattr(self, campo) is not None and campo not in self.fragmentos:
                raise ValueError(f"{campo} no tiene respaldo en el texto")
        for campo, trozo in self.fragmentos.items():
            if not normalizar(trozo) or not any(normalizar(trozo) in t for t in textos):
                raise ValueError(f"el fragmento de {campo} no aparece en el texto: {trozo!r}")
        return self


class Extractor(Protocol):
    nombre: str

    def extraer(self, mensaje: MensajeTerreno, hoy: date) -> ReporteTerreno:
        """``hoy``: fecha de referencia (reloj de abastecimiento) para fechas relativas."""
        ...


def normalizar(texto: str) -> str:
    """Minúsculas, sin tildes ni eñes y con espacios simples."""
    s = unicodedata.normalize("NFKD", texto.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip()


# --------------------------------------------------------------------- vocabulario
NUMEROS = {"un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5,
           "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12,
           "trece": 13, "catorce": 14, "quince": 15, "veinte": 20}
ORDINALES = {"primer": 1, "primero": 1, "segundo": 2, "tercer": 3, "tercero": 3, "cuarto": 4,
             "quinto": 5, "sexto": 6, "septimo": 7, "setimo": 7, "octavo": 8, "noveno": 9,
             "decimo": 10, "undecimo": 11, "duodecimo": 12}
DIAS_SEMANA = {"lunes": 0, "martes": 1, "miercoles": 2, "jueves": 3, "viernes": 4,
               "sabado": 5, "domingo": 6}
MESES = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7,
         "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11,
         "diciembre": 12}

_NUM = r"(\d{1,2}|" + "|".join(sorted(NUMEROS, key=len, reverse=True)) + r")"
# Semanas con cantidad explícita: «una semana» = 7 días. «la próxima semana» no es una cantidad.
_SEM = r"(una|un|dos|tres|cuatro|\d)\s+semanas?"
_ORD = r"(" + "|".join(sorted(ORDINALES, key=len, reverse=True)) + r")"
_MES = r"(" + "|".join(MESES) + r")"

MATERIALES = [
    (TipoMaterial.hormigon, r"\b(hormigon\w*|concreto|mixer\w*)\b"),
    (TipoMaterial.acero, r"\b(acero|fierros?|enfierradura|barras)\b"),
]
ELEMENTOS = [
    (Elemento.muros, r"\bmuros?\b"),
    (Elemento.losa, r"\blosas?\b"),
    (Elemento.vigas, r"\bvigas?\b"),
    (Elemento.escalera, r"\bescaleras?\b"),
]
PISOS = [
    r"\bpiso:?\s+(?:el\s+|del\s+)?(?:(?:numero|nro\.?|n[o°]?\.?)\s*)?" + _NUM + r"\b",
    r"\bpiso:?\s+(?:el\s+|del\s+)?" + _ORD + r"\b",
    r"\b(\d{1,2})\s*(?:°|o|er|ro|do|to|vo|no|mo)?\s+piso\b",
    r"\b" + _ORD + r"\s+piso\b",
    r"\b(?:losas?|muros?|vigas?|nivel)\s+(?:del?\s+)?(?:piso\s+)?(\d{1,2})\b(?!\s*(?:de\s+" + _MES + r"|[:.]\d))",
    r"\b(?:hormigon|acero|fierros?)\s+del\s+(\d{1,2})\b(?!\s*(?:de\s+" + _MES + r"|[:.]\d))",
]
# El orden importa: lo más específico primero ("no llegó" antes que "llegó").
CATEGORIAS = [
    (Categoria.ENSAYO_RECHAZADO,
     r"\b(rechaz\w*|no paso|fallo|mal[oa])\b.{0,30}\b(ensayo|prueba|laboratorio|muestra)|"
     r"\b(ensayo|prueba|laboratorio|muestra)\b.{0,30}\b(rechaz\w*|no paso|fallo|mal[oa])\b"),
    (Categoria.REPOSICION_CONFIRMADA,
     r"\b(reposicion|reemplazo|repongan|reponen)\b"),
    (Categoria.CERTIFICADO_PENDIENTE,
     r"\b(falta|sin|no (?:ha )?(?:llegado|llega|llego)|no tiene|esperando)\s+(?:el\s+|los\s+)?certificados?\b|"
     r"\bcertificados?\b.{0,20}\b(pendiente|atrasad\w*|demor\w*|no (?:ha )?llega\w*)"),
    (Categoria.CERTIFICADO_EMITIDO,
     r"\b(llego|llegaron|emitieron|tenemos|ya esta|ya estan|ya tenemos|recibimos)\s+(?:el\s+|los\s+)?certificados?\b|"
     r"\bcertificados?\s+(ok|listo|emitido|aprobado|liberado)\b"),
    (Categoria.ENTREGA_NO_RECIBIDA,
     r"\b(no (?:ha |han )?(?:llegado|llego|llegaron|vino|vinieron|aparecio|aparece|llega|llegan)|"
     r"(?:todavia|aun) no (?:llega|llegan|viene)|sigue sin llegar)\b"),
    (Categoria.ATRASO_DESPACHO, r"\b(atras\w*|demor\w*|retras\w*)\b"),
    (Categoria.LLEGADA,
     r"\b(llego|llegaron|recibimos|descargamos|ya esta en obra|ya llego|ya llegaron)\b"),
]
# Equipos y clima. Van después de los de material: "llueve y el hormigón viene atrasado" es material.
GRUA = r"\b(?:torre\s+)?grua(?:\s+torre)?\b"
DETENCION = (r"\b(parad[ao]s?|detenid[ao]s?|no funciona\w*|no anda\w*|no opera\w*|no se puede usar|"
             r"se cayo|cayo|fall[oa]\w*|averiad[ao]s?|en panne|fuera de servicio|mala)\b")
FENOMENOS = [
    (Fenomeno.lluvia, r"\b(llueve|lloviendo|lluvias?|llovera|va a llover|precipitaciones?)\b"),
    (Fenomeno.viento, r"\b(viento\w*|ventarron\w*|rachas?)\b"),
]
# Lo que el mensaje dice sobre el presente: la detención parte hoy.
AHORA = (r"\b(esta|estan|sigue|siguen|se cayo|cayo|no funciona|no anda|no opera|no se puede|"
         r"llueve|esta lloviendo|hay|hace)\b")
PRONOSTICO = r"\b(pronostic\w*|anuncia\w*|va a llover|llovera|se espera\w*|viene)\b"
_DIA = (r"(pasado manana|manana|hoy|(?:el\s+)?(?:" + "|".join(DIAS_SEMANA) + r")|"
        r"el\s+\d{1,2}(?:\s+de\s+" + _MES + r")?)")

# Verbos de llegada futura: la fecha o la hora que viene después es la nueva entrega.
ANCLA_ENTREGA = (r"\b(nueva entrega:?|llega|llegan|llegaria|llegarian|llegara|llegaran|viene|vienen|vendria|"
                 r"entregan|entregaran|entregarian|despachan|despacharan|reprogram\w*|"
                 r"queda para|quedo para|confirmaron para|confirmo para|para el)\b")


# Números que nunca son fecha: «piso 6», «piso número 6», «sector 2», «número 3».
NO_FECHA = r"\b(?:pisos?|sector(?:es)?|numero|nro\.?|nivel|torre|depto|departamento)\s*:?\s*(?:el\s+|del\s+)?(?:numero\s+)?\d{1,3}\b"


def _tapar(texto: str, *trozos: str) -> str:
    """El texto con los números que no son fecha tapados (misma longitud, para no mover posiciones)."""
    t = re.sub(NO_FECHA, lambda m: "#" * len(m.group(0)), texto)
    for p in PISOS:
        t = re.sub(p, lambda m: "#" * len(m.group(0)), t)
    for trozo in trozos:
        if trozo:
            t = t.replace(trozo, "#" * len(trozo))
    return t


def _valor(token: str) -> Optional[int]:
    if token.isdigit():
        return int(token)
    return NUMEROS.get(token, ORDINALES.get(token))


def _unico(texto: str, patrones, nombre: str, ambiguedades: list[str]):
    """Busca con todos los patrones. Si el texto da dos valores distintos, no elige: None."""
    hallados: dict = {}
    for valor, patron in patrones:
        for m in re.finditer(patron, texto):
            v = valor if valor is not None else _valor(next(g for g in m.groups() if g))
            if v is not None:
                hallados.setdefault(v, m.group(0))
    if len(hallados) > 1:
        legibles = [getattr(v, "value", v) for v in hallados]
        ambiguedades.append(f"{nombre}: el mensaje menciona {', '.join(map(str, legibles))}")
        return None, None
    if hallados:
        return next(iter(hallados.items()))
    return None, None


def _hora(m: re.Match, h_grupo: int, min_grupo: int, calificador: Optional[str]) -> Optional[time]:
    h, minutos = int(m.group(h_grupo)), int(m.group(min_grupo) or 0)
    if h > 23 or minutos > 59:
        return None
    if calificador in ("tarde", "noche") and h < 12:
        h += 12
    elif calificador is None and 1 <= h <= 6:
        return None  # "a las 3" sin "de la tarde" es ambiguo: no se elige
    return time(h, minutos)


_HORA = r"las\s+(\d{1,2})(?:[:.](\d{2}))?(?:\s*(?:hrs?\.?|horas))?(?:\s+de la (manana|tarde|noche))?"


def _fecha(ventana: str, hoy: date, max_inicio: Optional[int] = None) -> tuple[Optional[date], Optional[str]]:
    """Fecha de entrega dicha en el texto, resuelta contra ``hoy``.

    ``max_inicio``: la fecha debe empezar dentro de esos caracteres, pero se lee completa. Cortar el
    texto a una longitud fija partía «el 13 de agosto» en «el 1» y el chat afirmaba una fecha falsa.
    Una fecha con mes explícito («13 de agosto») gana sobre las relativas.
    """
    patrones = [
        (r"\b(?:el\s+)?(\d{1,2})\s+de\s+" + _MES + r"\b", lambda m: _dia_del_mes(hoy, int(m.group(1)), m.group(2))),
        (r"\bpasado manana\b", lambda m: hoy + timedelta(days=2)),
        (r"(?<!la )\bmanana\b", lambda m: hoy + timedelta(days=1)),
        (r"\b(?:hoy|esta tarde)\b", lambda m: hoy),
        (r"\ben\s+" + _NUM + r"\s+dias?\b", lambda m: hoy + timedelta(days=_valor(m.group(1)))),
        (r"\ben\s+" + _SEM + r"\b", lambda m: hoy + timedelta(days=7 * _valor(m.group(1)))),
        (r"\b(?:el\s+)?(" + "|".join(DIAS_SEMANA) + r")\b", lambda m: _proximo(hoy, DIAS_SEMANA[m.group(1)])),
        (r"\b(?:el\s+)(\d{1,2})(?:\s+de\s+" + _MES + r")?\b(?!\s*(?:[:.]\d|hrs?|horas|dias?))",
         lambda m: _dia_del_mes(hoy, int(m.group(1)), m.group(2))),
    ]
    for patron, resolver in patrones:
        m = next((m for m in re.finditer(patron, ventana)
                  if max_inicio is None or m.start() <= max_inicio), None)
        if m:
            try:
                return resolver(m), m.group(0)
            except ValueError:  # "el 31" en un mes de 30 días
                return None, None
    return None, None


def _proximo(hoy: date, dia_semana: int) -> date:
    return hoy + timedelta(days=(dia_semana - hoy.weekday() - 1) % 7 + 1)


def _dia_del_mes(hoy: date, dia: int, mes: Optional[str]) -> date:
    if mes:
        f = date(hoy.year, MESES[mes], dia)
        return f if f >= hoy else date(hoy.year + 1, MESES[mes], dia)
    f = date(hoy.year, hoy.month, dia)
    if f >= hoy:
        return f
    return date(hoy.year + (hoy.month == 12), hoy.month % 12 + 1, dia)


def _evento(t: str, hoy: date, datos: dict, frag: dict, t_fechas: Optional[str] = None) -> Optional[Categoria]:
    """Equipos y clima: categoría, recurso, fenómeno, inicio, fin y duración. Solo lo que se dice.

    ``t_fechas``: el texto con los números de piso o sector tapados, donde se buscan las fechas.
    """
    t_fechas = t if t_fechas is None else t_fechas
    fenomeno = next(((f, m) for f, patron in FENOMENOS if (m := re.search(patron, t))), None)
    grua = re.search(GRUA, t)
    detencion = re.search(DETENCION, t)
    if fenomeno:
        categoria = Categoria.CLIMA
        datos["fenomeno"], frag["fenomeno"] = fenomeno[0], fenomeno[1].group(0)
    elif grua and detencion:
        categoria = Categoria.EQUIPO_DETENIDO
    else:
        return None
    if grua:
        datos["recurso"], frag["recurso"] = "grua", grua.group(0)

    # Fin: "hasta mañana", "hasta el jueves" (el día en que se vuelve a trabajar).
    m = re.search(r"\bhasta:?\s+" + _DIA + r"\b", t_fechas)
    if m and (f := _fecha(m.group(0), hoy)[0]) is not None:
        datos["fin"], frag["fin"] = f, m.group(0)
    m = re.search(r"\b(?:por|durante|unos|como)\s+" + _NUM + r"\s+dias?\b", t)
    if m and _valor(m.group(1)):
        datos["duracion_dias"], frag["duracion_dias"] = _valor(m.group(1)), m.group(0)
    elif (m := re.search(r"\b(?:por|durante|como)\s+" + _SEM + r"\b", t)) and _valor(m.group(1)):
        datos["duracion_dias"], frag["duracion_dias"] = 7 * _valor(m.group(1)), m.group(0)

    # Dos días de la semana como rango: «lunes y martes», «del lunes al miércoles». Cuenta ambos días.
    semana = "|".join(DIAS_SEMANA)
    m = re.search(r"\b(?:el\s+|del\s+|los\s+dias\s+)?(" + semana + r")\s+(?:y|al|hasta el)\s+(?:el\s+)?("
                  + semana + r")\b", t_fechas)
    if m and "fin" not in datos and "duracion_dias" not in datos:
        f1 = _proximo(hoy, DIAS_SEMANA[m.group(1)])
        f2 = f1 + timedelta(days=(DIAS_SEMANA[m.group(2)] - DIAS_SEMANA[m.group(1)]) % 7)
        datos["inicio"], frag["inicio"] = f1, m.group(0)
        datos["fin"], frag["fin"] = f2 + timedelta(days=1), m.group(0)
        return categoria

    # Inicio: un día dicho fuera de "hasta" ("mañana se pronostica lluvia", "desde el lunes"),
    # o el presente ("está parada", "se cayó", "llueve"), que es hoy.
    sin_hasta = re.sub(r"\bhasta:?\s+" + _DIA + r"\b", " ", t_fechas)
    m = re.search(r"(?:\bdesde\s+)?\b" + _DIA + r"\b", sin_hasta)
    if m and (f := _fecha(m.group(0), hoy)[0]) is not None:
        datos["inicio"], frag["inicio"] = f, m.group(0)
        # Un pronóstico para un día dado ("mañana se pronostica lluvia") es la ventana de ese día.
        if (categoria == Categoria.CLIMA and re.search(PRONOSTICO, t)
                and "fin" not in datos and "duracion_dias" not in datos):
            datos["fin"], frag["fin"] = f + timedelta(days=1), m.group(0)
    elif (m := re.search(AHORA, t)) and not re.search(PRONOSTICO, t):
        datos["inicio"], frag["inicio"] = hoy, m.group(0)
    return categoria


class ExtractorReglas:
    """Extracción con expresiones regulares para las frases típicas de materiales, equipos y clima.

    No usa red. Lo que no reconoce queda en None (o DESCONOCIDA / DESCONOCIDO).
    """
    nombre = "reglas-v1"

    def extraer(self, mensaje: MensajeTerreno, hoy: date) -> ReporteTerreno:
        t = normalizar(mensaje.texto)
        frag: dict[str, str] = {}
        amb: list[str] = []
        datos: dict = {}

        categoria = Categoria.DESCONOCIDA
        for cat, patron in CATEGORIAS:
            if re.search(patron, t):
                categoria = cat
                break

        for campo, patrones in (("material", MATERIALES), ("elemento", ELEMENTOS),
                                ("piso", [(None, p) for p in PISOS])):
            valor, trozo = _unico(t, patrones, campo, amb)
            if campo == "piso" and valor == 0:
                amb.append("El piso debe ser mayor que cero.")
            elif valor is not None:
                datos[campo], frag[campo] = valor, trozo

        m = re.search(r"\bsector\s+(\d{1,2}|[a-c])\b", t)
        if m:
            datos["sector"], frag["sector"] = m.group(1), m.group(0)

        m = re.search(r"(?<!eso )\b(?:de|para)\s+" + _HORA, t)
        if m and (h := _hora(m, 1, 2, m.group(3))):
            datos["hora_programada"], frag["hora_programada"] = h, m.group(0)

        # «N días más» es atraso sobre lo comprometido; «en N días más» es una fecha desde hoy.
        m = (re.search(r"\b(?:atras\w*|demor\w*|retras\w*)\s+(?:de\s+|en\s+|unos\s+|como\s+)?"
                       + _NUM + r"\s+dias?\b", t)
             or re.search(r"(?<!en )\b" + _NUM + r"\s+dias?\s+(?:de\s+)?(?:atraso|demora|retraso|tarde|mas)\b", t))
        semanas = None if m else (
            re.search(r"\b(?:atras\w*|demor\w*|retras\w*)\s+(?:de\s+|en\s+|como\s+)?" + _SEM + r"\b", t)
            or re.search(r"(?<!en )\b" + _SEM + r"\s+(?:de\s+)?(?:atraso|demora|retraso|tarde|mas)\b", t))
        if semanas:
            datos["dias_atraso"], frag["dias_atraso"] = 7 * _valor(semanas.group(1)), semanas.group(0)
        if m:
            dias = _valor(m.group(1))
            if dias:
                datos["dias_atraso"], frag["dias_atraso"] = dias, m.group(0)
            else:  # «atrasado 0 días» no es un atraso: se pregunta, no se inventa uno ni se cae
                amb.append(f"«{m.group(0)}» no indica un atraso; ¿cuántos días se atrasa o ya llegó?")

        # «atrasado en 5 días» ya es el atraso: no se vuelve a leer como «llega en 5 días».
        t_fechas = _tapar(t, frag.get("dias_atraso"))
        candidatas = []
        for ancla in re.finditer(ANCLA_ENTREGA, t_fechas):
            ventana = t_fechas[ancla.start():ancla.end() + 40]
            desde = t_fechas[ancla.start():]
            f, trozo = _fecha(desde, hoy, max_inicio=ancla.end() - ancla.start() + 40)
            if f is not None:
                candidatas.append((f, trozo))
            if "nueva_hora_entrega" not in datos:
                m = re.search(r"\b(?:a|como a|tipo|a eso de)\s+" + _HORA, ventana)
                if m and (h := _hora(m, 1, 2, m.group(3))):
                    datos["nueva_hora_entrega"], frag["nueva_hora_entrega"] = h, m.group(0)
        if candidatas:  # la fecha con mes explícito gana; si no, la primera dicha
            con_mes = [c for c in candidatas if re.search(r"\bde\s+" + _MES + r"\b", c[1])]
            datos["nueva_fecha_entrega"], frag["nueva_fecha_entrega"] = (con_mes or candidatas)[0]

        if categoria == Categoria.DESCONOCIDA and "nueva_fecha_entrega" in datos:
            categoria = Categoria.NUEVA_FECHA_ENTREGA
        if categoria == Categoria.DESCONOCIDA and "dias_atraso" in datos:  # «7 días más»: días de atraso dichos
            categoria = Categoria.ATRASO_DESPACHO

        if categoria == Categoria.DESCONOCIDA and "material" not in datos:
            categoria = _evento(t, hoy, datos, frag, _tapar(t)) or categoria

        certificado = {Categoria.ENSAYO_RECHAZADO: EstadoCertificado.RECHAZADO,
                       Categoria.CERTIFICADO_PENDIENTE: EstadoCertificado.PENDIENTE,
                       Categoria.CERTIFICADO_EMITIDO: EstadoCertificado.EMITIDO}

        return ReporteTerreno(
            reporte_id=mensaje.mensaje_id, categoria=categoria,
            estado_certificado=certificado.get(categoria, EstadoCertificado.DESCONOCIDO),
            texto_original=mensaje.texto, audio_ref=mensaje.audio_ref,
            reportado_por=mensaje.remitente, recibido_en=mensaje.recibido_en,
            fecha_referencia=hoy, fragmentos=frag, ambiguedades=amb,
            extractor=self.nombre, **datos)


def extraer(mensaje: MensajeTerreno, hoy: date, extractor: Optional[Extractor] = None) -> ReporteTerreno:
    return (extractor or ExtractorReglas()).extraer(mensaje, hoy)
