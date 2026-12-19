# Contrato del objeto `analisis` (chat de terreno ↔ motor y orquestador)

Para: Benjamín (motor y orquestador). De: integraciones (chat de terreno).

El chat va a mostrar debajo de cada propuesta un panel «Ver análisis del agente»: qué agentes y herramientas intervinieron, qué restricciones encontraron, qué verificaron, qué alternativas evaluaron y descartaron, el frente de Pareto, el estado del solver y los costos por alternativa. Este documento fija el objeto JSON que arma integraciones para ese panel y separa:

- **Existe**: el dato ya está en la `Proposal` o en su `trace`, y se indica dónde.
- **Integraciones**: lo calcula integraciones con datos que ya existen (abastecimiento, veto, reporte del chat). No te pide nada.
- **Pedido**: falta en el motor o en el orquestador. Está en la sección [Pedidos](#pedidos) al final, numerado.

Regla del chat: lo que no esté calculado se muestra «Sin dato». No se estima ni se rellena.

## Dónde vive

`GET /terreno/propuesta/{propuesta_id}/analisis` devuelve el objeto. Integraciones lo arma a partir de:

- `motor.proposals[id]`: la `Proposal`, con `alternatives`, `trace` y `summary`.
- `Integracion.fichas[id]` y `Integracion.veto_logistico(propuesta)`: la ficha de abastecimiento y el veto único del PR #17.
- `Integracion.sensibilidad`: la holgura por lote.
- El `Resultado` del normalizador: la evidencia del mensaje de terreno.

## Objeto

Ejemplo con la propuesta real de HO-P2 atrasado 20 días (caso base de 2 pisos). Las cifras son de una corrida.

```json
{
  "propuesta_id": "PR-1a2b3c4d",
  "origen": "abastecimiento",
  "estado_corrida": "PROPOSED",
  "ruta": ["MONITORING", "EVENT_DETECTED", "INTERPRETING", "READY", "SIMULATING", "OPTIMIZING",
           "VERIFYING", "INVESTIGATING", "VERIFYING", "PROPOSED"],
  "actividad": [
    {"orden": 1, "tipo": "herramienta", "agente": "monitoreo", "nombre": "get_project_state",
     "estado": "ok", "inicio": "2026-12-19T16:06:09.1+00:00", "duracion_ms": 3.1, "resumen": {}},
    {"orden": 5, "tipo": "herramienta", "agente": "matematico", "nombre": "run_cp_sat",
     "estado": "ok", "inicio": "…", "duracion_ms": 1856.0,
     "resumen": {"makespan_h": 1784, "lower_bound_h": 1784, "heuristic_makespan_h": 1808,
                 "cpsat_status": "FEASIBLE"}},
    {"orden": 9, "tipo": "decision", "agente": "investigador", "nombre": "sin_mejoras",
     "estado": null, "inicio": null, "duracion_ms": null,
     "resumen": {"detail": "ninguna hipotesis mejora el plazo"}}
  ],
  "restricciones": [
    {"tipo": "suministro", "detalle": "HO-P2 no se puede usar antes del 22 abr", "fuente": "abastecimiento"},
    {"tipo": "cadena_critica", "causas": {"PRECEDENCE": 2, "RESOURCE": 6, "RELEASE": 1},
     "recursos": {"enf": 2, "grua": 2, "mol": 1, "hor": 1}, "lotes": {}, "fuente": "investigador"},
    {"tipo": "jefe_obra", "detalle": "costo incremental <= 800.000 CLP", "fuente": "ajuste"}
  ],
  "verificaciones": [
    {"programa": "A1", "aprobado": true, "chequeos": ["coverage", "modes_durations_calendar", "mode_coupling",
     "precedences", "resources_sweep", "materials"], "violaciones": [], "plazo_recalculado_h": 1784}
  ],
  "alternativas": [
    {"id": "A1", "nombre": "Reprogramación verificada", "plazo_h": 1784, "termino": "2027-05-14",
     "atraso_residual_dias": 8, "recupera_dias": 2, "costo_clp": 0, "costo_conocido": true,
     "cambios": 22, "perturbacion": 1218, "aprobable": true, "exploratoria": false,
     "evidencia_faltante": [], "dominada": false, "recomendada": true, "riesgos": []}
  ],
  "descartadas": [
    {"id": "S1", "motivo": "Mismo programa que A1", "fuente": "chat (duplicada)"},
    {"id": "H-crew-enf", "motivo": "No mejora el plazo (G_H = 0); falta cotizacion_subcontrato",
     "fuente": "investigador"},
    {"id": "A2", "motivo": "MUR4 parte el 10 abr y HO-P2 llega el 22 abr", "fuente": "veto_logistico"}
  ],
  "pareto": {"ejecutable": ["A1"], "exploratorio": [],
             "puntos": [{"id": "A0", "plazo_h": 1832, "costo_clp": 0, "cambios": 22, "perturbacion": 1356}]},
  "solver": {"estado": "FEASIBLE", "tiempo_s": 1.86, "cota_inferior_h": 1784, "brecha": 0.0,
             "objetivos": ["makespan", "cost", "disruption"], "fase_detenida_por_tiempo": null},
  "tiempos": {"solver_s": 8.0, "total_s": 10.5, "llamadas_herramientas": 9, "fallidas": 0},
  "investigador": {"activado": true, "atraso_residual_h": 192,
                   "hipotesis": [{"id": "H-crew-enf", "G_H": 0, "prima_clp": 0, "faltante": ["cotizacion_subcontrato"]}],
                   "detencion": "ninguna hipotesis mejora el plazo"},
  "utilizacion": null,
  "costos": [
    {"id": "A0", "atraso_residual_dias": 10, "sobrecosto_directo_clp": 0, "costo_atraso_clp": null,
     "costo_total_incremental_clp": null, "riesgo_logistico": "alto: HO-P2 sin holgura",
     "partidas_modificadas": 22}
  ],
  "fundamentos": {"objetivo": "…", "restricciones": ["…"]}
}
```

## Campos

### Actividad y tiempos

| Campo | Fuente | Estado |
|---|---|---|
| `ruta`, `estado_corrida` | `trace[type=run_metrics].path` y `.state` | Existe |
| `actividad[]` de herramientas: agente, nombre, estado, inicio, duración, resumen | `trace[type=tool]`: `agent`, `tool`, `status`, `timestamp`, `duration_ms`, `summary` | Existe |
| `actividad[]` de decisiones: agente, acción, detalle | `trace[type=decision]` | Existe, sin hora (pedido 3) |
| `actividad[]` de transiciones del harness | `trace[type=transition]`: `from_state`, `to_state`, `actor`, `condition`, `result`, `timestamp` | Existe |
| `tiempos.solver_s`, `total_s`, `llamadas_herramientas`, `fallidas` | `trace[type=run_metrics]`: `solver_time_s`, `wall_time_s`, `tool_calls`, `failed_tool_calls` | Existe |
| Progreso mientras calcula | No hay forma de seguir la corrida desde fuera (ver pedido 1) | Pedido |

### Restricciones y verificaciones

| Campo | Fuente | Estado |
|---|---|---|
| Restricciones de suministro (lote, no antes de) | `restricciones_suministro` de abastecimiento y la ficha | Integraciones |
| Cadena crítica: causas, recursos y lotes activos | `trace[decision=restricciones_activas]` (`causes`, `resources`, `lots`, `sample`) | Existe, solo si se activó el investigador (pedido 6) |
| Restricciones del jefe de obra | `trace[decision=restricciones_jefe_obra]` (`detalle`, `no_interpretado`) | Existe |
| Validación de eventos | `trace[decision=validacion]` (`status`, `issues`) | Existe |
| Verificación independiente por programa | `trace[tool=verify_schedule].summary`: `passed`, `checks`, `violations`, `recomputed_*` | Existe, sin decir qué programa se verificó (pedido 4) |

### Alternativas, descartes y Pareto

| Campo | Fuente | Estado |
|---|---|---|
| Plazo, costo, cambios, perturbación, aprobable, exploratoria, evidencia faltante, dominada, riesgos | `Alternative`: `makespan_h`, `cost_clp`, `n_changes`, `disruption`, `approvable`, `exploratory`, `missing_evidence`, `dominated`, `risks` | Existe |
| Costo conocido | `Alternative.economics.cost_known` (solo se escribe cuando es `False`) | Existe |
| Recupera y atraso residual | `recovered_h`, `residual_delay_h` | Existe |
| Descartadas por veto logístico | `Integracion.veto_logistico(propuesta)` | Integraciones |
| Descartadas por duplicadas o no ejecutables según la ficha | `canal.opciones` y la ficha | Integraciones |
| Hipótesis evaluadas que no mejoran | `trace[decision=hipotesis_evaluada]` con `G_H <= 0` | Existe |
| Frente ejecutable y exploratorio | `trace[decision=frente]`: `non_dominated`, `exploratorio` | Existe |

### Solver

| Campo | Fuente | Estado |
|---|---|---|
| Estado, tiempo, cota inferior y brecha de cada alternativa | `Alternative.schedule`: `solver_status`, `solve_time_s`, `lower_bound_h`, `gap` | Existe (el pasivo trae `HEURISTIC` y `gap` nulo) |
| Objetivos lexicográficos | `schedule.metrics["objectives"]` | Existe |
| Detalle por fase (plazo, costo, perturbación): estado y si se cortó por tiempo | `run_cp_sat.summary.engine_trace` llega truncado como `"<list 5>"` | Pedido 2 |
| Motivo de detención del investigador | `trace[decision=detencion].reason` («tiempo de calculo agotado», «recuperacion suficiente») y `sin_mejoras` | Existe |

### Costos y riesgos por alternativa

| Campo | Fuente | Estado |
|---|---|---|
| Sobrecosto directo | `Alternative.cost_clp` / `economics.premium_clp` | Existe |
| Atraso residual | `residual_delay_h` | Existe |
| Costo del atraso | Días × `CONSTRUCTIQ_COSTO_DIARIO_CLP` o `budget.daily_avoidable_cost_clp`; «Sin dato» si falta | Integraciones |
| Costo total incremental | Sobrecosto más costo del atraso; «Sin dato» si falta uno | Integraciones |
| Riesgo logístico | Holgura por lote de `Integracion.sensibilidad` y veto; nunca supuesto | Integraciones |
| Partidas modificadas | `n_changes` | Existe |
| Dependencias de proveedores, supuestos y evidencia pendiente | Ficha de abastecimiento y `missing_evidence` | Integraciones |

### Utilización y Gantt

| Campo | Fuente | Estado |
|---|---|---|
| Gantt antes y después por piso | `original_schedule` y `alternative.schedule` (integraciones agrupa por piso) | Integraciones |
| Utilización de cuadrillas y grúa por alternativa | No se entrega | Pedido 5 |

### Fundamentos matemáticos

El texto sale del docstring de `cp_sat_solver.py`, para no inventarlo:

- **Modelo:** MRCPSP con calendarios en OR-Tools CP-SAT.
- **Objetivo:** lexicográfico en este orden: plazo, luego costo, luego perturbación. La perturbación es D = Σ w·|inicio − inicio de referencia|, en horas laborales.
- **Restricciones principales:**
  - precedencias con desfase;
  - recursos acumulativos con capacidad más unidades adicionales con costo fijo;
  - calendario semanal laboral;
  - actividades indivisibles dentro de una ventana;
  - inventario de materiales no negativo (lotes liberados y consumos);
  - liberación no antes de la llegada del material.

Si cambia la formulación, conviene que el motor exponga este texto (pedido 7) para que el panel no quede desactualizado.

## Ajuste conversacional y diagnóstico sin mejora

Lo que integraciones va a usar tal como está:

- **`parse_feedback(texto)`** produce `FeedbackConstraints`: `forbid_kinds`, `max_incremental_cost_clp`, `max_makespan_h` y `unparsed`. El monto lo lee `ajuste.interpretar` (pedido 8). El chat dice lo que no se entendió («No entendí: …») en vez de adivinarlo.
- **`ReplanningService.replan(constraints=...)`** recalcula con los eventos abiertos del motor principal. Sirve para los eventos directos (grúa, clima).
- **Hipótesis a pedido:** el chat no tiene cómo pedir «evalúa la cuadrilla adicional». Mientras tanto, usa `replan` con `forbid_kinds` = todos los tipos menos el elegido, para que el investigador se concentre en ese tipo. Funciona solo si esa hipótesis está entre las candidatas que el orquestador deriva de la cadena crítica y si el atraso residual supera la tolerancia (pedido 6). Por eso el chat solo habilita esos tipos (`Orchestrator.propose_hypotheses` sobre `restricciones_activas`), da más `time_budget_s` a la corrida del botón para que el investigador alcance a evaluar, y responde el motivo real si no lo hizo. Cuando se fusione el #25, `/analisis_ampliado` puede reemplazar ese recálculo.

## Pedidos

Ordenados por prioridad para el Hito 3. Ninguno bloquea la primera versión del panel: mientras falten, el panel muestra «Sin dato» o la actividad completa al terminar.

1. **Progreso durante el cálculo.** El `Orchestrator` se crea dentro de `submit_events` y su `ToolRegistry` y `RunTracker` no son visibles hasta que termina. Pedido: un callback opcional en `submit_events`/`replan` (`on_progress(evento: dict)`), llamado en cada `_go` (transición) y en cada `ToolRegistry.call` (inicio y fin, con agente, herramienta, estado y duración). Con eso el chat consulta `GET /terreno/progreso/{mensaje_id}` cada segundo y muestra solo pasos reales. Sin él, el chat muestra la actividad completa al terminar.
2. **Detalle del CP-SAT por fase.** En `trace`, el resumen de `run_cp_sat` trae `engine_trace` truncado como `"<list 5>"` (resumen del registro). Pedido: incluir la lista completa con, por fase lexicográfica, el objetivo, el estado (`OPTIMAL` o `FEASIBLE`), el tiempo, la cota y si se cortó por el límite de tiempo. Es lo que permite decir «tiempo de cálculo agotado» para la reprogramación principal.
3. **Hora de las decisiones.** `Decision.t` existe, pero `Orchestrator.trace()` no la incluye. Pedido: agregar `timestamp` a cada decisión, para ordenar la actividad con herramientas y transiciones.
4. **Qué programa verificó cada `verify_schedule`.** El resumen trae `passed`, `checks` y `recomputed_*`, pero no `schedule_key`. Está en `args`, pero conviene en el resumen. También conviene que las alternativas de hipótesis registren su verificación en la traza.
5. **Utilización de cuadrillas y grúa por alternativa.** Pedido: en `schedule.metrics`, la utilización por recurso (horas usadas ÷ horas disponibles en el horizonte, y el pico) calculada por el motor, que conoce las demandas por modo. Integraciones podría derivarla, pero duplicaría la lógica de modos y calendarios.
6. **Hipótesis a pedido y cadena crítica siempre.** Pedido:
   - en `ReplanningService`, `evaluate_hypothesis(proposal_id, kind)`, o un `FeedbackConstraints.require_kinds`, para que los botones del chat («cuadrilla adicional», «proveedor alternativo», «despacho anticipado», «turno extendido») evalúen esa hipótesis aunque no esté entre las primeras `max_hypotheses`;
   - registrar `restricciones_activas` también cuando el investigador no se activa. Hoy solo aparece si el atraso residual supera la tolerancia.
7. **Fundamentos del modelo.** Pedido: una función o constante del motor con el objetivo y las restricciones en texto (lo que hoy está en el docstring de `cp_sat_solver.py`), para mostrarlo sin copiarlo.
8. **`parse_feedback` con montos hablados.** **Resuelto en integraciones** (`backend/integraciones/ajuste.py`, sin tocar `feedback.py`). Benjamín puede corregirlo en el motor cuando pueda; `test_parse_feedback_sigue_leyendo_mal_los_miles` avisará cuando ya no haga falta. Hallazgos:
   - «hasta 800 mil» se interpreta como 800 CLP, porque se pierde «mil»;
   - «no puedo gastar más de 800 mil» queda sin interpretar, porque no reconoce «gastar» ni «más de»;
   - tampoco reconoce «millones» ni «800 lucas».
   Pedido: reconocer «mil» y «millones», y los verbos «gastar», «no más de», «más de».
   Arreglo en integraciones: antes de `parse_feedback`, `ajuste.interpretar` saca el monto y la intención de tope con reglas propias («800 mil», «800.000», «$800.000», «2 millones», «1,5 millones», «un millón», «no puedo gastar más de X», «hasta X», «máximo X», «tope de X», «presupuesto de X») y arma `FeedbackConstraints` con `max_incremental_cost_clp` en pesos. `parse_feedback` se encarga del resto (sin cuadrilla, sin horas extra…), sobre el texto sin el fragmento del monto. Misma regla anti-invención del reporte: el monto sale de un fragmento del texto; si es ambiguo («como 800», «hasta $800», dos topes) se pregunta. El chat muestra la condición aplicada («Recalculé con costo adicional ≤ $800.000»).
9. **Ajuste de propuestas de material (con Alexis).** **Resuelto en el PR #21**: `Integracion.proponer(constraints=...)` los pasa a `escenario.submit_events` y los conserva en la reevaluación. El canal recalcula con él el ajuste y los botones de hipótesis, y quitó el respaldo que aplicaba las condiciones a lo ya calculado. Contexto original: las propuestas de material no salen del motor principal. `Integracion.proponer` calcula en un `ReplanningService` aparte, con las restricciones de suministro como `release_h`, y luego registra la propuesta en el motor. Por eso `motor.replan(constraints=...)` no tiene esos eventos ni esas restricciones. El pedido era que `Integracion.proponer` aceptara `constraints` y los pasara a `escenario.submit_events`. La aprobación respeta las mismas restricciones.
