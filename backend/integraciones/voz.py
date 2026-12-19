"""Voz a texto para el canal de terreno: nota de voz del jefe de obra -> texto para revisar.

El audio solo se transcribe: no se procesa como reporte. El chat muestra la transcripción, el jefe
de obra la corrige si hace falta y la envía como un mensaje normal (``POST /terreno/mensaje``). Así
cada dato del reporte sigue saliendo de un texto que el jefe de obra vio, y un error del
reconocimiento («piso nos» por «piso dos») no se convierte en una novedad sin que nadie lo note.

Modelo: Whisper large-v3-turbo con faster-whisper (MIT, corre local, sin enviar audio afuera). En un
CPU de 4 núcleos con int8 se midió ~2,1 GB de RAM y ~5,5 s por nota de 4 a 7 s. Whisper procesa
siempre una ventana de 30 s, así que una nota corta cuesta casi lo mismo que una de 20 s. Con GPU
baja a menos de 1 s.

Variables de entorno (todas opcionales):
    CONSTRUCTIQ_VOZ_MODELO      large-v3-turbo (o small, large-v3, o una carpeta local del modelo)
    CONSTRUCTIQ_VOZ_DISPOSITIVO auto | cpu | cuda          (auto usa la GPU si la hay)
    CONSTRUCTIQ_VOZ_COMPUTO     int8 en CPU, float16 en GPU si no se indica
    CONSTRUCTIQ_VOZ_HILOS       hilos de CPU (0 = los que decida CTranslate2)
    CONSTRUCTIQ_VOZ_MAX_S       duración máxima de una nota, en segundos (120)
    CONSTRUCTIQ_VOZ_PRECARGAR   1 carga el modelo al iniciar la demo, en segundo plano

La dependencia es opcional (``backend/integraciones/requirements-voz.txt``): sin faster-whisper el
resto del canal funciona y ``POST /terreno/audio`` responde 503.
"""
from __future__ import annotations

import io
import logging
import os
import time
from dataclasses import dataclass
from threading import Lock
from typing import Optional, Protocol

from pydantic import BaseModel, ConfigDict, Field

log = logging.getLogger(__name__)

# Vocabulario de obra: orienta a Whisper hacia estos términos sin forzarlos.
PROMPT_OBRA = ("Reporte de obra: hormigón, hormigonado, losa, moldaje, enfierradura, grúa, cuadrilla, "
               "maestro, piso, muro, acero, despacho, planta.")
MAX_BYTES = 10 * 1024 * 1024


class VozNoDisponible(RuntimeError):
    """No hay modelo de voz (falta faster-whisper o no se pudo cargar el modelo)."""


class AudioInvalido(ValueError):
    """El archivo no es un audio legible, está vacío o excede la duración máxima."""


class Transcripcion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    texto: str = Field(description="Transcripción para que el jefe de obra la revise antes de enviarla")
    duracion_s: float = Field(description="Duración del audio")
    proceso_s: float = Field(description="Tiempo que tomó transcribir")
    modelo: str


class Transcriptor(Protocol):
    def transcribir(self, audio: bytes) -> Transcripcion: ...


@dataclass(frozen=True)
class ConfigVoz:
    modelo: str = "large-v3-turbo"
    dispositivo: str = "auto"
    computo: Optional[str] = None
    hilos: int = 0
    max_s: float = 120
    precargar: bool = False

    @classmethod
    def desde_entorno(cls) -> "ConfigVoz":
        e = os.environ.get
        return cls(modelo=e("CONSTRUCTIQ_VOZ_MODELO", cls.modelo),
                   dispositivo=e("CONSTRUCTIQ_VOZ_DISPOSITIVO", cls.dispositivo),
                   computo=e("CONSTRUCTIQ_VOZ_COMPUTO") or None,
                   hilos=int(e("CONSTRUCTIQ_VOZ_HILOS", "0")),
                   max_s=float(e("CONSTRUCTIQ_VOZ_MAX_S", str(cls.max_s))),
                   precargar=e("CONSTRUCTIQ_VOZ_PRECARGAR") == "1")


class TranscriptorWhisper:
    """Carga el modelo la primera vez que se usa y transcribe de a un audio por vez.

    De a uno porque cada transcripción ya ocupa todos los núcleos: dos en paralelo tardan lo mismo
    en total y además duplican la memoria de trabajo.
    """

    def __init__(self, config: Optional[ConfigVoz] = None):
        self.config = config or ConfigVoz.desde_entorno()
        self._modelo = None
        self._lock = Lock()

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
            dispositivo = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        computo = c.computo or ("float16" if dispositivo == "cuda" else "int8")
        t0 = time.perf_counter()
        try:
            self._modelo = WhisperModel(c.modelo, device=dispositivo, compute_type=computo, cpu_threads=c.hilos)
        except Exception as error:  # descarga fallida, modelo inexistente, sin memoria
            log.exception("No se pudo cargar el modelo de voz %s", c.modelo)
            raise VozNoDisponible("No se pudo cargar el modelo de voz. Escribe el mensaje.") from error
        log.info("Modelo de voz %s cargado en %.1f s (%s, %s)", c.modelo, time.perf_counter() - t0,
                 dispositivo, computo)
        return self._modelo

    def precargar(self) -> None:
        try:
            with self._lock:
                self._cargar()
        except VozNoDisponible:
            pass  # ya quedó en el log; la primera nota de voz responderá 503 con la razón

    def transcribir(self, audio: bytes) -> Transcripcion:
        if not audio:
            raise AudioInvalido("El audio llegó vacío.")
        with self._lock:
            modelo = self._cargar()
            t0 = time.perf_counter()
            try:
                segmentos, info = modelo.transcribe(io.BytesIO(audio), language="es", beam_size=5,
                                                    initial_prompt=PROMPT_OBRA, vad_filter=True)
            except Exception as error:  # PyAV no pudo decodificar el archivo
                raise AudioInvalido("No se pudo leer el audio. Prueba grabarlo de nuevo.") from error
            # La duración se conoce antes de decodificar el texto: una nota demasiado larga no se procesa.
            if info.duration > self.config.max_s:
                raise AudioInvalido(f"La nota de voz dura {info.duration:.0f} s; el máximo es "
                                    f"{self.config.max_s:.0f} s. Graba una más corta.")
            texto = " ".join(s.text.strip() for s in segmentos).strip()
            return Transcripcion(texto=texto, duracion_s=round(info.duration, 2),
                                 proceso_s=round(time.perf_counter() - t0, 2), modelo=self.config.modelo)


_por_defecto: Optional[TranscriptorWhisper] = None
_lock_defecto = Lock()


def transcriptor_por_defecto() -> TranscriptorWhisper:
    """Una sola instancia por proceso: el modelo ocupa ~2 GB y se carga una vez."""
    global _por_defecto
    with _lock_defecto:
        if _por_defecto is None:
            _por_defecto = TranscriptorWhisper()
        return _por_defecto
