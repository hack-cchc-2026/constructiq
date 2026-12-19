# Capa de agente

Responsable: Benjamín. Depende de `backend/motor` (mismo paquete `constructiq`). Instalación y pruebas:
ver `backend/motor/README.md`.

| Módulo | Qué hace |
|---|---|
| `constructiq/agents/orchestrator.py` | Orquestador: monitoreo → logística → matemático → verificador → investigador → Pareto → recomendación → comunicación |
| `constructiq/agents/tools.py` | Herramientas con permisos por agente, validación de argumentos, límite de llamadas y traza |
| `constructiq/agents/tool_loop.py` | Bucle de herramientas del LLM (opcional), con respaldo determinista |
| `constructiq/agents/llm.py` | Proveedores intercambiables: ninguno (por defecto), NVIDIA (Nemotron vía NIM), Groq u Ollama, por variables de entorno |
| `constructiq/agents/logistics_port.py` | Contrato con abastecimiento (Alexis) y adaptador simulado |
| `constructiq/storage/service.py` | `ReplanningService`: programa base, eventos, propuestas, aprobación con control de versión (SQLite) |

Ningún agente aprueba, compra, contrata ni envía mensajes externos: la decisión es del jefe de obra.

## Uso mínimo

```python
from constructiq.adapters.caso_base_adapter import load_caso_base, build_from_caso_base
from constructiq.adapters.caso_base_adapter import demo_events
from constructiq.storage.service import ReplanningService

project, _, _ = build_from_caso_base(load_caso_base())
svc = ReplanningService(project)
svc.generate_baseline()
proposal = svc.submit_events(demo_events(project, at_h=80), cut_h=80)
print(proposal.summary)  # proposal.model_dump(mode="json") para la interfaz
```

## LLM (opcional)

| Variable | Uso |
|---|---|
| `CONSTRUCTIQ_LLM` | `none` (defecto), `nvidia`, `groq` u `ollama` |
| `NVIDIA_API_KEY` | credencial de NVIDIA NIM (build.nvidia.com) |
| `NVIDIA_BASE_URL` | opcional; defecto `https://integrate.api.nvidia.com/v1` (o un NIM propio) |
| `NVIDIA_CHAT_MODEL` | modelo del rol `chat`: interpretación, consultas, explicación (fase 1) |
| `NVIDIA_DECISION_MODEL` | modelo del rol `decision`: clasificación y enrutamiento (fase 2, aún sin conectar) |
| `NVIDIA_REASONING_MODEL` | modelo del rol `reasoning`: investigación compleja y multimodal (fase 3, aún sin conectar) |
| `GROQ_API_KEY`, `GROQ_MODEL` | credencial y modelo de Groq (se conserva para comparar) |
| `OLLAMA_HOST`, `OLLAMA_MODEL` | servidor y modelo de Ollama |
| `CONSTRUCTIQ_LLM_MAX_TOKENS` | tope de tokens de salida por llamada (defecto 512) |
| `NVIDIA_THINKING` | `1` deja el razonamiento de Nemotron activo; por defecto se desactiva (`chat_template_kwargs.enable_thinking=false`) |

El proveedor NVIDIA no trae un modelo por defecto: el identificador se lee de la variable del rol.
El catálogo público (`GET https://integrate.api.nvidia.com/v1/models`, consultado el 2026-12-19)
lista, entre otros, `nvidia/nemotron-3.5-bolt-e4b`, `nvidia/nemotron-3.5-lightning-30b-a3b` y
`nvidia/nemotron-3.5-decision-8b` (ver la medición más abajo: Bolt no respondió). Antes de usar otro identificador hay
que confirmarlo en ese catálogo. Que un modelo figure ahí no dice nada de su calidad en este caso. Si falta la clave o el modelo, el sistema
vuelve al respaldo determinista. Cada llamada real registra en la traza (`llm_medicion`) la latencia
y los tokens que informa el proveedor. Esas cifras son medidas, no estimadas, y todavía no hay
ninguna medición de Nemotron en este repositorio.

`ReplanningService` toma el proveedor del entorno cuando no recibe uno explícito. Cada propuesta
trae `llm_status`, que dice qué intervino:

| `estado` | Significado |
|---|---|
| `sin_llm` | cálculo matemático y reglas; no hay modelo configurado |
| `llm_activo` | el proveedor respondió y su aporte se usó (selección o redacción) |
| `respaldo_determinista` | hay proveedor, pero falló, se agotó el tiempo o su respuesta se descartó |

`llm_status` también trae los modelos que el proveedor declaró en sus respuestas, el número de
llamadas, la latencia y los tokens informados (`None` si el proveedor no los informa) y
`con_fallas`. Lo mismo aparece en `run_metrics` de la traza.

Límites de uso:

- Con presupuesto de tiempo (`time_budget_s`) y LLM activo, el cálculo usa el presupuesto menos
  `EngineConfig.llm_reserve_s` (defecto 2 s, conservando al menos la mitad). El resto queda para
  que el comunicador redacte, de modo que CP-SAT no consuma todo el plazo.
- Tras 3 fallas seguidas el proveedor queda en pausa 60 s. En ese lapso no llama a la red y la
  corrida sigue con el respaldo determinista.
- La conexión HTTP se reutiliza entre llamadas.

Las pruebas nunca llaman a un proveedor real: `conftest.py` (raíz) fija `CONSTRUCTIQ_LLM=none` y
quita las claves antes de importar, aunque la máquina tenga la clave de NVIDIA configurada. Para una
medición deliberada se usa `scripts/medir_llm.py` (o `CONSTRUCTIQ_PRUEBAS_CON_LLM=1`).

### Medición real con NVIDIA (2026-12-19)

`scripts/medir_llm.py`: dos escenarios sintéticos de 1 piso (falla de grúa y clima), 2 corridas
cada uno, tope de 30 llamadas. Cada corrida se compara con la misma sin LLM. No se guarda texto del
modelo y no es una evaluación de calidad del español ni de la redacción.

- `nvidia/nemotron-3.5-bolt-e4b`, que figura en el catálogo, **no respondió** en 4 intentos
  (tiempos de espera de 30 a 120 s), con y sin razonamiento. No hay medición de Bolt.
- `nvidia/nemotron-3.5-decision-8b` responde 404 en `/chat/completions`. Su contrato no está
  verificado y el rol `decision` sigue sin conectar.
- Se midió `nvidia/nemotron-3.5-lightning-30b-a3b`. Sin desactivar el razonamiento gasta el tope de
  tokens en `reasoning_content` y devuelve `content` vacío. El prefijo `/no_think` no lo corrige y
  `enable_thinking=false` sí.

| Lightning, 4 corridas | Antes de ajustar el arnés | Después |
|---|---|---|
| Llamadas (todas exitosas) | 28 | 23 |
| Latencia por llamada p50 / p95 / máx. | 490 / 2.118 / 2.174 ms | 469 / 1.947 / 2.504 ms |
| Tokens informados | 41.013 | 30.360 |
| Selección del investigador usada | 0 de 4 (agotaba los 6 pasos consultando) | 4 de 4 |
| Redacción usada / descartada por cifras | 0 / 4 | 2 / 2 |
| Estado `llm_status` | `respaldo_determinista` (4) | `llm_activo` (4) |
| Factibilidad o recomendada distinta de la corrida sin LLM | 0 | 0 |
| Tiempo por propuesta con LLM / sin LLM | 5,6–6,8 s / 1,3–1,4 s | 5,4–6,3 s / 1,3 s |

Ajustes del arnés entre ambas mediciones:
- en el último paso del bucle de herramientas se pide la respuesta final sin ofrecer herramientas;
- el comunicador recibe los hechos con las cantidades ocultas (`[cifra]`). Las cifras verificadas se
  agregan aparte y el filtro cualitativo sigue descartando cualquier número que el modelo escriba.

Resultados en `docs/motor/medicion_llm_nvidia_antes.json` y `docs/motor/medicion_llm_nvidia.json`.
La muestra es chica (4 corridas, 1 piso): sirve para el cableado y los órdenes de magnitud, no
para afirmar calidad.

El LLM solo interpreta, prioriza y redacta. CP-SAT, la verificación independiente, el Pareto, la
disponibilidad de materiales y la aprobación humana siguen siendo deterministas.

Las credenciales se leen solo de variables de entorno; nunca van en el código.
