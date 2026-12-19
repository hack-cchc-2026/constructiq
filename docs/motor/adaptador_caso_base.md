# Adaptador del caso base (`data/caso_base.json`)

Módulo: `backend/motor/constructiq/adapters/caso_base_adapter.py`. Informe completo de mapeo: `docs/motor/informe_mapeo_caso_base.md`.

## Qué hace

Lee el JSON del equipo y construye el modelo canónico (`Project`) sin fijar nada en el motor:

- **Pisos:** `demo.pisos_tipo` (12), o el valor que se pase como parámetro (probado con 2, 12 y 22).
- **Ciclos y partidas:** vienen de `secuencia_piso_tipo`. Cada grupo (`muros`, `losas`) aporta sus `ciclos_por_piso` y `partidas_por_ciclo`, con sus predecesoras.
- **Duraciones:** `dias` × horas laborales por día del calendario (8 h con el calendario L–V 08–16).
- **Cantidades:** hormigón por ciclo desde `cantidades_por_piso_tipo`. Las vigas van con la losa. El acero se reparte entre grupos en proporción al volumen de hormigón, lo que es coherente con cómo la fuente lo estimó.
- **Orden entre grupos y enlace entre pisos:** se deducen de las dependencias, no del orden de las claves del JSON.
- **Opciones de Pareto:** `opciones_para_pareto` se convierten en **hipótesis con mecanismo**. Sus `factor_dias` y `factor_costo` **no se aplican**:
  - `segunda_cuadrilla_moldaje` → cuadrilla adicional (`add_crew`), que abre otro frente;
  - `hormigon_con_acelerante` → mezcla con acelerante: la espera se calcula por madurez y se propaga por las precedencias;
  - `turno_extendido` → calendario extendido con recargo horario.

## Supuestos que el JSON no trae

Todos quedan como `NEEDS_CONFIRMATION` en el informe de mapeo:

| Dato | Supuesto | Por qué importa |
|---|---|---|
| Espera tras hormigonar | Muros 24 h (antes del descimbre), losas 48 h (antes del piso superior) | Fija el ciclo por piso |
| Uso de grúa | Izajes específicos por partida (2–4 h), no toda la actividad | Puede ser el cuello de botella |
| Cuadrillas | 1 por especialidad (enf, mol, hor, descimbre) = 4 | Determina el desfase entre pisos |
| Enlace entre pisos | Muros del piso f+1 tras el curado de la losa del piso f (por sector, en proporción) | Permite el traslape entre pisos |
| Primas de mezclas/proveedor | CLP/m³ ficticios | Costo de las alternativas |
| Precios UF | No se convierten sin un valor de UF | No se inventan costos |
| Despachos de acero | Sin lotes: el inventario no restringe hasta integrar abastecimiento | El módulo de Alexis debe entregar los lotes |
| Presupuesto y costo diario evitable | No informados: el beneficio económico no se atribuye | No se inventan ahorros |

## Hallazgo: el desfase de 8 días no es alcanzable con los supuestos actuales

Análisis de capacidad (sección 10), con W_r = Σ q·d por piso, más una optimización con verificación independiente. No se calibró ningún parámetro.

| Supuesto | Cuello de botella | Desfase mínimo por capacidad | Desfase obtenido (mediana) | Duración de piso | Pisos/mes | Plazo 12 pisos |
|---|---|---|---|---|---|---|
| 1 cuadrilla por especialidad | enfierradura / moldaje | 19,0 días | 22,0 días | 35,5 días | 0,93 | 9.464 h |
| 3 cuadrillas por especialidad | grúa (izajes supuestos) | 10,0 días | 17,75 días | 19,0 días | 1,23 | 7.112 h |
| 3 cuadrillas, sin restricción de grúa | despacho hormigón A | 8,0 días | 15,0 días | 16,0 días | 1,44 | 6.104 h |

Días laborales. Referencias del JSON: programa 15 días por piso con 8 días de desfase (2 pisos/mes); real 1,33 pisos/mes.

- La carga de moldaje y de enfierradura es de 19 días-cuadrilla por piso (5 ciclos × 2 días + 3 ciclos × 3 días). Con una cuadrilla de cada una, **ningún programa puede iniciar pisos cada 8 días**. Se necesitan al menos 3 cuadrillas de cada especialidad.
- Con los izajes supuestos, la grúa suma 80 h por piso (10 días). Si el uso real de grúa es menor, conviene medirlo o confirmarlo.
- Aun sin límite de capacidad, la cadena física (esperas de curado + enlace entre pisos) da unos 15 días de desfase. Llegar a 8 días exige más traslape entre pisos que el supuesto actual.

**Preguntas para validar con mentores/Ignacio:** cuántas cuadrillas de moldaje y enfierradura había en el piso tipo, cuánto usa la grúa cada partida, y si los muros del piso superior podían partir antes de terminar todas las losas del piso inferior.

## Nota sobre los datos

El JSON cita una obra real (memoria de título, licencia CC BY-NC-ND). Hay que confirmar si las bases de la hackatón permiten usarla o si la demo debe usar datos ficticios. El generador `examples/synthetic_building.py` sirve como alternativa ficticia.
