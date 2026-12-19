"""Filtro de entrada del canal de terreno. No registra hechos ni ejecuta el motor."""
import re

from .reporte import DIAS_SEMANA, MESES, NUMEROS, ORDINALES, normalizar

LIMITE = 1000
AYUDA = ("Puedo registrar imprevistos de materiales, grúa, lluvia o viento. "
         "Por ejemplo, «El hormigón del piso 2 se atrasa 5 días» o «La grúa no funciona por 2 días».")
FUERA = "No identifiqué un reporte de obra. No registré cambios."
NUM = r"(?:[1-9]\d?|" + "|".join(NUMEROS) + ")"
DIA = (r"(?:hoy|manana|pasado manana|(?:el )?(?:" + "|".join(DIAS_SEMANA)
       + r")|el \d{1,2}(?: de (?:" + "|".join(MESES) + r"))?)")
RESPUESTAS = {
    "piso": r"(?:(?:es )?(?:el )?piso[: ]+)?(?:el )?(?:" + NUM + "|" + "|".join(ORDINALES) + r")(?:°? piso)?",
    "material": r"(?:el )?(?:acero|fierros?|hormigon|concreto|enfierradura)",
    "inicio": r"(?:desde )?" + DIA,
    "fin": r"(?:(?:hasta )?" + DIA + r"|(?:por|durante) " + NUM + r" dias?)",
    "fecha": r"(?:(?:llega |para )?" + DIA + r"|(?:llega )?en " + NUM + r" dias?)",
}


def responde(texto, falta):
    return falta in RESPUESTAS and bool(re.fullmatch(RESPUESTAS[falta], normalizar(texto).rstrip(".!")))


def advertencia(texto):
    """Ante consultas, contradicciones o falta de contexto se pide un reporte explícito."""
    if len(texto) > LIMITE:
        return f"El mensaje supera los {LIMITE} caracteres. Envía un imprevisto por vez."
    t = normalizar(texto)
    if not t or not any(c.isalpha() for c in t):
        return FUERA
    if re.search(r"\b(?:ayer|anoche|ya se reparo|en funcionamiento|se normalizo|ya paso|"
                 r"no (?:tenemos|tienen|tengo) (?:el |los )?certificados?)\b", t):
        return "Necesito el estado actual confirmado. No registré cambios."
    if ("?" in t or "¿" in t or re.search(
            r"^(?:si |y si |que (?:pasa|pasaria)|cuando |como (?![$\d])|cuanto |dime |simula|imagina|supong|ejemplo)"
            r"|\b(?:quizas|tal vez|podria|puede que|en caso de|no se si|es posible que|a lo mejor)\b", t)):
        return "Parece una consulta o un supuesto. No registré cambios. Confirma solo hechos o pronósticos de obra."
    if re.search(r"\b(?:no (?:se |ha |esta |esta la |hay |habra |va a |se ha |se espera |hubo |fue |"
                 r"es |viene |tiene |tenemos |esta en )?(?:atras\w*|retras\w*|demor\w*|fall\w*|parad\w*|"
                 r"detenid\w*|lluv\w*|llov\w*|lluev\w*|viento\w*|averiad\w*|recibimos|emitieron|pronostic\w*)|"
                 r"sin (?:lluvia|viento|atrasos?|retrasos?|fallas?)|falsa alarma|no registres|no es cierto|"
                 r"no es verdad|no confirmad\w*|ya (?:funciona|opera)|se soluciono|se cancelo)\b", t):
        return "El mensaje niega el incidente o indica que cambió. No registré cambios."
    if (len(re.findall(r"\b" + NUM + r" dias?\b", t)) > 1
            or re.search(r"\b(?:piso|nivel) (?:0+\b|\d{3,}|-\d|\d+[.,]\d|\d+ (?:y|o|al) \d)"
                         r"|(?:[-−]\s*|\d+[.,])\d+ dias?\b|\b(?:0+|\d{3,}) dias?\b"
                         r"|\b\d+ (?:o|a|y) \d+ dias?\b", t)):
        return "Revisa el piso y la duración. Indica un único valor positivo por dato. No registré cambios."
    if (re.search(r"\b(?:lluvia|llueve|lloviendo)\b", t) and re.search(r"\b(?:viento|rachas)\b", t)
            or re.search(r"\b(?:grua|lluvia|viento)\b", t) and re.search(
                r"\b(?:acero|hormigon|fierro|concreto)\b", t) and re.search(r"\b(?:y|ademas|tambien)\b", t)):
        return "Veo varios posibles incidentes. Envía un reporte por vez. No registré cambios."
    if re.search(r"\b(?:juego|videojuego|pelicula|cancion|chiste|pizza|(?:mi |el )correo|paquete|auto|coche|"
                 r"lluvia de (?:ideas|estrellas)|mi casa|futbol|vacaciones|paraguas|playa|partido|"
                 r"cumpleanos|taxi|bus|vuelo|comida)\b", t):
        return FUERA
    return None
