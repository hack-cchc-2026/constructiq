# Demo de punta a punta (offline)

```bash
pip install -r requirements.txt
python scripts/demo_motor.py --pisos 12 --out docs/demo   # ~6 min en 4 hilos
python scripts/demo_motor.py --pisos 2                    # ~3 min, para ensayar
```

No usa red ni APIs: el LLM del paso 13 es un proveedor caído simulado. CP-SAT corre en modo
determinista (`cp_deterministic_time`), así que las cifras se repiten entre corridas; dos corridas
del 19-dic-2026 dieron las mismas. Los supuestos del caso base son ficticios.

## Resultado medido: caso base de 12 pisos y 384 actividades (`demo_12_pisos.json`)

| Paso | Qué pasa | Resultado |
|---|---|---|
| 1 | Programa base | 9224 h, verificado |
| 2–3 | Abastecimiento informa un atraso de 10 días del lote de acero AC-P2, sin respaldo | `requiere_confirmacion`: no calcula y pide evidencia |
| 4 | Con la guía de despacho: pasivo, CP-SAT, verificación, hipótesis y Pareto | Pasivo 9728 h; A1 9632 h; **S1 9536 h (recomendada, 0 CLP)**; H1 turno extendido 7450 h, exploratoria, con **costo no cotizado** y sin acuerdo de trabajadores ni autorización municipal |
| 5 | Bodega registra un corte de inventario antes de aprobar | Aprobación **bloqueada**: la propuesta venció |
| 6–7 | Recálculo y aprobación humana (`jefe_obra`) | Versión 2, 9536 h; abastecimiento conciliado |
| 8 | Falla de grúa de 120 h | Pasivo 9896 h; recomendada S1 9728 h |
| 9–11 | Rechazo con "No puedo contratar otra cuadrilla… 500.000 CLP", nueva propuesta y aprobación | Restricciones interpretadas sin texto sin entender. En este caso no cambian la recomendación (no había hipótesis de cuadrilla). Versión 3, 9728 h |
| 12 | Falla de grúa después del término | `NO_ACTION_NEEDED` |
| 13 | Segunda contingencia con el LLM caído | Respaldo determinista; la falla del LLM queda registrada; recomendada 9704 h |
| 14–16 | Historial, registro de eventos y transiciones auditadas | `PENDING_APPROVAL → APPROVED (human:jefe_obra) → APPLIED → MONITORING` |

El paso 13 deja la propuesta pendiente, para que se vea en el panel. El tiempo total fue de
365 s, de los cuales unos 250 s son del solver.
