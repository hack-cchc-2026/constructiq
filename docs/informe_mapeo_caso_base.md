# Informe de mapeo: caso_base.json

Estado global: **NEEDS_CONFIRMATION** {'READY': 7, 'NEEDS_CONFIRMATION': 11}

| Campo original | Campo normalizado | Valor original | Valor normalizado | Unidades | Confianza | Supuesto | Fuente | Estado |
|---|---|---|---|---|---|---|---|---|
| demo.pisos_tipo | floors | 12 | 12 |  | 1.00 |  | Simplificamos a 12 pisos tipo para que la demo sea manejable. Cantidades y durac | READY |
| (calendario) | calendar |  | Lunes a viernes 08:00-16:00 |  | 1.00 | calendario ficticio configurable (seccion 11) |  | NEEDS_CONFIRMATION |
| partidas_por_ciclo[].dias | ExecutionMode.duration_h |  |  | dia laboral -> h productivas | 0.85 | 1 dia laboral = 8 h productivas segun calendario |  | NEEDS_CONFIRMATION |
| cantidades_por_piso_tipo.hormigon_muros_m3 | Activity.quantity (hormigonado) | 141.6 |  | m3 -> m3 | 0.90 |  | Presupuesto, partida 20.101.03C: 1.132,9 m3 pisos 15 a 22 / 8 | READY |
| cantidades_por_piso_tipo.hormigon_losas_m3 | Activity.quantity (hormigonado) | 94.9 |  | m3 -> m3 | 0.90 |  | Presupuesto, partida 20.101.05C: 758,9 m3 / 8 | READY |
| cantidades_por_piso_tipo.hormigon_vigas_m3 | Activity.quantity (hormigonado) | 23.5 |  | m3 -> m3 | 0.90 | vigas se hormigonan con la losa | Presupuesto, partida 20.101.04C: 188,1 m3 / 8 | READY |
| cantidades_por_piso_tipo.acero_kg | MaterialUsage(acero) | 29000 |  | kg -> kg | 0.70 | reparto entre grupos proporcional al volumen de hormigon (cuantia uniforme, consistente con la estimacion de la fuente) | ESTIMADO: 265,7 m3 por piso x 109 kg/m3 (892.388 kg / 8.172 m3 del presupuesto) | NEEDS_CONFIRMATION |
| secuencia_piso_tipo.muros.ciclos_por_piso | sectores muros | 5 | 5 |  | 1.00 |  | Anexo CL, programa contractual (ciclo tipo) y sección 3.3.2 | READY |
| secuencia_piso_tipo.losas.ciclos_por_piso | sectores losas | 3 | 3 |  | 1.00 |  | Anexo CL, programa contractual (ciclo tipo) y sección 3.3.2 | READY |
| (no informado) espera post-hormigonado muros | desfase/curado |  | 24 |  -> h continuas | 0.50 | supuesto ficticio del enunciado (seccion 8); mezclas alternativas por madurez |  | NEEDS_CONFIRMATION |
| (no informado) espera post-hormigonado losas | desfase/curado |  | 48 |  -> h continuas | 0.50 | supuesto ficticio del enunciado (seccion 8); mezclas alternativas por madurez |  | NEEDS_CONFIRMATION |
| (no informado) enlace entre pisos | Precedence |  |  |  | 0.70 | muros del piso f+1 inicia tras losas del piso f (curado) |  | NEEDS_CONFIRMATION |
| recursos.cuadrillas | Resource(CREW) | 4 | 4 tipos x 1 |  | 0.60 | una cuadrilla por especialidad | SUPUESTO: validar con mentores | NEEDS_CONFIRMATION |
| recursos.gruas | Resource(grua) | 1 | 1 |  | 1.00 |  | Sección 3.2.3.2 | READY |
| (no informado) uso de grua por partida | ResourceUsage(offset,dur) |  |  |  | 0.50 | izajes especificos (seccion 8), no toda la actividad |  | NEEDS_CONFIRMATION |
| recursos.proveedores_hormigon | Resource(SUPPLY) | 2 | 2 |  | 0.70 | un despacho simultaneo por proveedor |  | NEEDS_CONFIRMATION |
| (no informado) primas de mezclas/proveedor | incremental_cost_clp |  | B 8000/m3, acelerante 12000/m3, HRI 25000/m3 |  | 0.30 | primas ficticias; requieren cotizacion |  | NEEDS_CONFIRMATION |
| (no informado) despachos/lotes de acero | MaterialLot |  |  |  | 0.00 | sin lotes: inventario no restringe hasta integrar el modulo de abastecimiento |  | NEEDS_CONFIRMATION |

## Datos no utilizados por el motor

| Campo | Motivo | Estado |
|---|---|---|
| cantidades_por_piso_tipo.hormigon_escalas_m3 | escalas no figuran en la secuencia del ciclo tipo | NEEDS_CONFIRMATION |
| cantidades_por_piso_tipo.moldaje_muros_m2 | informativo: las duraciones vienen dadas en dias | READY |
| cantidades_por_piso_tipo.moldaje_losas_m2 | informativo: las duraciones vienen dadas en dias | READY |
| secuencia_piso_tipo.losas.nota | nota textual: Los ciclos de losa siguen a los ciclos de muro del mismo piso. Las vigas se hormigonan con la losa. | READY |
| recursos.montacargas | no modelado como restriccion en esta version | NEEDS_CONFIRMATION |
| recursos.moldaje | no modelado como restriccion en esta version | NEEDS_CONFIRMATION |
| precios_unitarios_uf | sin valor UF informado no se convierten a CLP (UF 2012, referencia relativa) | MISSING_DATA |
| rendimientos | contexto/validacion: no se usa para calibrar parametros | READY |
| resultado_real | contexto/validacion: no se usa para calibrar parametros | READY |
| imprevistos_reales_para_la_demo | contexto/validacion: no se usa para calibrar parametros | READY |
| validacion | contexto/validacion: no se usa para calibrar parametros | READY |

## Opciones convertidas en hipotesis (mecanismo explicito, sin factores de dias)

- `segunda_cuadrilla_moldaje` -> `add_crew`: factor_dias=0.85 y factor_costo=1.06 NO se aplican; el efecto lo calcula el motor
- `hormigon_con_acelerante` -> `material_option`: factor_dias=0.9 y factor_costo=1.04 NO se aplican; el efecto lo calcula el motor
- `turno_extendido` -> `extended_shift`: factor_dias=0.8 y factor_costo=1.12 NO se aplican; el efecto lo calcula el motor
