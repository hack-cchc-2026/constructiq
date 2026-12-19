# Motor de planificación y replanificación

Responsable: Benjamín. Calcula programas factibles y los verifica de forma independiente.
Funciona sin LLM, sin red y sin credenciales.

## Instalar y probar

Desde la raíz del repositorio:

```bash
pip install -r requirements.txt
```

```bash
pytest
```

```bash
pytest -m slow
```

`pytest` corre las pruebas del motor y del agente (las de 22 pisos se excluyen); `pytest -m slow` corre solo las de escala.

## Módulos (`constructiq/`)

| Carpeta | Qué hace |
|---|---|
| `domain/` | Modelo canónico (Pydantic): actividades multimodo, recursos, materiales y lotes, calendario, eventos, programas, propuestas |
| `planning/` | Calendario laboral, compilación, heurística SSGS (portafolio de reglas), CP-SAT lexicográfico (plazo → costo → cambios), LNS, cotas inferiores, eventos y corte de avance, cadena crítica, capacidad |
| `materials/` | Madurez del hormigón (Nurse-Saul, Arrhenius) y curvas de resistencia. La estimación nunca autoriza descimbre |
| `optimization/` | Hipótesis como transformaciones del modelo, evaluación técnico-económica, Pareto |
| `verification/` | Verificador independiente del solver, con poder de veto |
| `adapters/` | Adaptador de `data/caso_base.json` e informe de mapeo (qué dato se usó, qué se supuso) |
| `examples/` | Oráculo pequeño, edificio sintético e instancias aleatorias para pruebas |

## Uso mínimo

```python
from constructiq.adapters.caso_base_adapter import load_caso_base, build_from_caso_base
from constructiq.planning.replanning import EngineConfig, optimize_scenario

project, report, hypotheses = build_from_caso_base(load_caso_base())
r = optimize_scenario(project, cfg=EngineConfig(cp_time_s=20))
print(r.schedule.makespan_h, r.lower_bound, r.report.passed)
```

Para replanificar con eventos y aprobación humana, usar `ReplanningService` de `backend/agente`.

## Documentación

- `docs/motor/adaptador_caso_base.md`: hallazgos del caso base y supuestos pendientes.
- `docs/motor/informe_mapeo_caso_base.md`: informe generado del mapeo.
- `docs/motor/escala_y_agente_llm.md`: resultados a escala (1 a 22 pisos) y bucle de herramientas del LLM.
