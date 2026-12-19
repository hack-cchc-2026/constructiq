# ConstructIQ

Repositorio del equipo **ConstructIQ** en el Hack 2026 CChC (18 al 20 de diciembre de 2026).

**Track:** Agentes para la obra

Agente que planifica la obra gruesa de un edificio y la replanifica ante imprevistos. Propone planes (rápido, equilibrado y económico), explica el impacto en días y pesos, y nunca ejecuta solo: el jefe de obra aprueba o ajusta.

## Del brief al jefe de obra

**Arquitectura propuesta.** El brief y el plan del software de planificación definen la obra, sus partidas, recursos, plazos y presupuesto. El jefe de obra reporta imprevistos por voz desde el chat, y el ERP aporta stock y despachos. El mismo flujo genera el plan inicial y evalúa imprevistos sobre la última versión aprobada. El orquestador elige qué especialistas consultar según la información que falta.

```mermaid
flowchart TD
    VZ["Jefe de obra · audio o mensaje por WhatsApp o chat"]
    MSP["Software de planificación · MS Project, Primavera P6, Excel, Last Planner"]
    ERP["ERP y compras · API, Excel o CSV"]
    B["Brief y datos de la obra"]
    E["Avance, clima o despachos"]
    subgraph H["Harness · permisos, límites y trazabilidad"]
        subgraph CX["Conectores de entrada"]
            CV["Canal de terreno · voz a texto"]
            CM["Conector de planificación · leer el plan"]
            CE["Conector ERP · solo lectura"]
        end
        CV --> M["Agente de monitoreo · normaliza a DisruptionEvent"]
        CM --> I["Agente de entrada"]
        I --> O["Orquestador"]
        M --> O
        O --> L["Agente logístico"]
        O --> P["Agente de planificación"]
        O --> D["Agente documental y de materiales"]
        CE -->|Stock, compras y despachos| L
        L -->|Stock y entregas| S["Estado versionado de la obra"]
        P -->|Partidas y recursos| S
        D -->|Evidencia vigente| S
        S --> A["Agente matemático · escenarios"]
        A --> C["CP-SAT · calcular planes"]
        C --> V{"¿Hay planes verificados?"}
        V -->|Sí| F["Pareto · plazo, costo y cambios"]
        F --> R["Agente de decisión · explicar alternativas"]
        V -->|No| X["Informar bloqueo y datos faltantes"]
        CO["Conector de planificación · escribir en el mismo formato"]
    end
    VZ --> CV
    MSP --> CM
    ERP --> CE
    B --> I
    E --> M
    R -->|Por el chat| J{"Jefe de obra"}
    X -->|Por el chat| K["Jefe de obra revisa el bloqueo"]
    J -->|Pide ajustes| O
    J -->|Rechaza| N["Conservar programa vigente"]
    J -->|Aprueba| T{"¿Autorización y versión vigentes?"}
    T -->|Sí| U["Registrar decisión y exportación pendiente"]
    T -->|No| O
    U --> CO
    CO --> VX{"¿Exportación verificada?"}
    VX -->|Sí| EX["Plan actualizado en su propio software"]
    VX -->|No| RX["Reintentar o avisar sincronización pendiente"]
    EX --> G["Vista gerencia · indicadores con semáforo"]
    classDef human fill:#fef3c7,stroke:#b45309,color:#451a03
    classDef engine fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef outcome fill:#dcfce7,stroke:#15803d,color:#14532d
    classDef integ fill:#f3e8ff,stroke:#7c3aed,color:#3b0764
    class J,K,VZ human
    class A,C,V,F engine
    class U,EX,G outcome
    class CV,CM,CE,CO integ
```

El **harness** controla qué datos y herramientas puede usar cada agente, limita los reintentos y registra cada decisión. Si falta evidencia crítica, se solicita una aclaración. El verificador comprueba precedencias, disponibilidad de recursos y presupuesto antes de comparar alternativas.

**Ejemplo de replanificación.** Si se retrasa el acero, logística comprueba si el stock cubre la partida. Si alcanza y las reservas futuras quedan cubiertas, se conserva el programa. Si hay déficit, el agente matemático compara esperar el despacho con reordenar actividades. El jefe de obra ve los días recuperables, el sobrecosto en CLP y las partidas que cambiarían antes de decidir.

## Integraciones

**ConstructIQ se conecta a lo que la constructora ya usa: no reemplazamos su planificación ni su ERP, los mantenemos vivos.** Cada sistema externo entra por un conector que lo traduce a los contratos del motor (`Project` para el estado de la obra y `DisruptionEvent` para los imprevistos), así que el motor no cambia aunque cambie el software del cliente. Sumar un software nuevo es escribir un conector, sin tocar el motor. Los conectores viven dentro del harness, así que cada uno tiene sus permisos y límites, y todo lo que entra o sale queda registrado.

| Conector | Sistemas | Qué entra | Qué sale | Estado hoy |
|---|---|---|---|---|
| Planificación | MS Project, Primavera P6, Excel, Last Planner | Tareas, dependencias y recursos | El plan actualizado en el mismo formato | Propuesta. Objetivo para la demo: XML de MS Project |
| ERP y compras | Cualquier ERP vía API, Excel o CSV | Stock, compras y despachos | Nada: es solo lectura | Puerto logístico en la rama del motor y abastecimiento en el PR #3. ERP real: hoja de ruta |
| Canal de terreno | WhatsApp o chat web | Audio o texto del jefe de obra | Propuesta corta y confirmación con un toque | Propuesta. Objetivo para la demo: chat web. Necesita el normalizador de eventos |

Cada conector acepta tres niveles: subir un archivo (cero TI), leer una carpeta o correo con exportes, o conectarse por API. El detalle está en [docs/integraciones.md](docs/integraciones.md).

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
