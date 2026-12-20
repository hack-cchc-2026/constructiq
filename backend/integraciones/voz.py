"""Voz del canal de terreno: notas de voz con texto en vivo y respuesta hablada.

Voz a texto. El audio solo se transcribe: no se procesa como reporte. El chat muestra la
transcripción, el jefe de obra la corrige si hace falta y la envía como un mensaje normal
(``POST /terreno/mensaje``). Así cada dato del reporte sigue saliendo de un texto que el jefe de obra
vio, y un error del reconocimiento («piso nos» por «piso dos») no se convierte en una novedad sin que
nadie lo note.

- Final: Whisper large-v3-turbo con faster-whisper (MIT, local, el audio no sale del servidor). En
  un CPU de 4 núcleos con int8: ~2,1 GB de RAM y ~5,5 s por nota de 4 a 7 s. Whisper procesa siempre
  una ventana de 30 s: una nota corta cuesta casi lo mismo que una de 20 s. Con GPU, menos de 1 s.
- Parcial (mientras se mantiene el botón): Whisper small, ~1,3 a 2 s por actualización en ese CPU
  y ~1 GB de RAM. Es solo una vista previa: el texto que queda es el del modelo final.

Texto a voz. Kokoro-82M en ONNX (modelo Apache 2.0, kokoro-onnx MIT; para el español usa
phonemizer y espeak-ng, que son GPL-3). Voz ef_dora con pronunciación latinoamericana (es-419).
~600 MB de RAM, carga en 0,6 s y genera una frase de 3,5 s en ~1,2 s. El chat la pide frase por
frase: la primera suena mientras se generan las siguientes.

Variables de entorno (todas opcionales):
    CONSTRUCTIQ_VOZ_MODELO          large-v3-turbo (o small, large-v3, o una carpeta local del modelo)
    CONSTRUCTIQ_VOZ_MODELO_PARCIAL  small; vacío desactiva el texto en vivo
    CONSTRUCTIQ_VOZ_DISPOSITIVO     auto | cpu | cuda          (auto usa la GPU si la hay y, si CUDA falla
                                                               al cargar o transcribir, vuelve a la CPU)
    CONSTRUCTIQ_VOZ_COMPUTO         int8 en CPU, float16 en GPU si no se indica
    CONSTRUCTIQ_VOZ_HILOS           hilos de CPU (0 = los que decida CTranslate2)
    CONSTRUCTIQ_VOZ_MAX_S           duración máxima de una nota, en segundos (120)
    CONSTRUCTIQ_VOZ_LOCUTOR         voz de Kokoro (ef_dora; también em_alex, em_santa)
    CONSTRUCTIQ_VOZ_KOKORO_DIR      carpeta del modelo de Kokoro (se descarga ahí la primera vez)
    CONSTRUCTIQ_VOZ_PRECARGAR       1 carga los modelos al iniciar la demo, en segundo plano

Las dependencias son opcionales (``backend/integraciones/requirements-voz.txt``): sin ellas el resto
del canal funciona y los endpoints de voz responden 503.
"""
from __future__ import annotations

import io
import logging
import os
import re
import time
import urllib.request
import wave
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Optional, Protocol, Union

from pydantic import BaseModel, ConfigDict, Field

log = logging.getLogger(__name__)

# Vocabulario de obra: orienta a Whisper hacia estos términos sin forzarlos.
PROMPT_OBRA = ("Reporte de obra: hormigón, hormigonado, losa, moldaje, enfierradura, grúa, cuadrilla, "
               "maestro, piso, muro, acero, despacho, planta.")
MAX_BYTES = 10 * 1024 * 1024
MUESTREO = 16000  # Whisper trabaja con audio mono de 16 kHz
MAX_TEXTO_HABLADO = 600
KOKORO_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
KOKORO_ARCHIVOS = ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin")


class VozNoDisponible(RuntimeError):
    """No hay modelo de voz (falta la dependencia o no se pudo cargar el modelo)."""


class AudioInvalido(ValueError):
    """El archivo no es un audio legible, está vacío o excede la duración máxima."""


# Errores de la GPU que no dependen del audio: faltan las DLL de CUDA (cublas64_12.dll, cudnn), no
# hay memoria en la GPU, o el driver no sirve. Con ``auto`` se vuelve a la CPU en vez de fallar.
_ERROR_CUDA = re.compile(r"cuda|cublas|cudnn|cufft|curand|nvrtc|out of memory", re.IGNORECASE)


def es_error_cuda(error: BaseException) -> bool:
    return bool(_ERROR_CUDA.search(f"{type(error).__name__}: {error}"))


class Transcripcion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    texto: str = Field(description="Transcripción para que el jefe de obra la revise antes de enviarla")
    duracion_s: float = Field(description="Duración del audio")
    proceso_s: float = Field(description="Tiempo que tomó transcribir")
    modelo: str


Audio = Union[bytes, "numpy.ndarray"]  # bytes de un archivo, o muestras float32 de 16 kHz


class Transcriptor(Protocol):
    def transcribir(self, audio: Audio) -> Transcripcion: ...


class Locutor(Protocol):
    def hablar(self, texto: str) -> bytes:
        """Devuelve un WAV mono de 16 bits."""


@dataclass(frozen=True)
class ConfigVoz:
    modelo: str = "large-v3-turbo"
    modelo_parcial: str = "small"
    dispositivo: str = "auto"
    computo: Optional[str] = None
    hilos: int = 0
    max_s: float = 120
    locutor: str = "ef_dora"
    kokoro_dir: str = str(Path.home() / ".cache" / "constructiq" / "kokoro")
    precargar: bool = False

    @classmethod
    def desde_entorno(cls) -> "ConfigVoz":
        e = os.environ.get
        return cls(modelo=e("CONSTRUCTIQ_VOZ_MODELO", cls.modelo),
                   modelo_parcial=e("CONSTRUCTIQ_VOZ_MODELO_PARCIAL", cls.modelo_parcial).strip(),
                   dispositivo=e("CONSTRUCTIQ_VOZ_DISPOSITIVO", cls.dispositivo),
                   computo=e("CONSTRUCTIQ_VOZ_COMPUTO") or None,
                   hilos=int(e("CONSTRUCTIQ_VOZ_HILOS", "0")),
                   max_s=float(e("CONSTRUCTIQ_VOZ_MAX_S", str(cls.max_s))),
                   locutor=e("CONSTRUCTIQ_VOZ_LOCUTOR", cls.locutor),
                   kokoro_dir=e("CONSTRUCTIQ_VOZ_KOKORO_DIR", cls.kokoro_dir),
                   precargar=e("CONSTRUCTIQ_VOZ_PRECARGAR") == "1")


class TranscriptorWhisper:
    """Carga el modelo la primera vez que se usa y transcribe de a un audio por vez.

    De a uno porque cada transcripción ya ocupa todos los núcleos: dos en paralelo tardan lo mismo
    en total y además duplican la memoria de trabajo.

    ``parcial=True`` es la vista previa mientras se habla: sin beam search y sin límite de duración.
    Lleva filtro de voz igual que el final: sin él, Whisper inventa palabras en el silencio antes de
    hablar («Adiós.» en una prueba con 1 s de silencio inicial).
    """

    # Si CUDA falló una vez con ``auto``, los demás modelos (texto en vivo y final) cargan en la CPU.
    cuda_fallida = False

    def __init__(self, config: Optional[ConfigVoz] = None, modelo: Optional[str] = None,
                 parcial: bool = False):
        self.config = config or ConfigVoz.desde_entorno()
        self.nombre = modelo or self.config.modelo
        self.parcial = parcial
        self._modelo = None
        self._dispositivo: Optional[str] = None
        self._lock = Lock()

    def _a_cpu(self, error: BaseException) -> bool:
        """Con ``auto``, un error de CUDA deja el modelo en la CPU. Devuelve si hay que reintentar."""
        if self.config.dispositivo != "auto" or self._dispositivo == "cpu" or not es_error_cuda(error):
            return False
        log.warning("CUDA falló con el modelo de voz %s (%s): vuelve a la CPU", self.nombre, error)
        TranscriptorWhisper.cuda_fallida = True
        self._modelo, self._dispositivo = None, None
        return True

    def _cargar(self):
        if self._modelo is not None:
            return self._modelo
        try:
            import ctranslate2
            from faster_whisper import WhisperModel
        except ImportError as error:
            raise VozNoDisponible("La voz no está instalada en el servidor (faster-whisper). "
                                  "Escribe el mensaje.") from error
        c = self.config
        dispositivo = c.dispositivo
        if dispositivo == "auto":
            usar_gpu = not TranscriptorWhisper.cuda_fallida and ctranslate2.get_cuda_device_count() > 0
            dispositivo = "cuda" if usar_gpu else "cpu"
        # En la CPU de respaldo, int8 aunque se haya pedido float16 para la GPU.
        computo = ("int8" if dispositivo == "cpu" and c.dispositivo == "auto" and c.computo == "float16"
                   else c.computo or ("float16" if dispositivo == "cuda" else "int8"))
        t0 = time.perf_counter()
        try:
            self._modelo = WhisperModel(self.nombre, device=dispositivo, compute_type=computo, cpu_threads=c.hilos)
        except Exception as error:  # descarga fallida, modelo inexistente, sin memoria
            self._dispositivo = dispositivo
            if self._a_cpu(error):
                return self._cargar()
            log.exception("No se pudo cargar el modelo de voz %s", self.nombre)
            raise VozNoDisponible("No se pudo cargar el modelo de voz. Escribe el mensaje.") from error
        self._dispositivo = dispositivo
        log.info("Modelo de voz %s cargado en %.1f s (%s, %s)", self.nombre, time.perf_counter() - t0,
                 dispositivo, computo)
        return self._modelo

    def precargar(self) -> None:
        try:
            with self._lock:
                self._cargar()
        except VozNoDisponible:
            pass  # ya quedó en el log; la primera nota de voz responderá 503 con la razón

    def transcribir(self, audio: Audio) -> Transcripcion:
        if audio is None or len(audio) == 0:
            raise AudioInvalido("El audio llegó vacío.")
        with self._lock:
            try:
                return self._transcribir(audio)
            except Exception as error:
                # CUDA puede fallar recién al transcribir (falta cublas64_12.dll): con «auto», se
                # recarga el modelo en la CPU y se transcribe de nuevo el mismo audio.
                causa = error.__cause__ if isinstance(error, AudioInvalido) and error.__cause__ else error
                if self._a_cpu(causa):
                    return self._transcribir(audio)
                if self._dispositivo == "cuda" and es_error_cuda(causa):
                    log.error("CUDA falló con el modelo de voz %s y el dispositivo es «cuda»: %s", self.nombre, causa)
                    raise VozNoDisponible("La GPU no pudo transcribir la nota (CUDA). Escribe el mensaje.") from causa
                raise

    def _transcribir(self, audio: Audio) -> Transcripcion:
        entrada = io.BytesIO(audio) if isinstance(audio, (bytes, bytearray)) else audio
        if self.parcial:
            opciones = dict(beam_size=1, condition_on_previous_text=False, vad_filter=True)
        else:
            opciones = dict(beam_size=5, vad_filter=True)
        modelo = self._cargar()
        t0 = time.perf_counter()
        try:
            segmentos, info = modelo.transcribe(entrada, language="es", initial_prompt=PROMPT_OBRA, **opciones)
        except Exception as error:  # PyAV no pudo decodificar el archivo
            raise AudioInvalido("No se pudo leer el audio. Prueba grabarlo de nuevo.") from error
        # La duración se conoce antes de decodificar el texto: una nota demasiado larga no se procesa.
        if not self.parcial and info.duration > self.config.max_s:
            raise AudioInvalido(f"La nota de voz dura {info.duration:.0f} s; el máximo es "
                                f"{self.config.max_s:.0f} s. Graba una más corta.")
        # Los segmentos se decodifican al recorrerlos: aquí falla CUDA si faltan sus bibliotecas.
        texto = " ".join(s.text.strip() for s in segmentos).strip()
        return Transcripcion(texto=texto, duracion_s=round(info.duration, 2),
                             proceso_s=round(time.perf_counter() - t0, 2), modelo=self.nombre)


def pcm16_a_muestras(datos: bytes):
    """PCM de 16 bits little-endian (lo que manda el chat) -> muestras float32 en [-1, 1]."""
    import numpy as np
    return np.frombuffer(datos[: len(datos) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0


# ---------------------------------------------------------------- texto a voz
MESES_CORTOS = {"ene": "enero", "feb": "febrero", "mar": "marzo", "abr": "abril", "may": "mayo",
                "jun": "junio", "jul": "julio", "ago": "agosto", "sep": "septiembre", "oct": "octubre",
                "nov": "noviembre", "dic": "diciembre"}
LOTES_HABLADOS = {"HO": "hormigón del piso", "HL": "hormigón de losa del piso", "AC": "acero del piso"}


def para_voz(texto: str) -> str:
    """Texto del chat -> texto para leer en voz alta.

    «HO-P6: entrega del 6 ago pasa al 11 ago (5 días de atraso)» se leería «o pe seis… seis ago».
    Se expanden los códigos de lote, los meses abreviados y los montos; los números los lee bien el
    fonemizador («1.234.567» -> «un millón doscientos…»).
    """
    t = re.sub(r"\b(HO|HL|AC)-P(\d+)\b", lambda m: f"{LOTES_HABLADOS[m[1]]} {m[2]}", texto)
    t = re.sub(r"\b(\d{1,2}) (%s)\b(?!\w)" % "|".join(MESES_CORTOS), lambda m: f"{m[1]} de {MESES_CORTOS[m[2]]}", t)
    t = re.sub(r"\$0(?![\d.,])", "sin costo", t)
    t = re.sub(r"\$([\d.]+)", r"\1 pesos", t)
    t = re.sub(r"\s*\(([^)]*)\)", r", \1", t)  # los paréntesis se leen como una pausa
    t = t.replace("·", ",").replace("«", "").replace("»", "")
    return re.sub(r"\s+", " ", t).strip()


def wav_mono16(muestras, frecuencia: int) -> bytes:
    import numpy as np
    pcm = (np.clip(muestras, -1, 1) * 32767).astype("<i2").tobytes()
    salida = io.BytesIO()
    with wave.open(salida, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(frecuencia)
        w.writeframes(pcm)
    return salida.getvalue()


class LocutorKokoro:
    """Kokoro-82M en ONNX. Descarga el modelo (~120 MB) a ``kokoro_dir`` la primera vez."""

    def __init__(self, config: Optional[ConfigVoz] = None):
        self.config = config or ConfigVoz.desde_entorno()
        self._kokoro = None
        self._lock = Lock()

    def _archivos(self) -> list[Path]:
        carpeta = Path(self.config.kokoro_dir)
        rutas = [carpeta / n for n in KOKORO_ARCHIVOS]
        for ruta in rutas:
            if ruta.exists():
                continue
            carpeta.mkdir(parents=True, exist_ok=True)
            log.info("Descargando %s", ruta.name)
            parcial = ruta.with_suffix(ruta.suffix + ".parcial")
            urllib.request.urlretrieve(KOKORO_URL + ruta.name, parcial)
            parcial.rename(ruta)  # si la descarga se corta, no queda un archivo a medias con el nombre final
        return rutas

    def _cargar(self):
        if self._kokoro is not None:
            return self._kokoro
        try:
            from kokoro_onnx import Kokoro
        except ImportError as error:
            raise VozNoDisponible("La respuesta hablada no está instalada en el servidor (kokoro-onnx).") from error
        try:
            modelo, voces = self._archivos()
            self._kokoro = Kokoro(str(modelo), str(voces))
        except Exception as error:
            log.exception("No se pudo cargar Kokoro")
            raise VozNoDisponible("No se pudo cargar la voz del agente.") from error
        return self._kokoro

    def precargar(self) -> None:
        try:
            with self._lock:
                self._cargar()
        except VozNoDisponible:
            pass

    def hablar(self, texto: str) -> bytes:
        with self._lock:
            kokoro = self._cargar()
            muestras, frecuencia = kokoro.create(texto, voice=self.config.locutor, speed=1.05, lang="es-419")
        return wav_mono16(muestras, frecuencia)


# ---------------------------------------------------------------- instancias por proceso
_instancias: dict[str, object] = {}
_lock_instancias = Lock()


def _una(clave: str, crear):
    with _lock_instancias:
        if clave not in _instancias:
            _instancias[clave] = crear()
        return _instancias[clave]


def transcriptor_por_defecto() -> TranscriptorWhisper:
    """Una sola instancia por proceso: el modelo ocupa ~2 GB y se carga una vez."""
    return _una("final", TranscriptorWhisper)


def transcriptor_parcial_por_defecto() -> Optional[TranscriptorWhisper]:
    """``None`` si ``CONSTRUCTIQ_VOZ_MODELO_PARCIAL`` está vacía: no hay texto en vivo, solo el final."""
    config = ConfigVoz.desde_entorno()
    if not config.modelo_parcial:
        return None
    return _una("parcial", lambda: TranscriptorWhisper(config, config.modelo_parcial, parcial=True))


def locutor_por_defecto() -> LocutorKokoro:
    return _una("locutor", LocutorKokoro)


def precargar_todo() -> None:
    """Carga los modelos en orden (para la demo, en un hilo aparte): el final primero."""
    transcriptor_por_defecto().precargar()
    parcial = transcriptor_parcial_por_defecto()
    if parcial is not None:
        parcial.precargar()
    locutor_por_defecto().precargar()
