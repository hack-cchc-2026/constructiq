"""Voz: POST /terreno/audio, WS /terreno/voz/vivo, POST /terreno/voz/hablar y los modelos.

Las pruebas de la suite usan transcriptores y locutor simulados: no necesitan faster-whisper, Kokoro
ni los modelos. Las pruebas con modelos reales están marcadas ``benchmark`` (pytest -m benchmark -s):
descargan los modelos la primera vez (~2,2 GB) y generan la voz con espeak-ng.
"""
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("constructiq.domain.models")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from starlette.websockets import WebSocketDisconnect

from . import voz, voz_api
from .api import crear_router
from .config import ConfigTerreno
from .voz import (AudioInvalido, ConfigVoz, LocutorKokoro, Transcripcion, TranscriptorWhisper,
                  VozNoDisponible, para_voz, pcm16_a_muestras)


class TranscriptorFalso:
    def __init__(self, texto="El hormigón del piso 2 viene atrasado 3 días", error=None):
        self.texto, self.error, self.recibido = texto, error, []

    def transcribir(self, audio) -> Transcripcion:
        self.recibido.append(audio)
        if self.error:
            raise self.error
        return Transcripcion(texto=self.texto, duracion_s=3.8, proceso_s=0.1, modelo="falso")


class LocutorFalso:
    def __init__(self, error=None):
        self.error, self.textos = error, []

    def hablar(self, texto: str) -> bytes:
        self.textos.append(texto)
        if self.error:
            raise self.error
        return voz.wav_mono16([0.0, 0.5, -0.5], 24000)


def cliente_con(transcriptor, parcial=None, locutor=None):
    # Los endpoints de voz solo usan la configuración de la sesión (quién está autorizado).
    sesion = SimpleNamespace(config=ConfigTerreno())
    app = FastAPI()
    app.include_router(crear_router(lambda: sesion, transcriptor=lambda: transcriptor,
                                    transcriptor_parcial=lambda: parcial,
                                    locutor=lambda: locutor or LocutorFalso()))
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


def test_whisper_parcial_es_rapido_y_sin_limite_de_duracion():
    m = ModeloFalso(duracion=300)
    t = TranscriptorWhisper(ConfigVoz(max_s=120), "small", parcial=True)
    t._modelo = m
    assert t.transcribir(pcm16_a_muestras(b"\x00\x10" * 100)).modelo == "small"
    assert m.llamadas[0]["beam_size"] == 1 and m.llamadas[0]["vad_filter"]


def test_pcm16_a_muestras():
    m = pcm16_a_muestras(b"\x00\x80\x00\x00\xff\x7f\x01")  # -32768, 0, 32767 y un byte suelto
    assert list(m) == pytest.approx([-1.0, 0.0, 32767 / 32768])


# ---------------------------------------------------------------- texto a voz
@pytest.mark.parametrize("texto, hablado", [
    ("HO-P6: entrega del 6 ago pasa al 11 ago (5 días de atraso).",
     "hormigón del piso 6: entrega del 6 de agosto pasa al 11 de agosto, 5 días de atraso."),
    ("HL-P2 y AC-P10 llegan el 1 mar", "hormigón de losa del piso 2 y acero del piso 10 llegan el 1 de marzo"),
    ("Costo $0 · $1.250.000 más", "Costo sin costo , 1.250.000 pesos más"),
    ("el mar de 3 maravillas", "el mar de 3 maravillas"),  # «mar» solo es marzo después de un día
])
def test_para_voz(texto, hablado):
    assert para_voz(texto) == hablado


def test_hablar_devuelve_wav_y_lee_los_codigos_expandidos():
    loc = LocutorFalso()
    r = cliente_con(TranscriptorFalso(), locutor=loc).post(
        "/terreno/voz/hablar", json={"texto": "HO-P6 llega el 11 ago", "remitente": "jefe_obra"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"
    assert loc.textos == ["hormigón del piso 6 llega el 11 de agosto"]


def test_hablar_no_autorizado_y_sin_voz():
    loc = LocutorFalso()
    c = cliente_con(TranscriptorFalso(), locutor=loc)
    assert c.post("/terreno/voz/hablar", json={"texto": "hola", "remitente": "intruso"}).status_code == 403
    assert loc.textos == []
    c = cliente_con(TranscriptorFalso(), locutor=LocutorFalso(error=VozNoDisponible("sin kokoro")))
    r = c.post("/terreno/voz/hablar", json={"texto": "hola", "remitente": "jefe_obra"})
    assert r.status_code == 503 and r.json()["detail"] == "sin kokoro"


# ---------------------------------------------------------------- GPU que falla: vuelve a la CPU
ERROR_CUBLAS = RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")


class WhisperFalso:
    """WhisperModel que en «cuda» carga bien pero falla al decodificar, como sin las DLL de cuBLAS."""
    cargas: list = []

    def __init__(self, nombre, device, compute_type, cpu_threads):
        self.device = device
        WhisperFalso.cargas.append((device, compute_type))

    def transcribe(self, audio, **opciones):
        def segmentos():
            if self.device == "cuda":
                raise ERROR_CUBLAS  # falla al recorrer los segmentos, no al llamar a transcribe
            yield SimpleNamespace(text=" La grúa no funciona por 5 días ")
        return segmentos(), SimpleNamespace(duration=3.0)


@pytest.fixture
def gpu_sin_cublas(monkeypatch):
    WhisperFalso.cargas = []
    monkeypatch.setattr(TranscriptorWhisper, "cuda_fallida", False)
    monkeypatch.setitem(sys.modules, "ctranslate2", SimpleNamespace(get_cuda_device_count=lambda: 1))
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=WhisperFalso))
    return WhisperFalso.cargas


def test_auto_vuelve_a_la_cpu_si_cuda_falla_al_transcribir(gpu_sin_cublas, caplog):
    t = TranscriptorWhisper(ConfigVoz(dispositivo="auto"))
    with caplog.at_level("WARNING", logger=voz.__name__):
        r = t.transcribir(b"audio")
    assert r.texto == "La grúa no funciona por 5 días"
    assert gpu_sin_cublas == [("cuda", "float16"), ("cpu", "int8")]
    assert "cublas64_12.dll" in caplog.text and "vuelve a la CPU" in caplog.text
    # La siguiente nota y los demás modelos (texto en vivo) van directo a la CPU.
    assert t.transcribir(b"audio").texto and len(gpu_sin_cublas) == 2
    TranscriptorWhisper(ConfigVoz(dispositivo="auto"), "small", parcial=True).transcribir(b"audio")
    assert gpu_sin_cublas[-1] == ("cpu", "int8")


def test_auto_vuelve_a_la_cpu_si_cuda_falla_al_cargar(gpu_sin_cublas, monkeypatch):
    class SinDriver(WhisperFalso):
        def __init__(self, nombre, device, compute_type, cpu_threads):
            if device == "cuda":
                raise RuntimeError("CUDA failed with error CUDA driver version is insufficient")
            super().__init__(nombre, device, compute_type, cpu_threads)
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=SinDriver))
    assert TranscriptorWhisper(ConfigVoz(dispositivo="auto")).transcribir(b"audio").texto
    assert gpu_sin_cublas == [("cpu", "int8")]


def test_cuda_pedida_explicitamente_no_cambia_de_dispositivo(gpu_sin_cublas):
    with pytest.raises(VozNoDisponible, match="CUDA"):  # 503 con un mensaje, no un error 500
        TranscriptorWhisper(ConfigVoz(dispositivo="cuda")).transcribir(b"audio")
    assert gpu_sin_cublas == [("cuda", "float16")] and not TranscriptorWhisper.cuda_fallida


def test_un_error_del_audio_no_cambia_de_dispositivo(gpu_sin_cublas):
    t = TranscriptorWhisper(ConfigVoz(dispositivo="auto"))
    t._modelo, t._dispositivo = ModeloFalso(error=ValueError("formato")), "cuda"
    with pytest.raises(AudioInvalido, match="No se pudo leer"):
        t.transcribir(b"audio")
    assert not TranscriptorWhisper.cuda_fallida


def test_vivo_no_se_corta_con_un_error_inesperado():
    final = TranscriptorFalso(error=RuntimeError("cublas64_12.dll is not found"))
    with cliente_con(final).websocket_connect("/terreno/voz/vivo?remitente=jefe_obra") as ws:
        ws.send_bytes(b"\x00\x10" * voz.MUESTREO)
        ws.send_text("fin")
        assert ws.receive_json() == {"tipo": "error", "detalle": "No se pudo transcribir la nota. Escribe el mensaje."}


# ---------------------------------------------------------------- pulsar para hablar (WebSocket)
UN_SEGUNDO = b"\x00\x10" * voz.MUESTREO  # 1 s de PCM de 16 bits


def test_vivo_manda_parciales_y_el_final_con_el_modelo_grande(monkeypatch):
    monkeypatch.setattr(voz_api, "INTERVALO_PARCIAL_S", 0.05)
    final, parcial = TranscriptorFalso("El hormigón del piso 2 viene atrasado"), TranscriptorFalso("El hormigón")
    with cliente_con(final, parcial).websocket_connect("/terreno/voz/vivo?remitente=jefe_obra") as ws:
        ws.send_bytes(UN_SEGUNDO)
        assert ws.receive_json() == {"tipo": "parcial", "texto": "El hormigón"}
        ws.send_bytes(UN_SEGUNDO)
        ws.send_text("fin")
        mensajes = [ws.receive_json()]
        while mensajes[-1]["tipo"] == "parcial":  # puede colarse un parcial más antes del final
            mensajes.append(ws.receive_json())
    assert mensajes[-1]["tipo"] == "final"
    assert mensajes[-1]["texto"] == "El hormigón del piso 2 viene atrasado"
    assert len(final.recibido) == 1 and len(final.recibido[0]) == 2 * voz.MUESTREO  # los 2 s completos


def test_vivo_sin_modelo_parcial_entrega_solo_el_final():
    final = TranscriptorFalso()
    with cliente_con(final, parcial=None).websocket_connect("/terreno/voz/vivo?remitente=jefe_obra") as ws:
        ws.send_bytes(UN_SEGUNDO)
        ws.send_text("fin")
        assert ws.receive_json()["tipo"] == "final"


@pytest.mark.parametrize("final, detalle", [
    (TranscriptorFalso(error=VozNoDisponible("sin whisper")), "sin whisper"),
    (TranscriptorFalso(texto=""), voz_api.SIN_TEXTO),
])
def test_vivo_errores(final, detalle):
    with cliente_con(final).websocket_connect("/terreno/voz/vivo?remitente=jefe_obra") as ws:
        ws.send_bytes(UN_SEGUNDO)
        ws.send_text("fin")
        assert ws.receive_json() == {"tipo": "error", "detalle": detalle}


def test_vivo_rechaza_remitente_no_autorizado():
    final = TranscriptorFalso()
    with pytest.raises(WebSocketDisconnect) as e:
        with cliente_con(final).websocket_connect("/terreno/voz/vivo?remitente=intruso") as ws:
            ws.receive_json()
    assert e.value.code == 1008
    assert final.recibido == []


# ---------------------------------------------------------------- modelos reales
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


@pytest.mark.benchmark
def test_kokoro_real_se_entiende_al_transcribirlo(tmp_path):
    """La voz del agente, pasada de vuelta por Whisper, debe decir lo mismo."""
    pytest.importorskip("kokoro_onnx")
    pytest.importorskip("faster_whisper")
    c = cliente_con(TranscriptorWhisper(ConfigVoz()), locutor=LocutorKokoro(ConfigVoz()))
    r = c.post("/terreno/voz/hablar", json={"texto": "HO-P6: entrega del 6 ago pasa al 11 ago.",
                                            "remitente": "jefe_obra"})
    assert r.status_code == 200, r.text
    t = c.post("/terreno/audio", data={"remitente": "jefe_obra"},
               files={"archivo": ("voz.wav", r.content, "audio/wav")}).json()
    print(f"\nKokoro -> Whisper: {t['texto']}")
    texto = t["texto"].lower()
    assert "hormigón" in texto and "agosto" in texto and ("11" in texto or "once" in texto)
