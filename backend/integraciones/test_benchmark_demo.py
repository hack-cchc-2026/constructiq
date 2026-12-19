"""Benchmark de latencia de la demo (marcador ``benchmark``: no corre en CI ni en la suite).

La latencia depende del hardware: aquí se mide y se compara con un umbral configurable, nunca en
las pruebas funcionales. Correr con:

    pytest -m benchmark -s backend/integraciones/test_benchmark_demo.py

Variables: CONSTRUCTIQ_BENCH_REPS (5), CONSTRUCTIQ_BENCH_P95_S (umbral de p95, 8 s), y las de
ConfigCalculo (CONSTRUCTIQ_TERRENO_*). Para el benchmark completo con línea base congelada y tiempos
por etapa: scripts/benchmark_demo.py.
"""
import os
import statistics
import time

import pytest

from .api import nueva_sesion
from .config import ConfigCalculo
from .reporte import MensajeTerreno


@pytest.mark.benchmark
def test_latencia_de_la_demo_con_doce_pisos():
    calculo = ConfigCalculo.desde_entorno()
    reps = int(os.environ.get("CONSTRUCTIQ_BENCH_REPS", "5"))
    umbral = float(os.environ.get("CONSTRUCTIQ_BENCH_P95_S", "8"))
    tiempos, recuperadas = [], 0
    for k in range(reps):
        sesion = nueva_sesion(motor_cfg=calculo.motor_cfg(), time_budget_s=calculo.time_budget_s)
        t0 = time.perf_counter()
        chat = sesion.recibir(MensajeTerreno(mensaje_id=f"B{k}", remitente="jefe_obra",
                                             texto="El hormigón del piso 6 viene atrasado 5 días"))
        tiempos.append(time.perf_counter() - t0)
        if chat.alternativas and chat.alternativas[0].dias_atraso == 0:
            recuperadas += 1
    tiempos.sort()
    p95 = tiempos[max(0, round(0.95 * (len(tiempos) - 1)))]
    print(f"\nlatencia p50 {statistics.median(tiempos):.2f} s, p95 {p95:.2f} s; "
          f"recomendada con 0 días en {recuperadas}/{reps}")
    assert p95 <= umbral
