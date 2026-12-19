"""Las pruebas nunca llaman a un proveedor LLM real por accidente.

Desde Sprint 2, ``ReplanningService`` toma el proveedor del entorno (``CONSTRUCTIQ_LLM``). En una
máquina con la clave de NVIDIA configurada, la suite haría llamadas reales: consumiría presupuesto,
sería lenta y sus resultados dependerían de la red. Aquí se fija el respaldo determinista y se
quitan las claves antes de importar cualquier módulo. Las pruebas que necesitan un proveedor lo
configuran con ``monkeypatch`` y un transporte simulado.

Para una medición real deliberada: ``CONSTRUCTIQ_PRUEBAS_CON_LLM=1`` (no se usa en CI).
"""
import os

_CLAVES = ("NVIDIA_API_KEY", "GROQ_API_KEY")


def pytest_configure(config):
    if os.environ.get("CONSTRUCTIQ_PRUEBAS_CON_LLM") == "1":
        return
    os.environ["CONSTRUCTIQ_LLM"] = "none"
    for clave in _CLAVES:
        os.environ.pop(clave, None)
