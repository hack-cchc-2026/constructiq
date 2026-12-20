"""Endpoints de voz del canal de terreno (ver voz.py).

    POST /terreno/audio         archivo de audio -> transcripción para revisar
    WS   /terreno/voz/vivo      grabación en curso: PCM de 16 kHz -> texto parcial y final
    POST /terreno/voz/hablar    texto de la respuesta -> WAV con la voz del agente

Ninguno procesa un reporte ni aprueba nada: transcriben o leen en voz alta. Reportar sigue siendo
``POST /terreno/mensaje`` con el texto que el jefe de obra revisó, y aprobar, un toque.

Protocolo del WebSocket (una conexión por cada nota de voz):
    cliente -> ?remitente=<id> en la URL; luego trozos binarios de PCM 16 bits mono 16 kHz
               y el texto "fin" al terminar la grabación
    servidor -> {"tipo": "parcial", "texto": ...}   cada ~1,5 s mientras llega audio nuevo
                {"tipo": "final", "texto", "duracion_s", "proceso_s", "modelo"}
                {"tipo": "error", "detalle": ...}
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from .voz import (MAX_BYTES, MAX_TEXTO_HABLADO, MUESTREO, AudioInvalido, Locutor, Transcripcion,
                  Transcriptor, VozNoDisponible, para_voz, pcm16_a_muestras)

log = logging.getLogger(__name__)
INTERVALO_PARCIAL_S = 1.5
MIN_AUDIO_NUEVO_S = 0.5  # no se recalcula el parcial si llegó menos audio que esto
MAX_VIVO_S = 60
SIN_TEXTO = "No se entendió nada en el audio. Prueba de nuevo o escribe el mensaje."


class SolicitudHablar(BaseModel):
    model_config = ConfigDict(extra="forbid")
    texto: str = Field(min_length=1, max_length=MAX_TEXTO_HABLADO)
    remitente: str


def crear_router_voz(autorizado: Callable[[str], bool],
                     transcriptor: Callable[[], Transcriptor],
                     transcriptor_parcial: Callable[[], Optional[Transcriptor]],
                     locutor: Callable[[], Locutor]) -> APIRouter:
    """``autorizado(remitente)``: se revisa antes de gastar CPU en transcribir o hablar.

    Las rutas no llevan prefijo: ``crear_router`` (api.py) lo incluye bajo ``/terreno``.
    """
    r = APIRouter(tags=["voz"])

    @r.post("/audio", response_model=Transcripcion)
    def audio(archivo: UploadFile = File(...), remitente: str = Form(...)):
        """Archivo completo (selector de archivos, nota de WhatsApp). ``def``: corre en un hilo."""
        if not autorizado(remitente):
            raise HTTPException(403, f"Remitente no autorizado: {remitente}")
        datos = archivo.file.read(MAX_BYTES + 1)
        if len(datos) > MAX_BYTES:
            raise HTTPException(413, f"El audio supera {MAX_BYTES // (1024 * 1024)} MB. Graba una nota más corta.")
        try:
            t = transcriptor().transcribir(datos)
        except VozNoDisponible as error:
            raise HTTPException(503, str(error)) from error
        except AudioInvalido as error:
            raise HTTPException(422, str(error)) from error
        if not t.texto:
            raise HTTPException(422, SIN_TEXTO)
        return t

    @r.post("/voz/hablar", response_class=Response,
            responses={200: {"content": {"audio/wav": {}}, "description": "WAV mono de 16 bits"}})
    def hablar(s: SolicitudHablar):
        if not autorizado(s.remitente):
            raise HTTPException(403, f"Remitente no autorizado: {s.remitente}")
        texto = para_voz(s.texto)
        if not texto:
            raise HTTPException(422, "No hay texto para leer.")
        try:
            wav = locutor().hablar(texto)
        except VozNoDisponible as error:
            raise HTTPException(503, str(error)) from error
        return Response(wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @r.websocket("/voz/vivo")
    async def vivo(ws: WebSocket, remitente: str = ""):
        if not autorizado(remitente):
            await ws.close(code=1008, reason="Remitente no autorizado")
            return
        await ws.accept()
        audio = bytearray()
        max_bytes = MAX_VIVO_S * MUESTREO * 2
        parcial = transcriptor_parcial()
        tarea: Optional[asyncio.Task] = None

        async def parciales():
            procesado = 0
            while True:
                await asyncio.sleep(INTERVALO_PARCIAL_S)
                if len(audio) - procesado < MIN_AUDIO_NUEVO_S * MUESTREO * 2:
                    continue
                procesado = len(audio)
                try:
                    t = await run_in_threadpool(parcial.transcribir, pcm16_a_muestras(bytes(audio)))
                except (VozNoDisponible, AudioInvalido) as error:
                    log.info("Sin texto parcial: %s", error)
                    return  # el final dirá si la voz no está disponible
                except Exception:  # la vista previa nunca debe impedir el texto final
                    log.exception("Falló el texto parcial")
                    return
                if t.texto:
                    await ws.send_json({"tipo": "parcial", "texto": t.texto})

        try:
            while True:
                mensaje = await ws.receive()
                if mensaje["type"] == "websocket.disconnect":
                    return  # soltó y se fue, o se cortó la conexión: no hay a quién responder
                if mensaje.get("bytes"):
                    audio.extend(mensaje["bytes"])
                    if tarea is None and parcial is not None:
                        tarea = asyncio.create_task(parciales())
                    if len(audio) >= max_bytes:
                        break  # tope de duración: se transcribe lo que hay
                elif mensaje.get("text") == "fin":
                    break
            if tarea is not None:
                tarea.cancel()
                try:
                    await tarea
                except (asyncio.CancelledError, Exception):
                    pass  # un envío fallido del parcial se nota abajo, al enviar el final
            try:
                t = await run_in_threadpool(transcriptor().transcribir, pcm16_a_muestras(bytes(audio)))
            except (VozNoDisponible, AudioInvalido) as error:
                await ws.send_json({"tipo": "error", "detalle": str(error)})
            except Exception:  # un error inesperado del modelo no corta la conexión sin respuesta
                log.exception("Falló la transcripción final")
                await ws.send_json({"tipo": "error", "detalle": "No se pudo transcribir la nota. Escribe el mensaje."})
            else:
                if t.texto:
                    await ws.send_json({"tipo": "final", **t.model_dump()})
                else:
                    await ws.send_json({"tipo": "error", "detalle": SIN_TEXTO})
            await ws.close()
        except WebSocketDisconnect:
            pass
        finally:
            if tarea is not None and not tarea.done():
                tarea.cancel()

    return r
