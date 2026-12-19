# ConstructIQ-Eval

Suite de evaluación **offline y determinista** del agente de replanificación. No usa red ni APIs.

```bash
python -m constructiq.evals.runner --k 3 --ablations --out docs/eval
```

Salidas: `eval_report.md` (tablas) y `eval_results.json` (todas las ejecuciones, chequeos e invariantes).

## Qué mide

- **16 escenarios (E01–E16)** sobre edificios sintéticos de 1–2 pisos: falla de grúa, atraso de acero,
  evento sin evidencia, mensajes contradictorios, evento sin impacto, duplicado o reenvío, agente que
  intenta aprobar, inventario que cambia antes de aprobar, arrastre de eventos, rechazo con
  restricciones, LLM caído, LLM que alucina, corrección de un evento ya aplicado, falla con reintento,
  segunda contingencia y evento informado sobre una versión anterior.
- **7 invariantes** revisadas en toda propuesta (I1–I7, ver el reporte). La I1 vuelve a verificar
  cada alternativa aprobable con el verificador independiente.
- **Métricas:**
  - TSR por ejecución;
  - Pass@k y Pass^k por escenario (k semillas del motor);
  - tasa de aprobables inválidas;
  - llamadas a herramientas, incluidas las redundantes;
  - tiempos.
- **Ablaciones A–C** sobre un caso de 4 pisos (acero +150 h y grúa 100–260 h). El programa base es
  el mismo en todas.

## Resultados medidos (19-dic-2026, k=3, 48 ejecuciones)

- TSR, Pass@3 y Pass^3: **1.0**, con 720 chequeos de invariantes y 0 violaciones.
- 153 alternativas aprobables re-verificadas, 0 inválidas.
- Llamadas redundantes: había 3. Venían de consultar dos veces la misma grúa cuando dos eventos
  la afectan. Se corrigió y quedaron en 0.
- Ablaciones (n=1 por configuración, reproducible):
  - Corridas regeneradas después de corregir el programa pasivo (desplazamiento a la derecha).
    Base 3344 h; pasivo 3464 h.
  - **Sin CP-SAT** (solo heurísticas): la recomendada queda en 3464 h, igual que el pasivo.
    **Con CP-SAT** baja a 3440 h, o sea 24 h recuperadas sin costo.
  - **Sin investigación:** la misma recomendada (3440 h) y las mismas 3 alternativas. En este caso
    ninguna hipótesis exploratoria entra al Pareto, así que la ablación no muestra diferencia.
  - **Sin variantes de estabilidad:** el mismo plazo, con una alternativa menos.

## Hallazgo de reproducibilidad

Con límite por reloj (5 s, 4 hilos), CP-SAT dio tres resultados distintos en tres corridas sobre la
misma instancia de 4 pisos: 3248, 3176 y 3272 h. Con `EngineConfig.cp_deterministic_time` (tiempo
determinista más búsqueda intercalada), las tres corridas dieron 3344 h con 1 y con 4 hilos: es
reproducible, aunque con un plazo peor al mismo tiempo de pared (unos 6,5 s).

Por eso la evaluación y las ablaciones usan el modo determinista, mientras que el modo por reloj
sigue siendo el predeterminado en operación. El test está en `backend/motor/tests/test_determinism.py`.

## Límites (no sobrevender)

- Las instancias son pequeñas y sintéticas, con supuestos ficticios. **No** son datos de una obra real.
- E11 y E12 usan proveedores LLM falsos (caído y alucinador). Esto mide la **robustez del harness**
  frente a un LLM que falla o inventa, **no** la calidad de un modelo real.
- Las ablaciones son n=1, sin intervalo de confianza. Las D–F del enunciado (sin verificador, sin
  restricciones del jefe, LLM real) no se ejecutaron. El verificador no se puede desactivar por
  diseño: es un veto.
- Los tiempos dependen de la máquina.
