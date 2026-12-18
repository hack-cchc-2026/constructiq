# ConstructIQ

Repositorio del equipo **ConstructIQ** en el Hack 2026 CChC (18 al 20 de diciembre de 2026).

**Track:** Agentes para la obra

Agente que planifica la obra gruesa de un edificio y la replanifica ante imprevistos. Propone planes (rápido, equilibrado y económico), explica el impacto en días y pesos, y nunca ejecuta solo: el jefe de obra aprueba o ajusta.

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
