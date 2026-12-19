# Arquitectura del motor y del agente de replanificación

Este documento cubre lo que construye Benjamín (motor matemático, harness y evaluación). Los
contratos de integración están en la sección 4; complementan `docs/integraciones.md`, el documento
de Ignacio, y no lo reemplazan.

## 1. Componentes

```mermaid
flowchart LR
  subgraph Fuentes
    T["Canal de terreno<br/>(Ignacio)"]
    AB["Abastecimiento<br/>(Alexis: Integracion, puerto)"]
    API["API / panel"]
  end
  subgraph Agente["Capa de agente (backend/agente)"]
    SVC["ReplanningService<br/>registro de eventos, propuestas,<br/>aprobacion, versiones"]
    ORQ["Orchestrator<br/>monitoreo, logistico, matematico,<br/>verificador, investigador, pareto, comunicador"]
    H["Harness<br/>RunTracker: estados y transiciones"]
    REG["ToolRegistry<br/>permisos por agente y traza"]
    LLM["LLM opcional<br/>(solo elige del catalogo y redacta)"]
  end
  subgraph Motor["Motor (backend/motor)"]
    EV["planning/events<br/>validar, congelar, aplicar"]
    OPT["replanning<br/>SSGS + CP-SAT + LNS"]
    VER["verification<br/>verificador independiente (veto)"]
    ECO["optimization<br/>economia, Pareto"]
  end
  T -->|DisruptionEvent| SVC
  AB -->|DisruptionEvent ACTIVITY_DELAY| SVC
  AB -. LogisticsPort .-> REG
  API --> SVC
  SVC --> ORQ --> REG
  ORQ --> H
  REG --> EV & OPT & VER & ECO
  ORQ -. opcional .-> LLM
```

Principios:
- Las cifras las calcula el motor y las verifica el verificador independiente.
- El LLM solo puede elegir hipótesis del catálogo derivado de los datos y redactar. Si su redacción
  trae cifras que no están en el texto verificado, o lenguaje de aprobación, se descarta
  (`ungrounded_claims`).
- Aprobar o rechazar es siempre una decisión humana.

## 2. Harness: estados de una ejecución

`backend/agente/constructiq/agents/harness.py`. Una transición que el mapa `ALLOWED` no contempla
lanza `IllegalTransition`. `APPROVED` y `REJECTED` exigen un actor `human:<usuario>`; además, el
servicio rechaza usuarios `agent:`, `llm`, `system`, `bot` o `auto` (`human_actor`).

```mermaid
stateDiagram-v2
  [*] --> MONITORING
  MONITORING --> EVENT_DETECTED
  EVENT_DETECTED --> INTERPRETING
  EVENT_DETECTED --> NO_ACTION: ya aplicado
  INTERPRETING --> READY
  INTERPRETING --> NEEDS_EVIDENCE
  INTERPRETING --> NEEDS_CONFIRMATION
  INTERPRETING --> ESCALATED: contradiccion
  READY --> SIMULATING
  SIMULATING --> NO_ACTION: programa vigente sigue factible
  SIMULATING --> OPTIMIZING
  OPTIMIZING --> INFEASIBLE
  OPTIMIZING --> VERIFYING
  VERIFYING --> INVESTIGATING: atraso residual
  INVESTIGATING --> VERIFYING
  VERIFYING --> PROPOSED
  PROPOSED --> PENDING_APPROVAL
  PENDING_APPROVAL --> APPROVED: solo humano
  PENDING_APPROVAL --> REJECTED: solo humano
  PENDING_APPROVAL --> SUPERSEDED
  PENDING_APPROVAL --> EXPIRED: cambio version o estado externo
  APPROVED --> APPLIED
  APPLIED --> SYNC_PENDING: hay suscriptores
  APPLIED --> MONITORING
  SYNC_PENDING --> MONITORING: sincronizado
```

Desde cualquier estado se puede pasar a `FAILED` por un error interno. En ese caso el evento queda
`RECEIVED` y se puede reintentar.

Cada transición (`TransitionRecord`) registra:
- `run_id`, `trace_id`, `project_id`;
- `from_state` y `to_state`;
- `action`, `actor`, `condition`, `result`;
- `evidence_ids`, `event_ids`, `proposal_id`, `project_version`;
- `timestamp` en UTC.

## 3. Flujo con abastecimiento

```mermaid
sequenceDiagram
  participant B as Bodega/Compras
  participant I as Integracion (Alexis)
  participant S as ReplanningService
  participant O as Orchestrator
  participant J as Jefe de obra
  B->>I: AtrasoDespacho / Corte de inventario
  I->>I: preparar(): sin evidencia => requiere_confirmacion
  I->>S: escenario.submit_events(ACTIVITY_DELAY...)
  S->>O: handle(): validar, pasivo, CP-SAT, verificar, hipotesis, Pareto
  O-->>S: Proposal (PROPOSED) + traza + transiciones
  S-->>I: propuesta con revision (version, hoy, novedades, cortes)
  J->>I: aprobar(propuesta, alternativa)
  I->>I: revision cambio? => vencida
  I->>S: approve(): snapshot de estado externo igual? => APPROVED, APPLIED
  S-->>I: on_project_changed / conciliar()
```

## 4. Contratos para integrar

### 4.1 `DisruptionEvent` (lo único que acepta el orquestador)

Campos:
- `id`, `type`, `effective_h` (horas calendario desde el inicio del proyecto);
- `magnitude`;
- `evidence` (referencias, nunca contenido secreto);
- `confidence` entre 0 y 1;
- `base_version` opcional: la versión del proyecto sobre la que se informó. Si no coincide con la
  vigente, el evento queda en `NEEDS_CONFIRMATION`;
- `source`, `description`.

Un evento sin evidencia, o con confianza menor que 0,6, queda en `NEEDS_EVIDENCE`.

| `type` | `magnitude` obligatoria |
|---|---|
| `SUPPLY_DELAY` | `lot_id` y (`new_arrival_h` o `delay_h`) |
| `RESOURCE_UNAVAILABLE` | `resource_id`, `start_h`, `end_h` |
| `ACTIVITY_DELAY` | `activity_id`, `not_before_h` |
| `DURATION_CHANGE` | `activity_ids` y (`factor` o `new_duration_h`) |
| `CERTIFICATE_MISSING` / `CERTIFICATE_RECEIVED` | `lot_id`, `certificate` |
| `BUDGET_CHANGE` | `limit_clp` o `committed_clp` |
| `WEATHER` | `resource_ids`, `start_h`, `end_h` |
| `PROGRESS_UPDATE` | `activity_id`, `progress` |

Idempotencia (`ReplanningService.submit_events`):
- El mismo `id` con el mismo contenido (huella sha256 sin `received_at`) devuelve la misma propuesta
  pendiente, o `NO_ACTION_NEEDED` si ya está aplicado.
- El mismo `id` con contenido distinto:
  - si el evento aún no se aplicó, lo reemplaza (`evento_corregido`);
  - si ya se aplicó, va a `MANUAL_REVIEW` (`correccion_bloqueada`).
- Los eventos de propuestas reemplazadas o rechazadas siguen abiertos y se recalculan junto con los
  nuevos.
- Si el cálculo falla, el evento no queda marcado.
- Tras un reinicio (`ReplanningService.resume`), las propuestas pendientes quedan `EXPIRED` y sus
  eventos siguen abiertos.

### 4.2 `LogisticsPort` (Alexis)

Métodos de lectura: `material_stock`, `supplier_status`, `purchase_orders`, `quality_certificates`.
Hay dos métodos opcionales:
- `state_version() -> str`. Si existe, la aprobación exige que no haya cambiado desde el cálculo; si
  cambió, la propuesta queda `EXPIRED`. `PuertoAbastecimiento` ya lo implementa.
- `on_project_changed(project, schedule)`. Se llama tras aprobar, con el programa nuevo.

También se puede registrar cualquier fuente con `register_state_source(nombre, fn)`.

### 4.3 Decisiones humanas

- `approve(proposal_id, alternative_id, user)`. Falla con `StaleProposalError` si la versión o el
  estado externo cambiaron, o si la alternativa no es aprobable. Falla con `PermissionDeniedError`
  si `user` no es una persona.
- `reject(proposal_id, user, reason, category)`. `category` es una de COST, RESOURCE, SAFETY,
  CONTRACT, DATA, STABILITY, PREFERENCE u OTHER.
- `replan(cut_h, constraints=parse_feedback(texto))` recalcula con las restricciones del jefe de
  obra (Loop 1): hipótesis prohibidas, tope de costo y plazo máximo. Lo que el parser no entiende
  queda en `constraints.unparsed` y se muestra; no se adivina.

### 4.4 Para el panel (Ignacio)

`Proposal.trace` es una lista de diccionarios con un campo `type`:

| `type` | Campos útiles |
|---|---|
| `decision` | `agent`, `action`, `detail` |
| `tool` | `tool`, `agent`, `args`, `ok`, `status`, `error_code`, `duration_ms`, `timestamp`, `run_id`, `redundant`, `summary` |
| `transition` | `from_state`, `to_state`, `actor`, `action`, `condition`, `result`, `evidence_ids`, `timestamp`, `run_id` |
| `run_metrics` | `path`, `tool_calls`, `failed_tool_calls`, `redundant_tool_calls`, `llm_steps`, `solver_time_s`, `wall_time_s` |

- `service.transitions(proposal_id)` devuelve las transiciones, incluidas las posteriores a la
  propuesta (aprobación, aplicación, sincronización).
- Estados de `Proposal.status` que el panel debe distinguir: `PROPOSED`, `NEEDS_EVIDENCE`,
  `MANUAL_REVIEW`, `NO_ACTION_NEEDED`, `INFEASIBLE`, `APPROVED`, `REJECTED`, `SUPERSEDED`, `EXPIRED`.
- `Alternative.economics["cost_known"] == False` marca una hipótesis sin cotización: su 0 CLP
  **no** es un costo.
- Los tokens LLM no se miden hoy porque los proveedores no los informan. No mostrar estimaciones
  como si fueran medidas.

## 5. Pendientes que dependen de otros

- **Alexis:**
  - en `Integracion.preparar`, `cobertura_lote['deficit_kg'] is None` (inventario desconocido)
    sigue y genera eventos; debería ir a `pendientes`;
  - el hormigón solo cubre muros, así que el ejemplo de losa no queda cubierto;
  - las propuestas que `Integracion` marca `SUPERSEDED` no registran esa transición en el harness.
    La traza queda en `PENDING_APPROVAL`, aunque la propuesta no se puede aprobar.
- **Ignacio:** representar en el panel la tabla 4.4 y el diagrama de estados. El normalizador de
  terreno debe completar `base_version` con la versión que vio el usuario.
- **Mentores:** validar los supuestos del caso base (esperas de fraguado, costos evitables diarios,
  premios de despacho), que son ficticios.
