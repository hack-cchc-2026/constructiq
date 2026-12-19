# Monotonía del impacto pasivo (Sprint 3, F4)

**Pregunta.** Si un material llega más tarde, ¿puede el programa pasivo terminar antes? Con el
SGS serial actual, sí. Este documento mide en qué casos ocurre, explica por qué y propone una
alternativa monótona. La política que se use por defecto la decide el equipo.

## Método

`scripts/monotonia_pasivo.py` barre d = 1..21 días de atraso sobre una base congelada.

- Base: 12 pisos, huella `b2a699c4…`, término 9.344 h.
- Cada punto pasa por la cadena real: texto de terreno → normalizador → abastecimiento →
  `ACTIVITY_DELAY` → `passive_impact`.
- Por cada atraso se registran:
  - el lote y las entregas original y modificada;
  - la disponibilidad efectiva;
  - los eventos con su `not_before_h`;
  - C_pasivo y C_ref;
  - el método;
  - las actividades movidas.
- Para cada par (d1 < d2) con C(d2) < C(d1) se registra:
  - si el vector de liberaciones de d2 domina al de d1, es decir, todas sus liberaciones son ≥;
  - qué actividades adelanta d2.

Datos crudos (sin los campos internos) en `docs/motor/datos/monotonia/mono_<piso>_<material>_<orden>.json`.

```bash
python scripts/monotonia_pasivo.py --piso 6 --material hormigon --orden serial --desde 1 --hasta 21
```

## Resultado: impacto pasivo (h) por días de atraso

d = 1 … 21. La columna de la derecha es el número de pares no monótonos.

| Caso | Orden | 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 | Pares no monótonos |
|---|---|---|---|
| HO-P3 | serial | 0 0 0 168 168 168 168 168 168 168 168 168 168 168 168 336 336 336 336 336 336 | 0 |
| HO-P6 | serial | 0 0 0 0 **168 168** 0 0 0 0 0 168 168 … 168 | **10** |
| HO-P9 | serial | 168 … (×13) 336 … (×7) 504 | 0 |
| AC-P6 | serial | 168 ×7, 336 336 336, **168** ×7, 336 ×4 | **21** |
| HO-P3 | por_recurso | 336 ×7, 504 ×7, 672 ×7 | 0 |
| HO-P6 | por_recurso | 168 ×7, 336 ×7, 504 ×7 | 0 |
| HO-P9 | por_recurso | 168 ×7, 336 ×7, 504 ×7 | 0 |
| AC-P6 | por_recurso | 168 ×6, 336 ×7, 504 ×7, 672 | 0 |

En todos los pares no monótonos el vector de liberaciones **sí** domina (`release_domina = true`).
La entrada es monótona: la no monotonía nace en el programador pasivo, no en el normalizador, el
abastecimiento ni los eventos.

## Causa

El pasivo conserva el programa vigente si sigue siendo factible. Si no lo es, aplica un SGS serial:

- desplaza a la derecha con prioridad igual al inicio de referencia;
- nunca adelanta una actividad respecto de su inicio de referencia.

El SGS serial ubica cada actividad en el primer hueco factible y **no es monótono en las fechas de
liberación**. Es una anomalía conocida de las listas de prioridad en RCPSP, del tipo de las de Graham.

Caso HO-P6:

- **d = 5:** el muro P06-MUR3 queda liberado en t = 3.936. Ocupa el hueco compartido de hormigón,
  grúa y despacho A que en la referencia usaba la losa P05-LOS1, que empieza en 3.936. La losa se
  corre y el desplazamiento se propaga en cascada: +168 h.
- **d = 7:** el muro llega después y la losa toma ese hueco primero. Nada se propaga: impacto 0.

O sea, a d = 7 el pasivo **cambia el orden** relativo entre muro y losa en un recurso compartido.
Eso no corresponde a "mantener el orden vigente", que es justamente la promesa de A0.

## Alternativa monótona: `order="por_recurso"`

`passive_schedule(..., order="por_recurso")` conserva, en cada recurso renovable usado y en cada
material, el orden de inicio de la referencia. Ninguna actividad empieza antes que las anteriores
de su grupo. Con eso el pasivo pasa a ser un "mantener el orden vigente" literal y monótono.

Propiedades verificadas con hypothesis en `backend/motor/tests/mathematical/test_monotonia_pasivo.py`:

- monotonía en el atraso;
- monotonía por componentes de las liberaciones;
- factibilidad;
- C ≥ C_ref;
- orden por recurso conservado.

La prueba no es vacía: la variante serial la falla con un contraejemplo mínimo (d1 = 1, extra = 79).

**Costo.** Es más pesimista. Acopla a través de recursos de uso parcial, como la grúa: el moldaje
P05-LOS3 espera el descimbre P06-MUR4 aunque haya capacidad. HO-P6 pasa de 0/168 a 168/336/504,
y AC-P6 en 14 días pasa de 168 a 504 h.

## Conflicto semántico que decide el equipo

Los casos de referencia de Alexis son AC-P6 14 d → pasivo 168 h y 21 d → 336 h, con avance bruto de
6.318 y 9.477 kg. **Coinciden solo con el orden serial.** Si se adopta `por_recurso` por defecto,
cambian las cifras de referencia de abastecimiento y del despacho mínimo.

**Decisión de este sprint.**

- `EngineConfig.passive_order = "serial"` sigue siendo el valor por defecto. No cambia ninguna cifra.
- `por_recurso` queda disponible como opción.
- No se impone monotonía con post-procesamiento, por ejemplo con un máximo acumulado sobre la curva.
  Eso ocultaría la causa y ya lo hace `Sensibilidad._curva` para su propia curva.

Opciones para decidir:

1. Mantener `serial` y declarar en la interfaz que el pasivo es una simulación de despacho y no
   una cota monótona.
2. Adoptar `por_recurso` y recalcular las referencias de abastecimiento con Alexis.
3. Una política intermedia: orden por recurso solo en recursos de capacidad 1.

La tercera no está implementada ni medida.
