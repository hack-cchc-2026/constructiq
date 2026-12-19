# Capa de agente

Responsable: Benjamín. Depende de `backend/motor` (mismo paquete `constructiq`). Instalación y pruebas:
ver `backend/motor/README.md`.

| Módulo | Qué hace |
|---|---|
| `constructiq/agents/orchestrator.py` | Orquestador: monitoreo → logística → matemático → verificador → investigador → Pareto → recomendación → comunicación |
| `constructiq/agents/tools.py` | Herramientas con permisos por agente, validación de argumentos, límite de llamadas y traza |
| `constructiq/agents/tool_loop.py` | Bucle de herramientas del LLM (opcional), con respaldo determinista |
| `constructiq/agents/llm.py` | Proveedores intercambiables: ninguno (por defecto), Groq u Ollama, por variables de entorno |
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
| `CONSTRUCTIQ_LLM` | `none` (defecto), `groq` u `ollama` |
| `GROQ_API_KEY`, `GROQ_MODEL` | credencial y modelo de Groq |
| `OLLAMA_HOST`, `OLLAMA_MODEL` | servidor y modelo de Ollama |

Las credenciales se leen solo de variables de entorno; nunca van en el código.
