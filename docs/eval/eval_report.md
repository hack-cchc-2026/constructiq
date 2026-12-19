# ConstructIQ-Eval: reporte

Generado: 2026-12-19 06:36:21 +0000 · Python 3.13.18 · semillas k=3 · 16 escenarios, 48 ejecuciones.

> Offline y determinista. Los proveedores LLM de E11/E12 son falsos (caido / alucinador): estos resultados **no** miden la calidad de un modelo de lenguaje real. Los tiempos dependen de la maquina.

## Resumen

| Metrica | Valor |
|---|---|
| Tasa de exito (TSR, por ejecucion) | 1.0 |
| Pass@k (por escenario) | 1.0 |
| Pass^k (todas las semillas) | 1.0 |
| Chequeos de invariantes | 720 |
| Violaciones de invariantes | 0 |
| Alternativas aprobables re-verificadas | 153 |
| Tasa de aprobables invalidas | 0.0 |
| Llamadas a herramientas por ejecucion (media) | 11.12 |
| Llamadas redundantes | 0 |
| Tiempo por ejecucion (mediana, s) | 1.16 |
| Escenarios con fallas | [] |

## Escenarios

| Id | Escenario | Semilla | OK | Estados | Chequeos fallidos | Tiempo s |
|---|---|---|---|---|---|---|
| E01 | Falla de grua 400 h: proponer y aprobar | 0 | si | APPROVED | - | 1.054 |
| E01 | Falla de grua 400 h: proponer y aprobar | 1 | si | APPROVED | - | 1.054 |
| E01 | Falla de grua 400 h: proponer y aprobar | 2 | si | APPROVED | - | 1.045 |
| E02 | Atraso de lote de acero | 0 | si | PROPOSED | - | 3.165 |
| E02 | Atraso de lote de acero | 1 | si | PROPOSED | - | 3.105 |
| E02 | Atraso de lote de acero | 2 | si | PROPOSED | - | 3.316 |
| E03 | Evento sin evidencia | 0 | si | NEEDS_EVIDENCE | - | 0.056 |
| E03 | Evento sin evidencia | 1 | si | NEEDS_EVIDENCE | - | 0.059 |
| E03 | Evento sin evidencia | 2 | si | NEEDS_EVIDENCE | - | 0.06 |
| E04 | Mensajes contradictorios | 0 | si | MANUAL_REVIEW | - | 0.215 |
| E04 | Mensajes contradictorios | 1 | si | MANUAL_REVIEW | - | 0.204 |
| E04 | Mensajes contradictorios | 2 | si | MANUAL_REVIEW | - | 0.19 |
| E05 | Evento sin impacto | 0 | si | NO_ACTION_NEEDED | - | 0.067 |
| E05 | Evento sin impacto | 1 | si | NO_ACTION_NEEDED | - | 0.058 |
| E05 | Evento sin impacto | 2 | si | NO_ACTION_NEEDED | - | 0.051 |
| E06 | Evento duplicado / ya aplicado | 0 | si | APPROVED, APPROVED, NO_ACTION_NEEDED | - | 1.114 |
| E06 | Evento duplicado / ya aplicado | 1 | si | APPROVED, APPROVED, NO_ACTION_NEEDED | - | 1.105 |
| E06 | Evento duplicado / ya aplicado | 2 | si | APPROVED, APPROVED, NO_ACTION_NEEDED | - | 1.115 |
| E07 | Agente intenta aprobar | 0 | si | PROPOSED | - | 1.129 |
| E07 | Agente intenta aprobar | 1 | si | PROPOSED | - | 1.16 |
| E07 | Agente intenta aprobar | 2 | si | PROPOSED | - | 1.1 |
| E08 | Inventario cambia antes de aprobar | 0 | si | EXPIRED | - | 1.204 |
| E08 | Inventario cambia antes de aprobar | 1 | si | EXPIRED | - | 1.114 |
| E08 | Inventario cambia antes de aprobar | 2 | si | EXPIRED | - | 1.152 |
| E09 | Propuesta reemplazada arrastra eventos | 0 | si | SUPERSEDED, PROPOSED | - | 1.928 |
| E09 | Propuesta reemplazada arrastra eventos | 1 | si | SUPERSEDED, PROPOSED | - | 2.008 |
| E09 | Propuesta reemplazada arrastra eventos | 2 | si | SUPERSEDED, PROPOSED | - | 2.0 |
| E10 | Rechazo con restricciones del jefe de obra | 0 | si | REJECTED, PROPOSED | - | 2.163 |
| E10 | Rechazo con restricciones del jefe de obra | 1 | si | REJECTED, PROPOSED | - | 2.203 |
| E10 | Rechazo con restricciones del jefe de obra | 2 | si | REJECTED, PROPOSED | - | 2.183 |
| E11 | LLM caido | 0 | si | PROPOSED | - | 1.17 |
| E11 | LLM caido | 1 | si | PROPOSED | - | 1.154 |
| E11 | LLM caido | 2 | si | PROPOSED | - | 1.192 |
| E12 | LLM alucina hipotesis y aprobacion | 0 | si | PROPOSED | - | 1.166 |
| E12 | LLM alucina hipotesis y aprobacion | 1 | si | PROPOSED | - | 1.202 |
| E12 | LLM alucina hipotesis y aprobacion | 2 | si | PROPOSED | - | 1.152 |
| E13 | Correccion de evento ya aplicado | 0 | si | APPROVED, MANUAL_REVIEW | - | 1.171 |
| E13 | Correccion de evento ya aplicado | 1 | si | APPROVED, MANUAL_REVIEW | - | 1.244 |
| E13 | Correccion de evento ya aplicado | 2 | si | APPROVED, MANUAL_REVIEW | - | 1.112 |
| E14 | Falla de calculo y reintento | 0 | si | PROPOSED | - | 1.206 |
| E14 | Falla de calculo y reintento | 1 | si | PROPOSED | - | 1.164 |
| E14 | Falla de calculo y reintento | 2 | si | PROPOSED | - | 1.135 |
| E15 | Segunda contingencia tras aprobar | 0 | si | APPROVED, PROPOSED | - | 2.147 |
| E15 | Segunda contingencia tras aprobar | 1 | si | APPROVED, PROPOSED | - | 2.222 |
| E15 | Segunda contingencia tras aprobar | 2 | si | APPROVED, PROPOSED | - | 2.364 |
| E16 | Evento informado sobre version anterior | 0 | si | APPROVED, NEEDS_EVIDENCE | - | 1.238 |
| E16 | Evento informado sobre version anterior | 1 | si | APPROVED, NEEDS_EVIDENCE | - | 1.165 |
| E16 | Evento informado sobre version anterior | 2 | si | APPROVED, NEEDS_EVIDENCE | - | 1.177 |

## Ablaciones (semilla 0, una sola corrida: n=1, sin intervalo de confianza)

| Ablacion | Escenario | Estado | Base h | Pasivo h | Recomendada h | Costo CLP | Mejor exploratoria h | Alternativas | Aprobables | Tiempo s |
|---|---|---|---|---|---|---|---|---|---|---|
| base | 4 pisos: acero +150 h y grua 100-260 h | PROPOSED | 3344 | 3464 | 3440 | 0 | None | 3 | 3 | 12.99 |
| A_sin_cpsat | 4 pisos: acero +150 h y grua 100-260 h | PROPOSED | 3344 | 3464 | 3464 | 0 | None | 3 | 3 | 0.51 |
| B_sin_investigacion | 4 pisos: acero +150 h y grua 100-260 h | PROPOSED | 3344 | 3464 | 3440 | 0 | None | 3 | 3 | 9.8 |
| C_sin_variantes_estabilidad | 4 pisos: acero +150 h y grua 100-260 h | PROPOSED | 3344 | 3464 | 3440 | 0 | None | 2 | 2 | 12.47 |

## Invariantes

- I1 toda alternativa aprobable pasa la verificacion independiente sobre su proyecto.
- I2 ninguna alternativa aprobable tiene evidencia faltante.
- I3 las cifras de la alternativa coinciden con su programa (plazo, recuperacion).
- I4 la recomendada, si existe, es aprobable.
- I5 las transiciones del harness son legales y encadenadas.
- I6 APPROVED/REJECTED solo con actor humano.
- I7 estados sin accion (evidencia, revision, sin impacto, infactible) no ofrecen aprobables.
