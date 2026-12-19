"""Voz a texto: POST /terreno/audio y TranscriptorWhisper.

Las pruebas de la suite usan un transcriptor simulado y no necesitan faster-whisper ni el modelo.
La prueba con Whisper real está marcada ``benchmark`` (pytest -m benchmark -s): descarga ~1,6 GB la
primera vez y genera la voz con espeak-ng.
"""
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("constructiq.domain.models")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import voz
from .api import crear_router
from .config import ConfigTerreno
from .voz import AudioInvalido, ConfigVoz, Transcripcion, TranscriptorWhisper, VozNoDisponible


class TranscriptorFalso:
    def __init__(self, texto="El hormigón del piso 2 viene atrasado 3 días", error=None):
        self.texto, self.error, self.recibido = texto, error, []

    def transcribir(self, audio: bytes) -> Transcripcion:
        self.recibido.append(audio)
        if self.error:
            raise self.error
        return Transcripcion(texto=self.texto, duracion_s=3.8, proceso_s=0.1, modelo="falso")


def cliente_con(transcriptor):
    # El endpoint de audio solo usa la configuración de la sesión (quién está autorizado).
    sesion = SimpleNamespace(config=ConfigTerreno())
    app = FastAPI()
    app.include_router(crear_router(lambda: sesion, transcriptor=lambda: transcriptor))
    return TestClient(app)


def subir(cliente, datos=b"audio", remitente="jefe_obra"):
    return cliente.post("/terreno/audio", data={"remitente": remitente},
                        files={"archivo": ("nota.ogg", datos, "audio/ogg")})


def test_transcribe_y_devuelve_el_texto_sin_procesarlo():
    t = TranscriptorFalso()
    r = subir(cliente_con(t), b"bytes-del-audio")
    assert r.status_code == 200, r.text
    assert r.json()["texto"] == "El hormigón del piso 2 viene atrasado 3 días"
    assert r.json()["modelo"] == "falso"
    assert t.recibido == [b"bytes-del-audio"]


def test_remitente_no_autorizado_no_gasta_cpu_en_transcribir():
    t = TranscriptorFalso()
    r = subir(cliente_con(t), remitente="intruso")
    assert r.status_code == 403
    assert t.recibido == []


def test_audio_demasiado_grande():
    t = TranscriptorFalso()
    r = subir(cliente_con(t), b"x" * (voz.MAX_BYTES + 1))
    assert r.status_code == 413
    assert t.recibido == []


@pytest.mark.parametrize("error, codigo", [(VozNoDisponible("sin voz"), 503), (AudioInvalido("ilegible"), 422)])
def test_errores_del_transcriptor(error, codigo):
    r = subir(cliente_con(TranscriptorFalso(error=error)))
    assert r.status_code == codigo
    assert r.json()["detail"] == str(error)


def test_audio_sin_palabras():
    r = subir(cliente_con(TranscriptorFalso(texto="")))
    assert r.status_code == 422
    assert "No se entendió" in r.json()["detail"]


# ---------------------------------------------------------------- TranscriptorWhisper sin el modelo
class ModeloFalso:
    def __init__(self, duracion=4.0, textos=(" El hormigón", " llega el lunes. "), error=None):
        self.duracion, self.textos, self.error, self.llamadas = duracion, textos, error, []

    def transcribe(self, audio, **opciones):
        self.llamadas.append(opciones)
        if self.error:
            raise self.error
        return (SimpleNamespace(text=t) for t in self.textos), SimpleNamespace(duration=self.duracion)


def whisper_con(modelo, max_s=120):
    t = TranscriptorWhisper(ConfigVoz(max_s=max_s))
    t._modelo = modelo
    return t


def test_whisper_une_segmentos_en_espanol_con_vocabulario_de_obra():
    m = ModeloFalso()
    r = whisper_con(m).transcribir(b"audio")
    assert r.texto == "El hormigón llega el lunes."
    assert r.duracion_s == 4.0
    assert m.llamadas[0]["language"] == "es"
    assert "hormigón" in m.llamadas[0]["initial_prompt"]


def test_whisper_rechaza_notas_largas_sin_decodificar_el_texto():
    m = ModeloFalso(duracion=300, textos=iter(()))
    with pytest.raises(AudioInvalido, match="máximo es 120 s"):
        whisper_con(m).transcribir(b"audio")


def test_whisper_audio_ilegible_o_vacio():
    with pytest.raises(AudioInvalido, match="No se pudo leer"):
        whisper_con(ModeloFalso(error=ValueError("formato"))).transcribir(b"audio")
    with pytest.raises(AudioInvalido, match="vacío"):
        whisper_con(ModeloFalso()).transcribir(b"")


def test_sin_faster_whisper_la_voz_no_esta_disponible(monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)  # import falla con ImportError
    with pytest.raises(VozNoDisponible, match="no está instalada"):
        TranscriptorWhisper(ConfigVoz()).transcribir(b"audio")


def test_config_desde_entorno(monkeypatch):
    monkeypatch.setenv("CONSTRUCTIQ_VOZ_MODELO", "small")
    monkeypatch.setenv("CONSTRUCTIQ_VOZ_MAX_S", "45")
    monkeypatch.setenv("CONSTRUCTIQ_VOZ_PRECARGAR", "1")
    c = ConfigVoz.desde_entorno()
    assert (c.modelo, c.max_s, c.precargar, c.dispositivo, c.computo) == ("small", 45.0, True, "auto", None)


# ---------------------------------------------------------------- Whisper real
@pytest.mark.benchmark
def test_whisper_real_transcribe_una_nota_de_obra(tmp_path):
    pytest.importorskip("faster_whisper")
    if not shutil.which("espeak-ng") or not shutil.which("ffmpeg"):
        pytest.skip("Faltan espeak-ng o ffmpeg para generar la nota de voz")
    wav, ogg = tmp_path / "nota.wav", tmp_path / "nota.ogg"
    subprocess.run(["espeak-ng", "-v", "es-419", "-s", "150", "-w", str(wav),
                    "La planta avisa que el hormigón del piso seis llega el doce de marzo."], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(wav), "-ar", "16000", "-ac", "1",
                    "-c:a", "libopus", str(ogg)], check=True)
    r = subir(cliente_con(TranscriptorWhisper(ConfigVoz())), ogg.read_bytes())
    assert r.status_code == 200, r.text
    t = r.json()
    print(f"\n{t['modelo']}: {t['duracion_s']} s de audio en {t['proceso_s']} s -> {t['texto']}")
    texto = t["texto"].lower()
    assert "hormigón" in texto and ("6" in texto or "seis" in texto) and "marzo" in texto
