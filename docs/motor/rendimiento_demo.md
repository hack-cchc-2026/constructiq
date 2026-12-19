# Rendimiento de la demo: latencia con la misma calidad (19 dic 2026)

**Objetivo:** bajar la latencia real del chat en HO-P6 (12 pisos) sin perder calidad matemática, factibilidad constructiva ni reproducibilidad.

**Cómo se midió:**
- Script: `scripts/benchmark_demo.py`, por la ruta real del chat (`SesionTerreno.recibir`), sin LLM y con datos ficticios.
- Línea base: **la misma en todas las corridas**, comprobada por `schedule_hash` (`b2a699c4…`, 9344 h).
- Máquina: 4 CPU, sin otra carga durante cada ronda; las rondas corrieron en secuencia.
- La línea «A» se midió sobre `main` sin cambios (9538893). Las demás, sobre esta rama.
- Datos crudos: `docs/motor/datos/rendimiento/*.json`.

## Fase 1: perfil (A con CP-SAT 5 s, 10/5/2, 5 días)

Punta a punta: **11,6 s**. Etapas del orquestador (s):

| Etapa | s | Nota |
|---|---|---|
| preparar (corte y eventos) | 0,22 | |
| pasivo | 0,10 | |
| A1 (optimizar) | 6,00 | portafolio 0,87 + CP-SAT 5,06 + verificación 0,03 |
| verificar | 0,03 | |
| variantes S1/S2 | 3,93 | cada una repetía compilación y portafolio (0,87 s) |
| hipótesis, Pareto, comunicar | ~0 | |
| **fuera del orquestador** (`Integracion.proponer`) | **~1,3** | `abastecimiento/sensibilidad.py`: 54 pasivos por propuesta (cProfile) |

**CP-SAT de A1**, por fase:

| Fase | Valor | Cota | Brecha | Presolve | Tiempo |
|---|---|---|---|---|---|
| Plazo | 9512 h | 8984 h | 5,6 % | **0,82 s** | 2,50 s |
| Perturbación | 306 h | — | — | **0,65 s** | 2,43 s |

- La fase de plazo **no mejora la pista** en 2,5 s.
- La de perturbación respecto de la base aprobada es la que encuentra el programa de 9344 h (recuperación completa).
- El presolve se repite en cada fase.
- `branches` y `conflicts` salen en 0 con varios workers: es lo que reporta CP-SAT en modo multihilo, no un dato del modelo.

## Fase 2: presupuesto temporal (`cp_sat_solver.solve`)

| Antes | Ahora |
|---|---|
| `_complete_hint()` con **10 s propios**, fuera del límite | Tope `hint_time_s` (por defecto 10 % del límite, máx. 1 s) y nunca más de la mitad de lo que queda; 0 lo desactiva |
| Cada fase `max(0.5, límite × parte)`: la suma podía exceder el límite | Un plazo monotónico `fin = min(t0 + límite, deadline)`; cada fase recibe su parte **de lo que queda** (lo no usado pasa a las siguientes) y nunca más que lo que queda; bajo 0,05 s la fase se omite (`SKIPPED`) |
| `stop_after_first_solution` declarado pero **no aplicado** | Se pasa a `solver.parameters` y corta la secuencia lexicográfica |
| Sin métricas por fase | `value`, `bound`, `gap`, `branches`, `conflicts`, `deterministic_time`, `time_s`, `budget_s`; `presolve_s` con `profile=True` (leído del log de CP-SAT) |

Además:
- `optimize_scenario` pasa el plazo absoluto a CP-SAT y registra los tiempos por etapa (compilar, cota, portafolio, semillas, recuperación rápida, CP-SAT, verificación).
- El orquestador registra `perfil_etapas` en la traza.
- La compilación y el portafolio se **reutilizan dentro de la corrida** para el mismo escenario (A1, S1, S2). Es el mismo cálculo determinista, así que solo ahorra tiempo.

Pruebas: `backend/motor/tests/mathematical/test_presupuesto_solver.py` (9).

## Fases 3 y 4: experimentos (5 días, 5 repeticiones)

| Variante | Qué cambia | p50 s | p95 s | Rec. completa | Búsqueda rápida | Perturbación media h |
|---|---|---|---|---|---|---|
| A_cp5 | main sin cambios (10/5/2) | 12.11 | 12.14 | 5/5 | 5 — | 302 |
| F2 | plazo monotónico + caché de portafolio (10/5/2) | 11.60 | 11.66 | 5/5 | 5 — | 301 |
| B85 | F2 + reparto 85/15 (plazo/perturbación) | 12.45 | 12.49 | 0/5 | 5 — | 4803 |
| C | recuperación rápida, pista parcial (lo que el pasivo no movió) | 11.56 | 11.61 | 5/5 | 5 UNKNOWN | 300 |
| Cstop | C, respondiendo al recuperar | 11.52 | 11.54 | 5/5 | 5 UNKNOWN | 284 |
| D | recuperación rápida, pista = base aprobada completa (sin cota) | 11.22 | 11.49 | 5/5 | 5 FEASIBLE | 622 |
| C0 | recuperación rápida sin pista | 11.64 | 11.71 | 5/5 | 5 UNKNOWN | 276 |
| Dstop | D, respondiendo al recuperar (10/5/2) | 8.24 | 8.35 | 5/5 | 5 FEASIBLE | 268 |
| Dr4 | Dstop con 4/3/1 | 5.22 | 6.19 | 5/5 | 5 FEASIBLE | 268 |
| Dr4n4 | Dr4 con portafolio de 4 órdenes | 4.61 | 5.35 | 5/5 | 5 FEASIBLE | 268 |
| E0 | Dr4, completar pista desactivado | 5.12 | 5.38 | 5/5 | 5 FEASIBLE | 268 |
| E25 | Dr4, completar pista 0,25 s | 5.09 | 5.45 | 5/5 | 5 FEASIBLE | 268 |
| E1 | Dr4, completar pista 1 s | 5.21 | 5.45 | 5/5 | 5 FEASIBLE | 268 |
| W1 | Dr4 con 1 worker | 5.16 | 5.28 | 5/5 | 5 FEASIBLE | 268 |
| W4 | Dr4 con 4 workers | 5.11 | 5.38 | 5/5 | 5 FEASIBLE | 268 |

**Lectura de los experimentos:**
- **B (85/15) empeora:** recuperación completa en 0 de 5. Quitarle tiempo a la fase de perturbación elimina justo la búsqueda que encontraba la recuperación. Se descartó; el reparto queda configurable (`phase_time_split`) y por defecto en partes iguales.
- **C (pista parcial: base aprobada solo en lo que el pasivo no movió):** UNKNOWN en 3 s, igual que sin pista (C0). Una explicación posible, no verificada: completar la pista fija las actividades no afectadas y deja poco espacio para reacomodar las afectadas.
- **D (pista = programa aprobado completo, infactible en el escenario, sin usarlo como cota):** la búsqueda dirigida (plazo ≤ el aprobado, costo incremental 0, primera solución) es **FEASIBLE en ~1,0–1,3 s**. Es la pieza clave.
- **E (tiempo para completar la pista: 0, 0,25 y 1 s) y F (1, 4 y 8 workers):** sin diferencia relevante. Con la base completa la pista es infactible y completarla falla enseguida. Con D, la primera solución la encuentra un solo worker.
- **Latencia:** está atada al presupuesto, porque las variantes consumen lo que quede. Bajarla exige responder al recuperar (`fast_recovery_stop`).

**Modo de recuperación rápida** (`EngineConfig.fast_recovery`, desactivado por defecto en el motor):
1. Antes de la búsqueda general de A1, corre una búsqueda de factibilidad con `max_makespan` igual al plazo aprobado, `budget_limit` igual al costo comprometido (costo incremental 0, sin pasar del límite vigente) y `stop_after_first_solution`.
2. La pista es la base aprobada, como `partial_hint`: orienta, pero **no acota** el plazo ni el horizonte. El pasivo atrasado no se usa como pista acotante.
3. Según el resultado de esa búsqueda:
   - **FEASIBLE:** el programa pasa por `_finalize` (verificación independiente). Después, el orquestador aplica lo de siempre: logística (veto), costos conocidos, evidencia y Pareto. Se declara **FEASIBLE, no óptimo**. Con `fast_recovery_stop` responde de inmediato; si no, la búsqueda general sigue con esa solución como pista acotante.
   - **UNKNOWN:** no se concluye nada y la búsqueda general sigue con el tiempo restante.
   - **INFEASIBLE:** queda registrado `sin_recuperacion_completa_a_costo_cero` y la búsqueda general busca la mejor recuperación parcial.
4. Nada se sustituye en segundo plano: la propuesta que se entrega es la que se revisa.

## Fase 5: validación (misma línea base)

| Atraso | Configuración | n | p50 s | p95 s | desv. s | Recuperación completa | Verificadas | Costo máx. CLP | Horas recuperadas | Perturbación media h | Violaciones | Vetos | A1 (optimizar) s p50 | Variantes s p50 | Búsqueda rápida s p50 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 5 d | A · actual, CP-SAT 5 s (10/5/2) | 5 | 12.11 | 12.14 | 0.16 | 5/5 | 5/5 | 0 | 168–168 | 302 | 0 | 0 | — | — | — |
| 6 d | A · actual, CP-SAT 5 s (10/5/2) | 5 | 11.97 | 12.14 | 0.09 | 5/5 | 5/5 | 0 | 168–168 | 352 | 0 | 0 | — | — | — |
| 10 d | A · actual, CP-SAT 5 s (10/5/2) | 5 | 12.07 | 12.53 | 0.36 | 5/5 | 5/5 | 0 | 0–48 | 563 | 0 | 0 | — | — | — |
| 20 d | A · actual, CP-SAT 5 s (10/5/2) | 5 | 12.97 | 13.33 | 0.23 | 0/5 | 5/5 | 0 | 0–0 | 6493 | 0 | 0 | — | — | — |
| 5 d | A · actual, CP-SAT 10 s (15/10/3) | 5 | 17.32 | 17.50 | 0.30 | 5/5 | 5/5 | 0 | 168–168 | 97 | 0 | 0 | — | — | — |
| 6 d | A · actual, CP-SAT 10 s (15/10/3) | 5 | 17.04 | 17.62 | 0.39 | 5/5 | 5/5 | 0 | 168–168 | 166 | 0 | 0 | — | — | — |
| 10 d | A · actual, CP-SAT 10 s (15/10/3) | 5 | 16.80 | 16.91 | 0.07 | 5/5 | 5/5 | 0 | 48–48 | 902 | 0 | 0 | — | — | — |
| 20 d | A · actual, CP-SAT 10 s (15/10/3) | 5 | 17.82 | 18.19 | 0.21 | 0/5 | 5/5 | 0 | 48–120 | 6251 | 0 | 0 | — | — | — |
| 5 d | D · 4/3/1, pista base, 4 órdenes | 20 | 5.25 | 5.60 | 0.34 | 20/20 | 20/20 | 0 | 168–168 | 268 | 0 | 0 | 1.72 | 1.37 | 1.34 |
| 5 d | **Ds3b · 10/8/1, pista base, 25 %, 4 órdenes (demo)** | 20 | 4.97 | 5.83 | 0.38 | 20/20 | 20/20 | 0 | 168–168 | 262 | 0 | 0 | 1.58 | 1.39 | 1.24 |
| 5 d | **Ds3b (demo)** | 5 | 4.75 | 5.08 | 0.16 | 5/5 | 5/5 | 0 | 168–168 | 268 | 0 | 0 | 1.46 | 1.4 | 1.18 |
| 6 d | **Ds3b (demo)** | 5 | 5.62 | 5.93 | 0.18 | 5/5 | 5/5 | 0 | 168–168 | 322 | 0 | 0 | 1.74 | 1.48 | 1.4 |
| 10 d | **Ds3b (demo)** | 5 | 11.67 | 12.12 | 0.22 | 5/5 | 5/5 | 0 | 48–48 | 966 | 0 | 0 | 8.41 | 1.2 | — |
| 20 d | **Ds3b (demo)** | 5 | 12.12 | 13.00 | 0.40 | 0/5 | 5/5 | 0 | 0–48 | 6602 | 0 | 0 | 9.8 | 0.01 | 2.06 |
| 6 d | D · 4/3/1, pista base, 4 órdenes | 5 | 4.81 | 5.29 | 0.23 | 5/5 | 5/5 | 0 | 168–168 | 322 | 0 | 0 | 1.47 | 1.33 | 1.2 |
| 10 d | D · 4/3/1, pista base, 4 órdenes | 5 | 5.90 | 6.03 | 0.09 | 5/5 | 5/5 | 0 | 0–0 | 234 | 0 | 0 | 3.35 | 0.4 | — |
| 20 d | D · 4/3/1, pista base, 4 órdenes | 5 | 5.94 | 6.08 | 0.08 | 0/5 | 5/5 | 0 | 0–0 | 6496 | 0 | 0 | 2.97 | 0.69 | 1.86 |

## Resultado

| HO-P6 +5 días | A (CP-SAT 10 s) | **Ds3b (demo)** |
|---|---|---|
| Impacto pasivo | +7 días | +7 días |
| Recuperación completa | 5/5 | **20/20** |
| Verificadas | 5/5 | **20/20** |
| Costo incremental | $0 | **$0** |
| Latencia p50 / p95 | 17,3 / 17,5 s | **4,97 / 5,83 s** |
| Estado del plazo | FEASIBLE | FEASIBLE (no demostrado óptimo) |

- **5 y 6 días:** misma calidad que A en un tercio de la latencia (p50 de 17,3 a 5,0 s), con menos perturbación que A con 5 s (262 contra 302 h).
- **Objetivo aspiracional p95 < 5 s: no alcanzado** (5,83 s con 20 repeticiones). Lo que queda:
  - ~1,3 s en `abastecimiento/sensibilidad.py`. Es código de Alexis y no se tocó; sugerencia: memorizar `passive_makespan` por (lote, fecha) o calcular la curva fuera de la ruta del chat;
  - ~1,4 s de variantes S1/S2;
  - ~1,2 s de la búsqueda rápida (incluye ~0,5 s de presolve).
- **10 días** (el pasivo no atrasa): no hay recuperación que buscar y la búsqueda general usa sus 8 s para terminar antes (+48 h), en ~11,7 s.
- **20 días:** ninguna configuración recupera todo. A con 10 s recupera 48–120 h en ~18 s. Ds3b recupera 0–48 h en ~12 s: la búsqueda rápida no encuentra nada (UNKNOWN, ~2 s) y le deja menos tiempo a la general. Es un compromiso real y queda dicho.

**Configuración de la demo** (`ConfigCalculo`): **10 / 8 / 1** con recuperación rápida, pista base, 25 % del tiempo de CP-SAT para la búsqueda (2 s de tope, frente a ~1,0–1,3 s medidos), respuesta al recuperar y portafolio de 4 órdenes. `CONSTRUCTIQ_TERRENO_RECUPERACION_RAPIDA=0` la desactiva.

## Fase 6: CI

- **`test_demo_ho_p6_con_doce_pisos` (slow, corre en CI)** es ahora funcional e independiente del hardware: línea base y CP-SAT con tiempo determinista y límites de reloj holgados. Comprueba explícitamente:
  - impacto pasivo positivo;
  - identidad de la alternativa recuperadora (la recomendada, ofrecida primero, no es el pasivo, sale de CP-SAT);
  - recuperación efectiva y costo incremental 0;
  - verificación independiente, aprobable y sin evidencia pendiente;
  - ausencia de vetos;
  - aprobación válida;
  - integridad: el programa aprobado es el de la alternativa sellado con la versión nueva (`schedule_hash`), y está en el historial y verificado. La latencia solo se imprime.
- **`test_benchmark_demo.py` (marcador `benchmark`)** mide la latencia con un umbral configurable. Queda fuera del CI y de la suite: `pytest -m benchmark -s`.
