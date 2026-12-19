# Diagnóstico de la regresión HO-P6 (19 dic 2026)

**Síntoma reportado.** «El hormigón del piso 6 viene atrasado 20 días» respondía solo «Mantener orden vigente (pasivo)» con +7 días. Antes también aparecía la reprogramación verificada.

**Método.** `scripts/diagnostico_ho_p6.py` envía el mensaje por la ruta real del chat (`SesionTerreno.recibir` → `Integracion.proponer` → motor) con el caso base de 12 pisos, sin LLM y con datos ficticios. Registra por alternativa el método, el estado de CP-SAT, el tiempo pedido y el efectivo, la cota, la brecha, los indicadores, la verificación, la aprobabilidad, la dominancia, los vetos, la huella del programa y el motivo exacto por el que no se ofrece. Todas las corridas usan **la misma línea base congelada**: huella `b2a699c42133c210…`, 9344 h. Máquina: 4 CPU, sin otra carga durante las mediciones.

## Causa raíz (medida)

1. **H1, presupuesto (confirmada).** `time_budget_s = 5` es el plazo global de la corrida y desde el PR #9 (8349f03, 19 dic 04:45 UTC) también limita a CP-SAT de A1: `min(cp_time_s, lo que quede)`. A A1 le quedaban **4,6–4,8 s de los 6 s pedidos** (12 de 12 corridas con 5/6/2), y las variantes S1/S2 y la referencia sin contingencia quedaban con tiempo negativo. La calibración de la demo (5/6/2, «9 de 9») se midió el 19 dic a las 02:52 UTC, antes de ese cambio. El comentario de `config.py` y el README seguían diciendo que `time_budget_s` no tocaba a A1.
2. **H2, A1 = programa pasivo (confirmada).** Sin tiempo para mejorar, el mejor candidato de A1 fue la semilla pasiva (`semilla:pasivo:mantener_orden`), el mismo programa que A0 con otra etiqueta: 2 de 12 corridas con 5/6/2 en la matriz, 2 de 2 con otra línea base (base 3) y 4 de 4 con 2–3 s de presupuesto.
3. **H3, deduplicación (confirmada, dos efectos).** `canal.opciones` deduplicaba por `(plazo, costo, cambios)`.
   - Si A1 era el pasivo, quedaba solo A0, sin explicación. Es el síntoma.
   - En **5 de 48** corridas la misma firma **ocultó un programa distinto**: mismo plazo, costo y cambios, otra secuencia (perturbación 666 vs 624 h, 6144 vs 6138 h…).

**Descartadas o no demostradas.**
- **H4 (Pareto).** Ninguna desaparición vino de la dominancia: la recomendada siempre se ofreció.
- **H5 (veto logístico).** `descartadas` vacío en las 48 corridas.
- **H6 (irrecuperable).** No demostrada: las 48 corridas terminan FEASIBLE con brecha del 2,3–5,5 %. Con 15/10/3 y 30/20/8, A1 baja el atraso de 20 días a +2 a +5 días. Falta de convergencia no es imposibilidad.
- **H7 (línea base).** Influye: la demo recalcula la línea base al arrancar (10 s de CP-SAT, no determinista). Con la base 3, el pasivo queda en 9488 h en vez de 9512 h, y A1 fue la semilla pasiva en 2 de 2 corridas. Por eso estas mediciones usan una base congelada.

**Observación aparte.** El pasivo no es monótono en el atraso: +7 días con 5, 15 y 20 días de atraso, y +0 con 3, 7 y 10. No es parte de esta regresión. Queda anotado para revisar `passive_impact` y los calendarios.

## Correcciones

- **Motor.** `Alternative.same_schedule_as` (campo opcional): una alternativa con la misma huella que una anterior queda no aprobable, fuera de los dos frentes de Pareto y apuntando a la original. A0, el pasivo, queda como referencia. La recomendación ya no puede ser un duplicado con la etiqueta «Reprogramación verificada».
- **Motor.** Decisión `reprogramacion_resultado` en la traza: origen de A1, estado de CP-SAT, límite efectivo y usado (`limit_s` nuevo en la traza de `run_cp_sat`), cota, brecha, `optimo_demostrado` (solo con brecha 0) y mejora respecto del pasivo.
- **Canal.** Deduplica por **huella SHA-256**. Dos programas con indicadores iguales y otra secuencia se ofrecen los dos, con `perturbacion_h` y `huella`, y el texto lo señala («otra secuencia»). `nota_calculo` dice, según el caso:
  - **sin mejora:** no encontró algo mejor en N s, sin afirmar que el atraso sea inevitable;
  - **sin atraso:** el orden vigente ya cumple el término;
  - **mejor encontrado:** es el mejor programa encontrado, sin óptimo demostrado;
  - **óptimo demostrado.**
- **Configuración.** Por defecto pasa a **10 / 6 / 2**, así A1 recibe sus 6 s. `ConfigCalculo.desde_entorno()` advierte en el log si `time_budget_s < cp_time_s + 2 × hypothesis_cp_time_s`. El comentario de `config.py` y el README se corrigieron.
- **Sin cambios:** restricciones, vetos logísticos, verificador independiente y formulación CP-SAT.

## Resumen por configuración (antes, 6 atrasos × 2 repeticiones)

| Config (presupuesto / CP-SAT A1 / variantes) | Tiempo medio | A1 = semilla pasiva | Suma de A1 contra el original (h) |
|---|---|---|---|
| 5 / 6 / 2 (demo anterior) | 7,4 s | 2 de 12 | +576 |
| **10 / 6 / 2 (nueva demo)** | **12,5 s** | **0 de 12** | **+192** |
| 15 / 10 / 3 | 17,2 s | 0 de 12 | −168 |
| 30 / 20 / 8 | 31,9 s | 0 de 12 | −192 |

**Recomendación para la demo.**
- **10 / 6 / 2** como mínimo: A1 nunca degeneró en el pasivo.
- **15 / 10 / 3** si se acepta ~17 s: mejor plazo con 15 y 20 días.
- Para reproducibilidad, la línea base de la demo debería calcularse con `cp_deterministic_time` (H7). La latencia es objeto del trabajo de rendimiento aparte.

### Antes (main 9538893), matriz completa

| Atraso | Config | Pasivo | A1 | Origen A1 | CP-SAT A1 (efectivo / pedido) | Estado | Brecha | Ofrecidas | A1 no ofrecida | Total |
|---|---|---|---|---|---|---|---|---|---|---|
| 3 d | 5/6/2 | +0 d | +0 d | semilla | 4.7 / 6 s | FEASIBLE | 3.9 % | A0 | idéntica a A0 | 6.9 s |
| 3 d | 5/6/2 | +0 d | +0 d | semilla | 4.7 / 6 s | FEASIBLE | 3.9 % | A0 | idéntica a A0 | 6.9 s |
| 3 d | 10/6/2 | +0 d | -2 d | CP-SAT | 6.0 / 6 s | FEASIBLE | 3.4 % | A1, A0 |  | 12.2 s |
| 3 d | 10/6/2 | +0 d | -2 d | CP-SAT | 6.0 / 6 s | FEASIBLE | 3.4 % | A1, A0 |  | 12.0 s |
| 3 d | 15/10/3 | +0 d | -2 d | CP-SAT | 10.0 / 10 s | FEASIBLE | 3.2 % | S1, A0, A1 |  | 16.9 s |
| 3 d | 15/10/3 | +0 d | -2 d | CP-SAT | 10.0 / 10 s | FEASIBLE | 3.1 % | A1, A0 |  | 16.8 s |
| 3 d | 30/20/8 | +0 d | -2 d | CP-SAT | 20.0 / 20 s | FEASIBLE | 3.2 % | A1, A0 |  | 31.9 s |
| 3 d | 30/20/8 | +0 d | -5 d | CP-SAT | 20.0 / 20 s | FEASIBLE | 2.3 % | S1, A0, A1 |  | 32.1 s |
| 5 d | 5/6/2 | +7 d | +0 d | CP-SAT | 4.7 / 6 s | FEASIBLE | 3.9 % | A1, A0 |  | 7.1 s |
| 5 d | 5/6/2 | +7 d | +0 d | CP-SAT | 4.7 / 6 s | FEASIBLE | 3.9 % | A1, A0 |  | 7.4 s |
| 5 d | 10/6/2 | +7 d | +0 d | CP-SAT | 6.0 / 6 s | FEASIBLE | 3.9 % | A1, A0 |  | 12.3 s |
| 5 d | 10/6/2 | +7 d | +0 d | CP-SAT | 6.0 / 6 s | FEASIBLE | 3.9 % | A1, A0 |  | 13.2 s |
| 5 d | 15/10/3 | +7 d | +0 d | CP-SAT | 10.0 / 10 s | FEASIBLE | 3.9 % | A1, A0 |  | 16.8 s |
| 5 d | 15/10/3 | +7 d | +0 d | CP-SAT | 10.0 / 10 s | FEASIBLE | 3.7 % | A1, A0 |  | 17.9 s |
| 5 d | 30/20/8 | +7 d | +0 d | CP-SAT | 20.0 / 20 s | FEASIBLE | 3.6 % | A1, A0 |  | 30.2 s |
| 5 d | 30/20/8 | +7 d | +0 d | CP-SAT | 20.0 / 20 s | FEASIBLE | 3.6 % | A1, A0 |  | 31.1 s |
| 7 d | 5/6/2 | +0 d | +0 d | CP-SAT | 4.8 / 6 s | FEASIBLE | 3.9 % | A1, A0 |  | 6.9 s |
| 7 d | 5/6/2 | +0 d | +0 d | CP-SAT | 4.7 / 6 s | FEASIBLE | 3.9 % | A1, A0 |  | 6.9 s |
| 7 d | 10/6/2 | +0 d | +0 d | CP-SAT | 6.0 / 6 s | FEASIBLE | 3.9 % | A1, A0 |  | 12.1 s |
| 7 d | 10/6/2 | +0 d | -1 d | CP-SAT | 6.0 / 6 s | FEASIBLE | 3.6 % | A1, A0 |  | 12.6 s |
| 7 d | 15/10/3 | +0 d | -2 d | CP-SAT | 10.0 / 10 s | FEASIBLE | 3.4 % | A1, A0 |  | 17.2 s |
| 7 d | 15/10/3 | +0 d | -2 d | CP-SAT | 10.0 / 10 s | FEASIBLE | 3.2 % | A1, A0 |  | 17.0 s |
| 7 d | 30/20/8 | +0 d | -2 d | CP-SAT | 20.0 / 20 s | FEASIBLE | 3.2 % | A1, A0 |  | 32.1 s |
| 7 d | 30/20/8 | +0 d | -2 d | CP-SAT | 20.0 / 20 s | FEASIBLE | 3.1 % | S1, A0 | **distinta**, oculta tras S1 | 32.3 s |
| 10 d | 5/6/2 | +0 d | +0 d | CP-SAT | 4.8 / 6 s | FEASIBLE | 3.9 % | A1, A0 |  | 6.9 s |
| 10 d | 5/6/2 | +0 d | +0 d | CP-SAT | 4.7 / 6 s | FEASIBLE | 3.9 % | A1, A0 |  | 7.1 s |
| 10 d | 10/6/2 | +0 d | -2 d | CP-SAT | 6.0 / 6 s | FEASIBLE | 3.4 % | A1, A0 |  | 11.9 s |
| 10 d | 10/6/2 | +0 d | -2 d | CP-SAT | 6.0 / 6 s | FEASIBLE | 3.2 % | A1, A0 |  | 12.1 s |
| 10 d | 15/10/3 | +0 d | -2 d | CP-SAT | 10.0 / 10 s | FEASIBLE | 3.1 % | S1, A0, A1 |  | 16.8 s |
| 10 d | 15/10/3 | +0 d | -2 d | CP-SAT | 10.0 / 10 s | FEASIBLE | 3.4 % | S1, A0, A1 |  | 16.7 s |
| 10 d | 30/20/8 | +0 d | -2 d | CP-SAT | 20.0 / 20 s | FEASIBLE | 3.1 % | A1, A0 |  | 31.7 s |
| 10 d | 30/20/8 | +0 d | -2 d | CP-SAT | 20.0 / 20 s | FEASIBLE | 3.1 % | S1, A0, A1 |  | 31.8 s |
| 15 d | 5/6/2 | +7 d | +5 d | CP-SAT | 4.7 / 6 s | FEASIBLE | 5.1 % | A1, A0 |  | 8.6 s |
| 15 d | 5/6/2 | +7 d | +5 d | CP-SAT | 4.8 / 6 s | FEASIBLE | 5.1 % | A1, A0 |  | 8.4 s |
| 15 d | 10/6/2 | +7 d | +5 d | CP-SAT | 6.0 / 6 s | FEASIBLE | 5.1 % | A1, A0 |  | 13.7 s |
| 15 d | 10/6/2 | +7 d | +1 d | CP-SAT | 6.0 / 6 s | FEASIBLE | 4.1 % | S1, A0 | **distinta**, oculta tras S1 | 12.6 s |
| 15 d | 15/10/3 | +7 d | +0 d | CP-SAT | 10.0 / 10 s | FEASIBLE | 3.8 % | S1, A1, A0 |  | 16.8 s |
| 15 d | 15/10/3 | +7 d | +1 d | CP-SAT | 10.0 / 10 s | FEASIBLE | 4.1 % | S1, A0 | **distinta**, oculta tras S1 | 17.6 s |
| 15 d | 30/20/8 | +7 d | +0 d | CP-SAT | 20.0 / 20 s | FEASIBLE | 3.8 % | S1, A1, A0 |  | 31.8 s |
| 15 d | 30/20/8 | +7 d | +0 d | CP-SAT | 20.0 / 20 s | FEASIBLE | 3.8 % | S1, A1, A0 |  | 31.8 s |
| 20 d | 5/6/2 | +7 d | +7 d | CP-SAT | 4.8 / 6 s | FEASIBLE | 5.5 % | A1, A0 |  | 7.8 s |
| 20 d | 5/6/2 | +7 d | +7 d | CP-SAT | 4.7 / 6 s | FEASIBLE | 5.5 % | A1, A0 |  | 7.7 s |
| 20 d | 10/6/2 | +7 d | +5 d | CP-SAT | 6.0 / 6 s | FEASIBLE | 4.9 % | A1, A0 |  | 13.0 s |
| 20 d | 10/6/2 | +7 d | +6 d | CP-SAT | 6.0 / 6 s | FEASIBLE | 5.3 % | A1, A0 |  | 12.5 s |
| 20 d | 15/10/3 | +7 d | +2 d | CP-SAT | 10.0 / 10 s | FEASIBLE | 4.1 % | S1, A0 | **distinta**, oculta tras S1 | 17.8 s |
| 20 d | 15/10/3 | +7 d | +2 d | CP-SAT | 10.0 / 10 s | FEASIBLE | 4.3 % | S1, A1, A0 |  | 18.1 s |
| 20 d | 30/20/8 | +7 d | +5 d | CP-SAT | 20.0 / 20 s | FEASIBLE | 4.8 % | S1, A0 | **distinta**, oculta tras S1 | 33.1 s |
| 20 d | 30/20/8 | +7 d | +2 d | CP-SAT | 20.0 / 20 s | FEASIBLE | 4.2 % | S1, A1, A0 |  | 32.6 s |

### Después (esta rama), 5/6/2 y 10/6/2

| Atraso | Config | Pasivo | A1 | Origen A1 | Ofrecidas | A1 no ofrecida | Nota del chat | Total |
|---|---|---|---|---|---|---|---|---|
| 3 d | 5/6/2 | +0 d | +0 d | semilla | A0 | mismo programa que A0 (marcada) | La reprogramación no encontró un programa que termine antes … | 7.0 s |
| 3 d | 5/6/2 | +0 d | +0 d | semilla | A0 | mismo programa que A0 (marcada) | La reprogramación no encontró un programa que termine antes … | 7.3 s |
| 3 d | 10/6/2 | +0 d | -2 d | CP-SAT | A1, A0 |  | La reprogramación es el mejor programa encontrado en 6 s de … | 12.3 s |
| 3 d | 10/6/2 | +0 d | -1 d | CP-SAT | A1, A0 |  | La reprogramación es el mejor programa encontrado en 6 s de … | 12.6 s |
| 5 d | 5/6/2 | +7 d | +0 d | CP-SAT | A1, A0 |  | La reprogramación es el mejor programa encontrado en 4 s de … | 7.6 s |
| 5 d | 5/6/2 | +7 d | +0 d | CP-SAT | A1, A0 |  | La reprogramación es el mejor programa encontrado en 4 s de … | 7.3 s |
| 5 d | 10/6/2 | +7 d | +0 d | CP-SAT | A1, A0 |  | La reprogramación es el mejor programa encontrado en 6 s de … | 12.7 s |
| 5 d | 10/6/2 | +7 d | +0 d | CP-SAT | A1, A0 |  | La reprogramación es el mejor programa encontrado en 6 s de … | 12.5 s |
| 7 d | 5/6/2 | +0 d | +0 d | CP-SAT | A1, A0 |  | La reprogramación no encontró un programa que termine antes … | 7.4 s |
| 7 d | 5/6/2 | +0 d | +0 d | semilla | A0 | mismo programa que A0 (marcada) | La reprogramación no encontró un programa que termine antes … | 7.7 s |
| 7 d | 10/6/2 | +0 d | +0 d | CP-SAT | A1, A0 |  | La reprogramación no encontró un programa que termine antes … | 12.3 s |
| 7 d | 10/6/2 | +0 d | +0 d | CP-SAT | A1, A0 |  | La reprogramación no encontró un programa que termine antes … | 11.8 s |
| 10 d | 5/6/2 | +0 d | +0 d | CP-SAT | A1, A0 |  | La reprogramación no encontró un programa que termine antes … | 8.2 s |
| 10 d | 5/6/2 | +0 d | +0 d | CP-SAT | A1, A0 |  | La reprogramación no encontró un programa que termine antes … | 7.1 s |
| 10 d | 10/6/2 | +0 d | -1 d | CP-SAT | A1, A0 |  | La reprogramación es el mejor programa encontrado en 6 s de … | 12.5 s |
| 10 d | 10/6/2 | +0 d | +0 d | CP-SAT | A1, A0 |  | La reprogramación no encontró un programa que termine antes … | 12.7 s |
| 15 d | 5/6/2 | +7 d | +5 d | CP-SAT | A1, A0 |  | La reprogramación es el mejor programa encontrado en 4 s de … | 9.1 s |
| 15 d | 5/6/2 | +7 d | +5 d | CP-SAT | A1, A0 |  | La reprogramación es el mejor programa encontrado en 4 s de … | 8.5 s |
| 15 d | 10/6/2 | +7 d | +1 d | CP-SAT | A1, A0 |  | La reprogramación es el mejor programa encontrado en 6 s de … | 13.0 s |
| 15 d | 10/6/2 | +7 d | +1 d | CP-SAT | A1, A0 |  | La reprogramación es el mejor programa encontrado en 6 s de … | 13.5 s |
| 20 d | 5/6/2 | +7 d | +7 d | CP-SAT | A1, A0 |  | La reprogramación no encontró un programa que termine antes … | 7.9 s |
| 20 d | 5/6/2 | +7 d | +7 d | CP-SAT | A1, A0 |  | La reprogramación no encontró un programa que termine antes … | 8.3 s |
| 20 d | 10/6/2 | +7 d | +6 d | CP-SAT | A1, A0 |  | La reprogramación es el mejor programa encontrado en 6 s de … | 13.6 s |
| 20 d | 10/6/2 | +7 d | +7 d | CP-SAT | A1, A0 |  | La reprogramación no encontró un programa que termine antes … | 13.3 s |
