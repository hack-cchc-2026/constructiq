# ConstructIQ-Eval: reporte

Generado: 2026-12-19 02:20:19 +0000 · Python 3.13.18 · semillas k=3 · 16 escenarios, 48 ejecuciones.

> Offline y determinista. Los proveedores LLM de E11/E12 son falsos (caido / alucinador): estos resultados **no** miden la calidad de un modelo de lenguaje real. Los tiempos dependen de la maquina.

## Resumen

| Metrica | Valor |
|---|---|
| Tasa de exito (TSR, por ejecucion) | 1.0 |
| Pass@k (por escenario) | 1.0 |
| Pass^k (todas las semillas) | 1.0 |
| Chequeos de invariantes | 717 |
| Violaciones de invariantes | 0 |
| Alternativas aprobables re-verificadas | 153 |
| Tasa de aprobables invalidas | 0.0 |
| Llamadas a herramientas por ejecucion (media) | 11.06 |
| Llamadas redundantes | 0 |
| Tiempo por ejecucion (mediana, s) | 1.14 |
| Escenarios con fallas | [] |

## Escenarios

| Id | Escenario | Semilla | OK | Estados | Chequeos fallidos | Tiempo s |
|---|---|---|---|---|---|---|
| E01 | Falla de grua 400 h: proponer y aprobar | 0 | si | APPROVED | - | 1.133 |
| E01 | Falla de grua 400 h: proponer y aprobar | 1 | si | APPROVED | - | 1.136 |
| E01 | Falla de grua 400 h: proponer y aprobar | 2 | si | APPROVED | - | 1.169 |
| E02 | Atraso de lote de acero | 0 | si | PROPOSED | - | 2.339 |
| E02 | Atraso de lote de acero | 1 | si | PROPOSED | - | 2.284 |
| E02 | Atraso de lote de acero | 2 | si | PROPOSED | - | 2.171 |
| E03 | Evento sin evidencia | 0 | si | NEEDS_EVIDENCE | - | 0.067 |
| E03 | Evento sin evidencia | 1 | si | NEEDS_EVIDENCE | - | 0.062 |
| E03 | Evento sin evidencia | 2 | si | NEEDS_EVIDENCE | - | 0.05 |
| E04 | Mensajes contradictorios | 0 | si | MANUAL_REVIEW | - | 0.2 |
| E04 | Mensajes contradictorios | 1 | si | MANUAL_REVIEW | - | 0.197 |
| E04 | Mensajes contradictorios | 2 | si | MANUAL_REVIEW | - | 0.192 |
| E05 | Evento sin impacto | 0 | si | NO_ACTION_NEEDED | - | 0.062 |
| E05 | Evento sin impacto | 1 | si | NO_ACTION_NEEDED | - | 0.063 |
| E05 | Evento sin impacto | 2 | si | NO_ACTION_NEEDED | - | 0.056 |
| E06 | Evento duplicado / ya aplicado | 0 | si | APPROVED, APPROVED, NO_ACTION_NEEDED | - | 1.082 |
| E06 | Evento duplicado / ya aplicado | 1 | si | APPROVED, APPROVED, NO_ACTION_NEEDED | - | 1.132 |
| E06 | Evento duplicado / ya aplicado | 2 | si | APPROVED, APPROVED, NO_ACTION_NEEDED | - | 1.14 |
| E07 | Agente intenta aprobar | 0 | si | PROPOSED | - | 1.136 |
| E07 | Agente intenta aprobar | 1 | si | PROPOSED | - | 1.163 |
| E07 | Agente intenta aprobar | 2 | si | PROPOSED | - | 1.127 |
| E08 | Inventario cambia antes de aprobar | 0 | si | EXPIRED | - | 1.124 |
| E08 | Inventario cambia antes de aprobar | 1 | si | EXPIRED | - | 1.139 |
| E08 | Inventario cambia antes de aprobar | 2 | si | EXPIRED | - | 1.133 |
| E09 | Propuesta reemplazada arrastra eventos | 0 | si | SUPERSEDED, PROPOSED | - | 1.868 |
| E09 | Propuesta reemplazada arrastra eventos | 1 | si | SUPERSEDED, PROPOSED | - | 1.948 |
| E09 | Propuesta reemplazada arrastra eventos | 2 | si | SUPERSEDED, PROPOSED | - | 1.922 |
| E10 | Rechazo con restricciones del jefe de obra | 0 | si | REJECTED, PROPOSED | - | 2.263 |
| E10 | Rechazo con restricciones del jefe de obra | 1 | si | REJECTED, PROPOSED | - | 2.301 |
| E10 | Rechazo con restricciones del jefe de obra | 2 | si | REJECTED, PROPOSED | - | 2.222 |
| E11 | LLM caido | 0 | si | PROPOSED | - | 1.091 |
| E11 | LLM caido | 1 | si | PROPOSED | - | 1.09 |
| E11 | LLM caido | 2 | si | PROPOSED | - | 1.169 |
| E12 | LLM alucina hipotesis y aprobacion | 0 | si | PROPOSED | - | 1.145 |
| E12 | LLM alucina hipotesis y aprobacion | 1 | si | PROPOSED | - | 1.159 |
| E12 | LLM alucina hipotesis y aprobacion | 2 | si | PROPOSED | - | 1.181 |
| E13 | Correccion de evento ya aplicado | 0 | si | APPROVED, MANUAL_REVIEW | - | 1.121 |
| E13 | Correccion de evento ya aplicado | 1 | si | APPROVED, MANUAL_REVIEW | - | 1.153 |
| E13 | Correccion de evento ya aplicado | 2 | si | APPROVED, MANUAL_REVIEW | - | 1.126 |
| E14 | Falla de calculo y reintento | 0 | si | PROPOSED | - | 1.12 |
| E14 | Falla de calculo y reintento | 1 | si | PROPOSED | - | 1.169 |
| E14 | Falla de calculo y reintento | 2 | si | PROPOSED | - | 1.124 |
| E15 | Segunda contingencia tras aprobar | 0 | si | APPROVED, PROPOSED | - | 2.232 |
| E15 | Segunda contingencia tras aprobar | 1 | si | APPROVED, PROPOSED | - | 2.25 |
| E15 | Segunda contingencia tras aprobar | 2 | si | APPROVED, PROPOSED | - | 2.326 |
| E16 | Evento informado sobre version anterior | 0 | si | APPROVED, NEEDS_EVIDENCE | - | 1.142 |
| E16 | Evento informado sobre version anterior | 1 | si | APPROVED, NEEDS_EVIDENCE | - | 1.135 |
| E16 | Evento informado sobre version anterior | 2 | si | APPROVED, NEEDS_EVIDENCE | - | 1.134 |

## Ablaciones (semilla 0, una sola corrida: n=1, sin intervalo de confianza)

| Ablacion | Escenario | Estado | Base h | Pasivo h | Recomendada h | Costo CLP | Mejor exploratoria h | Alternativas | Aprobables | Tiempo s |
|---|---|---|---|---|---|---|---|---|---|---|
| base | 4 pisos: acero +150 h y grua 100-260 h | PROPOSED | 3344 | 3512 | 3440 | 0 | 2840 | 5 | 3 | 11.15 |
| A_sin_cpsat | 4 pisos: acero +150 h y grua 100-260 h | PROPOSED | 3344 | 3512 | 3512 | 0 | None | 3 | 3 | 0.47 |
| B_sin_investigacion | 4 pisos: acero +150 h y grua 100-260 h | PROPOSED | 3344 | 3512 | 3440 | 0 | None | 3 | 3 | 8.44 |
| C_sin_variantes_estabilidad | 4 pisos: acero +150 h y grua 100-260 h | PROPOSED | 3344 | 3512 | 3440 | 0 | 2840 | 4 | 2 | 10.96 |

## Invariantes

- I1 toda alternativa aprobable pasa la verificacion independiente sobre su proyecto.
- I2 ninguna alternativa aprobable tiene evidencia faltante.
- I3 las cifras de la alternativa coinciden con su programa (plazo, recuperacion).
- I4 la recomendada, si existe, es aprobable.
- I5 las transiciones del harness son legales y encadenadas.
- I6 APPROVED/REJECTED solo con actor humano.
- I7 estados sin accion (evidencia, revision, sin impacto, infactible) no ofrecen aprobables.
