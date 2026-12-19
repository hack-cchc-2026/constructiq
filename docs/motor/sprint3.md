# Sprint 3: consolidación, monotonía, agente logístico y latencia

Rama `claude/cool-bell-gcgers`. Parte de #18 (que contiene #23 y #24) y de #21 (abastecimiento de
Alexis, que contiene #20). Cada cifra indica el comando o el archivo de datos que la respalda. Lo que
no se midió aparece como pendiente.

## Arquitectura

```mermaid
flowchart LR
  T[Terreno: chat o voz] --> N[Normalizador de reportes]
  N -->|ambiguo| Q[Pregunta al jefe de obra]
  N --> AB[Abastecimiento: lotes, inventario, sensibilidad]
  AB -->|ACTIVITY_DELAY activity_id, not_before_h, supply_lot_id| EV[Validación y conciliación de eventos]
  EV --> OR[Orquestador]
  subgraph Motor
    OR --> PA[Pasivo A0: serial o por_recurso]
    OR --> RR[Recuperación rápida CP-SAT]
    RR -->|no recupera| CS[CP-SAT general]
    OR --> VAR[Variantes S1/S2: inmediatas o diferidas]
    OR --> HY[Investigador: hipótesis]
    PA & RR & CS & VAR & HY --> VER[Verificador independiente]
    VER --> PAR[Pareto y recomendación]
  end
  OR -.lectura.-> LG[get_supply_context / get_minimum_dispatch]
  LG -.-> AB
  PAR --> PR[Propuesta PROPOSED con huella]
  PR --> CH[Canal: texto breve y política adaptativa]
  CH -->|el jefe lo pide| AMP[Análisis ampliado: propuesta nueva, mejora_de]
  PR -->|aprobación humana| AP[Aprobación: veto logístico y versión]
  LLM[Nemotron, opcional] -.redacción cualitativa.-> CH
```

El LLM solo redacta. Si su borrador contiene cifras o decisiones, se descarta
(`qualitative_violations`). No puede aprobar, y ninguna ruta aprueba descimbre ni liberaciones
estructurales.

## F1–F3: consolidación

| PR | Head | CI | Fusión en main |
|---|---|---|---|
| #23 HO-P6 | cf081d5 (merge de main con #19 y #22) | verde | 7c7c316 |
| #24 perf | 82bb207 (merge de #23) | verde | f12b347 |
| #18 Nemotron | 6c3d749 (merge de #24) | verde | fbb78ff |
| #21 abastecimiento | b03c9a5 (incluye #20, que GitHub cerró como fusionado) | verde; la combinación con main se verificó en el CI de #25 (mismo árbol) | b665c3b |

Conflictos semánticos resueltos en esas fusiones:

1. **`a1_recibe_cp_time`.** El plazo global también limita a A1. Ahora exige
   `time_budget_s ≥ cp_time_s + 1,5 s` previos y, con LLM activo, descuenta la reserva una sola vez
   (`ConfigCalculo.calculo_s`).
2. **Nota del canal.** Con recuperación rápida ya no dice "sin tiempo para CP-SAT". Dice que es la
   primera solución factible y verificada que no atrasa el término a costo cero, y que no está
   demostrado que sea la de menor perturbación ni el plazo mínimo.

La configuración por defecto es Ds3b: 10 / 8 / 1, recuperación rápida, share 0,25, stop y 4 órdenes.
`CONSTRUCTIQ_TERRENO_RECUPERACION_RAPIDA=0` la desactiva. La 10,5 / 7 / 2 de Ignacio queda como
referencia de benchmark en el README.

## F4: monotonía del pasivo

Ver [monotonia_pasivo.md](monotonia_pasivo.md). En resumen, el SGS serial no es monótono: HO-P6
tiene 10 pares no monótonos y AC-P6, 21. La causa es que reordena dentro de un recurso compartido.
`order="por_recurso"` es monótono y está probado con hypothesis, pero es más pesimista. **Las
referencias de Alexis solo coinciden con serial**, así que serial sigue por defecto. Esa decisión
queda para el equipo.

## F5–F6: política adaptativa y latencia

- **Modo interactivo (por defecto).** Responde con la primera propuesta verificada.
- **Política adaptativa.** `politica_adaptativa` sugiere el análisis ampliado cuando el pasivo atrasa
  el término y además se cumple una de estas condiciones:
  - no hay alternativa aprobable;
  - queda atraso residual;
  - la búsqueda rápida terminó en UNKNOWN o INFEASIBLE con residual;
  - se difirieron variantes.

  No usa umbrales de un caso específico.
- **Análisis ampliado.** Endpoint `POST /terreno/analisis_ampliado`. Usa `ConfigCalculo.exhaustivo()`:
  ≥15 s, CP-SAT ≥10 s, hipótesis ≥3 s, sin cortar en la primera solución y con las variantes calculadas.
  Produce **otra propuesta**:
  - con `mejora_de` apuntando a la original;
  - con su propia identidad y huella;
  - sin reemplazar la original (`supersede_previous=False`); ambas quedan PROPOSED.

  Aprobar una deja vencida a la otra por versión. Nunca hay una sustitución silenciosa.

### Latencia

Base congelada (12 pisos), HO-P6 a 5 días, `CONSTRUCTIQ_LLM=none`, 5 repeticiones por variante.
Comando: `scripts/benchmark_demo.py`. Datos en `datos/sprint3/diferir_variantes.json`.

| Variante | p50 | p95 | Recuperación completa | Verificadas |
|---|---|---|---|---|
| Ds3b | 5,36 s | 5,70 s | 5/5 | 5/5 |
| Ds3b + `defer_variants` | **3,63 s** | **3,71 s** | 5/5 | 5/5 |

Las dos variantes se midieron en la misma corrida. En otra corrida anterior, Ds3b dio p50 4,39 s:
el ruido de la máquina es de alrededor de 1 s, así que vale la comparación dentro de una corrida y
no entre corridas.

**El objetivo p95 < 5 s no se declara cumplido.** Con el diferimiento, en esta máquina y para este
caso, p95 queda por debajo, pero no se midió en el equipo de la demo ni con LLM.

`defer_variants` queda **desactivado por defecto** (`CONSTRUCTIQ_TERRENO_DIFERIR_VARIANTES=1` lo
activa). Al diferir, la respuesta rápida pierde S1. En HO-P6 de 6 pisos, S1 tiene el mismo término
que A1 y menor perturbación, así que omitirla es una decisión de producto. Cuando se difiere:

- queda la decisión `variantes_diferidas` en la traza;
- la política sugiere el análisis ampliado, que sí las calcula.

Perfil por etapa en esta base (corrida anterior, p50 4,39 s):

| Etapa | Tiempo |
|---|---|
| Orquestador | 2,95 s |
| Variantes | 1,31 s |
| Optimizar | 1,28 s |
| Preparar | 0,15 s |
| Pasivo | 0,09 s |
| Fuera del orquestador | ~1,44 s |

Lo que corre fuera del orquestador es la ficha de abastecimiento: `Sensibilidad.lote` evalúa la curva
día a día, con 54 llamadas a `passive_makespan` de unos 20 ms cada una (el pasivo mide 19,9 ms y
compilar, 2,5 ms). Es código de Alexis y ya tiene caché por revisión. La curva no se puede cortar con
bisección porque el pasivo serial no es monótono (F4). La reducción posible queda por coordinar con él.

## F7: Nemotron A/B/C

HO-P6 a 5 días con la base congelada. Comando: `scripts/medir_llm_chat.py`, con tope de llamadas por
corrida. Datos en `datos/sprint3/llm_abc.json`.

| | A: sin LLM, 10 s (5 reps) | B: Nemotron, 10 s (3 reps) | C: Nemotron, 12 s (3 reps) |
|---|---|---|---|
| p50 / p95 | 4,49 / 4,60 s | 7,83 / 9,91 s | 7,88 / 11,41 s |
| Estado LLM | sin_llm | respaldo_determinista 3/3 | llm_activo 1, respaldo 2 |
| Borradores descartados | — | 3 | 2 (1 usado) |
| Latencia del proveedor | — | 2,8–5,4 s | 2,3–7,0 s |
| Tokens por corrida | — | ~840 | ~830 |

- La reserva se aplicó una sola vez por corrida.
- En todas las corridas se mantuvieron la recuperación, la verificación, el costo 0 y la coincidencia
  entre chat y motor: el LLM no alteró resultados matemáticos.
- Con 3 repeticiones no hay base estadística para decidir. Solo es una indicación.

**Configuración.** El modelo del entorno, `nvidia/nemotron-3.5-bolt-e4b`, agotó el tiempo
(ReadTimeout de 20 s). Las mediciones usan `nvidia/nemotron-3.5-lightning-30b-a3b`, que respondió
en 522 ms en una llamada acotada. La variable de entorno no se cambió.

## F8–F10: agente logístico, eventos y despacho mínimo

**Herramientas de solo lectura.** `get_supply_context(supply_lot_id)` y
`get_minimum_dispatch(supply_lot_id)` delegan en `ws.logistics`.

- Si el puerto no implementa el método, devuelven `{"disponible": false, "motivo": …}`. Nunca
  inventan valores.
- La caché se guarda por proyecto, versión, huella del aprobado, `state_version()` del puerto,
  método y argumentos. Sin `state_version` no hay caché.
- `evidence_refs` no existe todavía en `minimum_dispatch` de #21. Se mantiene compatible: si viene
  como `None` vale el comportamiento antiguo.

**Identidad de `ACTIVITY_DELAY`.** La clave es (tipo, `activity_id`, `supply_lot_id`).
`reconcile_activity_delays` decide así:

| Caso | Decisión |
|---|---|
| Duplicado exacto | rige el primero |
| Actualización posterior (mayor `effective_h`) | rige la más reciente |
| Mismo `effective_h` con distinto valor | contradicción, a revisión (`detect_contradictions`) |
| Lotes distintos sobre una actividad (materiales obligatorios) | rige el máximo |
| Mismo `alternative_group` (proveedores excluyentes) | rige el mínimo |

Cada decisión queda en la traza (`conciliacion_evento`).

**Despacho mínimo.** Se consume de #21 y se expone por herramienta. Pendiente:

- despacho parcial como hipótesis del investigador, que sigue condicionada a la confirmación del
  proveedor;
- comparación de opciones.

**Reporte "atrasado 0 días".** Ya no cae: se pregunta si se atrasa o si ya llegó.

## F11–F12

**Pendiente:**

- contrato de interfaz Pydantic versionado;
- eventos de progreso SSE;
- campo de respuesta verbal para Azure Speech.

**Matriz de pruebas cubierta en esta rama:**

- HO-P6 (`test_ho_p6.py`, más 5 y 20 días en el análisis ampliado);
- AC-P6 14/21 (barrido);
- atraso 0;
- dos lotes por actividad, proveedores alternativos, duplicados y actualizaciones;
- propuesta vencida o desconocida en el análisis ampliado;
- aprobación cruzada entre la propuesta interactiva y la ampliada;
- puerto logístico sin método y caché por versión de estado;
- reserva de LLM y respaldo determinista.

**Falta:** grúa y clima (no hay PR de Ignacio), concurrencia y reintentos de herramientas.

Suite completa (`pytest -m "not benchmark"`): 403 pasaron, 2 fallaron y 1 se omitió. Los 2 fallos:

1. Un límite de 600 caracteres del chat que rompió mi línea de sugerencia. Corregido; tras el
   arreglo, `backend/integraciones/` da 134 pasaron y 1 omitida.
2. `test_sensibilidad::test_restricciones_del_jefe_de_obra…` (de Alexis), intermitente, también
   en el CI de #25. Causa encontrada: en la ficha (`comparacion._ejecucion`), una hipótesis sin
   cotización que además excedía el tope del jefe de obra mostraba solo «Falta …» y perdía el motivo
   del tope. Que quedara sobre el tope dependía del término que CP-SAT encontrara con tiempo
   limitado. Corregido (se informan ambos motivos), con una prueba determinista que falla sin el
   arreglo.

## Riesgos

- **P0:** decidir la política del pasivo (serial frente a `por_recurso`), porque cambia las cifras de
  referencia de abastecimiento.
- **P1:** el modelo Nemotron configurado en el entorno no responde. Hay que cambiar la variable o
  dejar el LLM desactivado en la demo.
- **P1:** la latencia depende de la máquina, con ruido de ~1 s entre corridas. Hay que medir en el
  equipo de la demo.
- **P2:** avisar a Alexis del arreglo mínimo en `comparacion._ejecucion` (su archivo).
- **P2:** la sensibilidad cuesta ~1,4 s por propuesta. Contrato de interfaz y SSE pendientes.

## Guion de demo (HO-P6, 12 pisos)

1. El jefe de obra escribe "El hormigón del piso 6 viene atrasado 5 días".
2. ConstructIQ responde en unos 4–5 s:
   - sin reorganizar, el término se atrasa 7 días (168 h);
   - opción 1, una reprogramación verificada, recupera el término vigente a costo 0;
   - la nota aclara que es la primera solución verificada y no está demostrado que sea la de menor
     perturbación.
3. Con la variante diferida, se ofrece el análisis ampliado. El jefe lo pide y llega una propuesta
   nueva que no reemplaza a la anterior.
4. El jefe aprueba una opción. La otra queda vencida por versión.
5. Se muestra la traza: eventos, pasivo, recuperación rápida, verificador y veto logístico.

## Respuesta a la auditoría del Sprint 3

| Hallazgo | Estado | Cambio | Prueba (falla sin el cambio) |
|---|---|---|---|
| P0.1: herramientas logísticas no invocadas por el orquestador | Corregido | `Orchestrator._consultar_abastecimiento`: con eventos que traen `supply_lot_id`, el agente logístico consulta `get_supply_context` una vez y `get_minimum_dispatch` una vez por lote. Es solo lectura: queda en la traza (`despacho_minimo`, `contexto_abastecimiento`) y no cambia restricciones ni cifras. Si el puerto no implementa el contrato o falla, se registra y el cálculo sigue. Costo medido de la etapa: 1–2 ms. | `test_agente_logistico.py::test_el_orquestador_consulta_el_despacho_minimo…` (E23) |
| P0.2: un evento reemplazado reaparecía tras aprobar | Corregido | Nuevo estado `SUPERSEDED` con `superseded_by` en el registro de eventos. Un evento reemplazado por la conciliación sigue OPEN y ligado a la propuesta; el reemplazo se confirma solo al aprobar. Si la propuesta se rechaza, ambos quedan abiertos y se vuelven a conciliar. Reenviar un evento SUPERSEDED no lo resucita. | `test_event_ledger.py::test_actualizacion_reemplazada_no_reaparece_tras_aprobar`, `::test_si_se_rechaza_la_propuesta_el_reemplazo_no_se_confirma` (E17) |
| P0.3: una contradicción desaparecía en un grupo alternativo | Corregido | Orden: contradicciones sobre los eventos tal como llegan → conciliación solo de los no conflictivos. Además, `reconcile_activity_delays` no reduce al mínimo un grupo con dos hechos del mismo lote. | `test_event_ledger.py::test_reportes_incompatibles_con_grupo_alternativo_van_a_revision`, `test_eventos_actividad.py::test_proveedores_alternativos_con_hechos_incompatibles…` (E18) |
| P0.4: motivos ocultos en la ficha (fallo de CI) | Corregido (e357d89) | `comparacion._ejecucion` informa la evidencia faltante y el tope del jefe de obra | `test_comparacion.py::test_falta_evidencia_y_fuera_del_tope…` |
| Análisis ampliado sin las restricciones del jefe | Corregido | `ReplanningService.proposal_constraints` guarda las restricciones con que se calculó cada propuesta (`submit_events`, `replan` y `register_external_proposal`). El análisis ampliado las vuelve a aplicar en los dos caminos (evento directo y abastecimiento). | `test_analisis_ampliado.py::test_ampliado_conserva_las_restricciones…` (E21) |

**Sobre los proveedores alternativos.** `alternative_group` lo declara abastecimiento. El motor lo trata como intercambiabilidad ya acreditada (técnica y comercial). No la infiere.

**Política pasiva entre motor y abastecimiento (E28).** `sensibilidad.py` llama al pasivo con el orden por defecto (`serial`), sin leer `EngineConfig.passive_order`. Mientras el valor por defecto sea `serial`, los dos coinciden. Si se adopta `por_recurso`, hay que propagarlo a la sensibilidad (archivo de Alexis) antes de cambiar el valor por defecto.

**Conflictos con #27 y #28 (resueltos).** #28 se fusionó a main y #25 se actualizó sobre ella. #27 (rama `integraciones/ajustar-analisis`, 557ed86) se fusionó en #25 conservando la autoría de sus commits:
- `_con_calculo(resumen_base, calculo, base, *, resultado=None, modo="interactivo", mejora_de=None)`: la firma de #27 más el `Resultado` estructurado, el modo y `mejora_de` de #25. Las propuestas recalculadas por «Ajustar» o «Hipótesis» heredan el `Resultado` de la original para la política adaptativa.
- El análisis ampliado reutiliza las restricciones registradas por `replan(constraints=)` o `Integracion.proponer(constraints=)` y copia las `condiciones` de la propuesta original a la nueva.
- `test_gerencia.py` (de #27) fallaba de forma intermitente: el CP-SAT puede dejar un piso unas horas tarde y la gerencia redondea a días (`atraso_dias > 0`), pero la prueba contaba cualquier atraso positivo. La prueba ahora aplica el mismo redondeo que la gerencia; no se relajó la aserción.
- Prueba E21 por el flujo real: grúa → «Ajustar» con tope de 500 mil → análisis ampliado, que conserva el tope y las condiciones.

**Pendiente de la auditoría:**
- evals E19, E20, E22 y E24–E27;
- repeticiones y semillas en la evaluación final;
- explicación del LLM entregada después del resultado matemático, sin bloquear la interfaz.
