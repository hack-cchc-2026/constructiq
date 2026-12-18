# ConstructIQ

Repositorio del equipo **ConstructIQ** en el Hack 2026 CChC (18 al 20 de diciembre de 2026).

**Track:** Agentes para la obra

Agente que planifica la obra gruesa de un edificio y la replanifica ante imprevistos. Propone planes (rápido, equilibrado y económico), explica el impacto en días y pesos, y nunca ejecuta solo: el jefe de obra aprueba o ajusta.

## Del brief al jefe de obra

**Arquitectura propuesta.** El brief define la obra, sus partidas, recursos, plazos y presupuesto. El mismo flujo genera el plan inicial y evalúa imprevistos sobre la última versión aprobada. El orquestador elige qué especialistas consultar según la información que falta.

```mermaid
flowchart TD
    B["Brief y datos de la obra"] --> I["Agente de entrada"]
    E["Avance, clima o despachos"] --> M["Agente de monitoreo"]
    subgraph H["Harness · permisos, límites y trazabilidad"]
        I --> O["Orquestador"]
        M --> O
        O --> L["Agente logístico"]
        O --> P["Agente de planificación"]
        O --> D["Agente documental y de materiales"]
        L -->|Stock y entregas| S["Estado versionado de la obra"]
        P -->|Partidas y recursos| S
        D -->|Evidencia vigente| S
        S --> A["Agente matemático · escenarios"]
        A --> C["CP-SAT · calcular planes"]
        C --> V{"¿Hay planes verificados?"}
        V -->|Sí| F["Pareto · plazo, costo y cambios"]
        F --> R["Agente de decisión · explicar alternativas"]
        V -->|No| X["Informar bloqueo y datos faltantes"]
    end
    R --> J{"Jefe de obra"}
    X --> K["Jefe de obra revisa el bloqueo"]
    J -->|Pide ajustes| O
    J -->|Rechaza| N["Conservar programa vigente"]
    J -->|Aprueba| T{"¿Autorización y versión vigentes?"}
    T -->|Sí| U["Registrar y aplicar una sola vez"]
    T -->|No| O
    classDef human fill:#fef3c7,stroke:#b45309,color:#451a03
    classDef engine fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef outcome fill:#dcfce7,stroke:#15803d,color:#14532d
    class J,K human
    class A,C,V,F engine
    class U outcome
```

El **harness** controla qué datos y herramientas puede usar cada agente, limita los reintentos y registra cada decisión. Si falta evidencia crítica, se solicita una aclaración. El verificador comprueba precedencias, disponibilidad de recursos y presupuesto antes de comparar alternativas.

**Ejemplo de replanificación.** Si se retrasa el acero, logística comprueba si el stock cubre la partida. Si alcanza y las reservas futuras quedan cubiertas, se conserva el programa. Si hay déficit, el agente matemático compara esperar el despacho con reordenar actividades. El jefe de obra ve los días recuperables, el sobrecosto en CLP y las partidas que cambiarían antes de decidir.

## Estructura

```
constructiq/
├── data/                 # Caso base (caso_base.json: Brisas de Costa Laguna)
├── backend/
│   ├── motor/            # Motor de optimización y frente de Pareto (Benjamín)
│   ├── agente/           # Capa de agente y reglas de bloqueo (Benjamín)
│   └── abastecimiento/   # Eventos e imprevistos de logística (Alexis)
├── frontend/             # Interfaz: las 4 pantallas de la demo (Ignacio)
└── docs/                 # Contratos, notas de mentoría y guion de la demo
```

## Cómo trabajamos

- Cada uno trabaja en su rama: `motor`, `agente`, `abastecimiento`, `interfaz`.
- Para juntar cambios, Pull Request a `main`.
- **Domingo 06:00: code freeze.** Después de esa hora solo entran arreglos de bugs que rompan la demo.
- **Domingo 09:00: entrega del repo.**

## Fuente de los datos

Mancilla, A. (2021). *Planificación y ejecución del proyecto Edificio Brisas de Costa Laguna*. Memoria de título, Universidad de Chile (CC BY-NC-ND).
