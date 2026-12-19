# Calibración constructiva y compromiso tiempo/calidad

Medido el 19-dic-2026. Scripts: `scripts/calibracion_pisos.py` y `scripts/tiempo_vs_calidad.py`.
Salidas en bruto: `calibracion_pisos.json` y `tiempo_vs_calidad.json`, en esta carpeta.

## 1. Las cuadrillas del JSON ahora sí cambian las capacidades

Antes, el adaptador usaba siempre `crews_per_kind=1`. Ahora `recursos.cuadrillas` se interpreta así:

- un total divisible por el número de especialidades: `4` → 1 por especialidad, `8` → 2;
- un diccionario por especialidad: `{"enfierradura": 3, "moldaje": 3, "hormigonado": 1, "descimbre": 1}`;
- si falta una especialidad o el valor es inválido, da error. No se adivina.

`CasoBaseAssumptions(crews_per_kind=...)`, cuando se indica, tiene prioridad sobre el JSON. La forma
en que se resolvió queda en el informe de mapeo. Test: `backend/motor/tests/test_calibracion.py`.

## 2. Cota de capacidad entre pisos

`capacity_cycle_bound(project)` calcula \(T_{\min} \ge \max_r W_r / C_r\), donde \(W_r\) son las
horas de uso del recurso \(r\) por piso. La cota no incluye curado ni precedencias.

| Recurso | Uso por piso | Con 1 unidad |
|---|---:|---:|
| Enfierradura | 5×2 + 3×3 = 19 jornadas | 19 días |
| Moldaje | 5×2 + 3×3 = 19 jornadas | 19 días |
| Hormigonado | 5×1 + 3×1 = 8 jornadas | 8 días |
| Descimbre | 5×1 = 5 jornadas | 5 días |
| **Grúa** | muros 5×(2+2+4+2) h + losas 3×(4+4+2) h = 80 h | **10 días** |

Esto confirma el cálculo de la auditoría (19 días con una cuadrilla por especialidad). Agrega
además una cota que no se había considerado: con una grúa y los supuestos de izaje del adaptador,
ningún número de cuadrillas baja el intervalo de 10 días.

## 3. Desfase medido (6 pisos, CP-SAT determinista, programa base verificado)

| Cuadrillas enf-mol-hor-ret | Cota (recurso) | Desfase medio | Mediana | Pisos/mes |
|---|---:|---:|---:|---:|
| 1-1-1-1 (actual) | 19 (enfierradura) | 22,1 d | 21,0 d | 0,94 |
| 2-2-1-1 | 10 (grúa) | 15,6 d | 15,5 d | 1,33 |
| 3-3-1-1 | 10 (grúa) | 16,0 d | 15,1 d | 1,35 |

Los desfases están en días laborales; la auditoría midió 31,2 días calendario con 1-1-1-1.

Referencias del caso base:
- desfase de 8 días (Anexo CL);
- 2 pisos/mes proyectados;
- 1,33 pisos/mes reales.

Lecturas:
1. Con una cuadrilla por especialidad, el modelo **no puede** reproducir ni el desfase de 8 días
   ni los 2 pisos/mes. El origen es la capacidad, no el solver.
2. Con 2-2-1-1, el ritmo medido (1,33 pisos/mes) coincide con el ritmo **real** informado. Es una
   coincidencia que hay que validar, no una calibración.
3. Aun con más cuadrillas, la diferencia de unos 5 días entre la cota (10) y lo medido (15–16) viene
   del enlace entre pisos (losa del piso f curada antes que los muros del f+1) y de la grúa. Además,
   CP-SAT terminó en FEASIBLE, sin probar el óptimo.
4. Con los supuestos actuales, el desfase de 8 días es **inalcanzable**. Requeriría 3 cuadrillas de
   enfierradura, 3 de moldaje, 2 grúas (o menos horas de grúa por ciclo) y un enlace entre pisos
   por sector.

### Preguntas para los mentores

- Los "días" de la secuencia, ¿son por sector con una cuadrilla, o duración de ciclo con varias
  cuadrillas en paralelo?
- ¿Cuántas cuadrillas de enfierradura y de moldaje trabajan en paralelo en un piso tipo?
- ¿Cuántas horas de grúa usa realmente cada partida? Los valores actuales son supuestos.
- ¿El piso f+1 parte sobre la losa completa del piso f, o sector por sector?
- ¿Qué vale como referencia: los 8 días del Anexo CL o los 2 pisos/mes de la sección 3.2.3.2? No
  son consistentes entre sí.

## 4. Tiempo de cálculo contra calidad (demo de terreno HO-P6, 12 pisos)

Con el mismo programa base, el hormigón del piso 6 llega con 2 días de atraso. Sin intervención, el
atraso final es de 288 h (pasivo 9632 h sobre una base de 9344 h). Cada configuración se corrió 3
veces.

| Configuración | Latencia mediana (máx.) | Atraso de la recomendada |
|---|---:|---:|
| Demo: CP 1,5 s, presupuesto 5 s | 3,3 s (4,1 s) | **5 días** en 3 de 3 |
| Media: CP 10 s, presupuesto 30 s | 14,5 s (14,6 s) | **0 días** en 3 de 3 |
| Alta: CP 40 s, presupuesto 120 s | 52,3 s (52,3 s) | **0 días** en 3 de 3 |

La falla de la prueba de 12 pisos (5 días residuales) es un efecto del **presupuesto**, no del
modelo: con unos 10–15 s se recupera el atraso completo en las 3 corridas. Recomendación: usar un
presupuesto de unos 30 s en la demo de terreno, o responder primero con la propuesta rápida y
refinarla después (anytime).

El presupuesto alto no mejora el atraso, pero estabiliza el mejor programa aprobable: 9224 h en las
3 corridas, contra 9224–9344 h con el presupuesto medio. n=3 no permite garantizar latencias: son medianas observadas en esta
máquina, con 4 hilos.

**Actualización (PR #7):** la configuración de tiempos de Ignacio (`ConfigCalculo`: CP de 6 s,
presupuesto de 5 s) recupera el atraso completo de HO-P6 en unos 5,3 s, 3 de 3 corridas. La
configuración "demo" de la tabla (CP de 1,5 s) era la anterior.
