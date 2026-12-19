# Informe de entrega: motor, harness y evaluación (Benjamín)

Rama `claude/cool-bell-gcgers`, a partir de `main` en `8517631`. Se midió el 19-dic-2026. La suite
tiene 171 pruebas que pasan (las 2 de escala, marcadas `slow`, quedan fuera), y CI en GitHub
Actions pasa en verde.

## Problemas corregidos

| Problema | Archivo | Severidad | Corrección | Evidencia de prueba | Riesgo residual |
|---|---|---|---|---|---|
| El evento de una propuesta reemplazada o rechazada se perdía | `storage/service.py` | Alta | Registro de eventos (RECEIVED, OPEN, NEEDS_EVIDENCE, APPLIED) que arrastra los eventos abiertos | `test_event_ledger.py`, E09 | El registro de eventos del puente de Alexis vive en su escenario |
| Dos ventanas de grúa se marcaban como contradictorias | `planning/events.py` | Media | Los tipos acumulativos no se comparan entre sí | `test_event_validation.py` | — |
| Se podía aprobar directo al motor con inventario obsoleto | `abastecimiento/puerto.py`, `integracion.py` | Alta | `state_version()` del puerto; la aprobación vence si cambió | `test_aprobacion_directa.py`, E08 | — |
| Un agente o el LLM podía figurar como aprobador | `service.py`, `harness.py` | Alta | `human_actor` y `APPROVED`/`REJECTED` solo humanos | `test_harness.py`, E07 | La identidad humana no se autentica: corresponde a la API |
| Sin máquina de estados explícita ni auditoría | `agents/harness.py` | Media | `RunTracker` con 22 estados y transiciones registradas | `test_harness.py`, invariante I5 | Las propuestas que el puente marca `SUPERSEDED` no lo registran en el harness |
| El pasivo era peor que el vigente sin ningún evento | `planning/replanning.py` | Alta (falso "hay que replanificar") | Si el vigente sigue factible, el pasivo es el vigente | `test_determinism.py`, demo paso 12 | — |
| CP-SAT no era reproducible (3176–3272 h en 3 corridas) | `cp_sat_solver.py` | Media | `cp_deterministic_time` | `test_determinism.py` | El modo determinista da peor plazo al mismo tiempo (3344 h); en operación queda el modo por reloj |
| El LLM podía redactar cifras o probabilidades inventadas | `agents/orchestrator.py` | Alta | `ungrounded_claims` descarta la redacción | `test_harness.py`, E12 | Es un filtro léxico: no detecta una afirmación falsa sin números |
| El turno extendido mostraba 0 CLP como si fuera un costo | `orchestrator.py` | Media | `cost_known=False` más un riesgo explícito | Demo paso 4 | Falta la tarifa de horas extra en los datos |
| Consultas logísticas repetidas | `orchestrator.py` | Baja | Una consulta por lote o recurso | Eval: 3 → 0 redundantes | — |

## Estado

- **Qué funciona:**
  - el ciclo completo evento → validación → pasivo → CP-SAT → verificación → hipótesis → Pareto →
    aprobación humana → aplicación → conciliación;
  - idempotencia, correcciones, reintentos y reinicio;
  - restricciones del jefe de obra;
  - LLM opcional con respaldo.
- **Qué se probó:**
  - 171 pruebas;
  - ConstructIQ-Eval: 16 escenarios × 3 semillas, 48 de 48, con 720 chequeos de invariantes y 0
    violaciones;
  - demo de 12 pisos con abastecimiento real (`Integracion`).
- **Métricas:** `docs/eval/eval_report.md` y `docs/demo/README.md`.
- **Simulado:**
  - los proveedores LLM de E11/E12 y del paso 13 de la demo;
  - los supuestos del caso base (esperas, costos evitables, premios);
  - el inventario de la demo.
- **Pendiente:**
  - tokens reales por corrida, porque los proveedores no los informan;
  - ablaciones D–F;
  - recuperación de documentos con vigencia temporal (P1);
  - una API común con el FastAPI de Alexis;
  - pruebas metamórficas del motor.
- **Depende de Alexis:**
  - en `preparar`, `deficit_kg is None` debe ir a `pendientes`;
  - falta el hormigón de losa;
  - copiar `runs` o la traza al marcar `SUPERSEDED`.
- **Depende de Ignacio:**
  - mostrar en el panel `Proposal.trace` (tabla 4.4 de `arquitectura_agente.md`) y los estados;
  - que el normalizador complete `base_version`.
- **Validar con mentores:** los supuestos ficticios del caso base y el criterio de aprobabilidad de
  las hipótesis.
- **Riesgos al integrar:**
  - ~~`Integracion` modifica `motor.proposals` y `motor._proposal_projects` directamente~~: desde
    la corrección del veto único usa `register_external_proposal` y `proposal_projects`;
  - cualquier cambio de nombres en `ReplanningService` rompe el puente, aunque las pruebas
    conjuntas en `backend/abastecimiento` lo detectan.

## Actualización tras la auditoría independiente (19-dic-2026)

| Problema | Archivo | Severidad | Corrección | Evidencia | Riesgo residual |
|---|---|---|---|---|---|
| Rama desactualizada respecto de main (PR #6) y del PR #7 | merge | Alta | Merge de `main` y de `integracion/harness-terreno` (PR #7 más el guardia de aprobación y el presupuesto compartido) | 240 pruebas pasan, más la prueba lenta de 12 pisos | El PR #7 de Ignacio sigue abierto: al fusionarlo hay que cerrarlo o rebasarlo |
| Las cuadrillas del JSON no cambiaban las capacidades | `adapters/caso_base_adapter.py` | Alta | Se interpretan como total o por especialidad; el supuesto explícito tiene prioridad | `test_calibracion.py` | — |
| Desfase entre pisos incompatible con los datos (19 días contra 8) | Datos y supuestos | Alta | `capacity_cycle_bound`, `crews_needed` y el script de calibración. Se encontró además la cota de grúa: 10 días | `docs/motor/calibracion_constructiva.md` | **Requiere a los mentores**: no se cambió ningún dato |
| Prueba de 12 pisos con 5 días residuales | Presupuesto de la demo | Media | Se midió: con 5 s quedan 5 días (3 de 3); con 30 s, 0 días (3 de 3). La prueba lenta usa presupuesto medio | `tiempo_vs_calidad.json` | El default de la demo de Ignacio sigue en 5 s |
| Veto logístico solo en la ruta del puente | `service.py`, `integracion.py` | Alta | `register_approval_guard` (tu rama experimental) | `test_comparacion.py::test_veto_material_antes_de_su_llegada` | El guardia es uno solo por servicio |

Sigue pendiente, y es del equipo: `data/caso_base.json` declara que conserva cantidades y duraciones
del edificio real. Hay que reemplazarlas por valores sintéticos antes de la entrega.
