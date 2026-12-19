# Demo de punta a punta (offline)

```bash
pip install -r requirements.txt
python scripts/demo_motor.py --pisos 12 --out docs/demo   # ~6 min en 4 hilos
python scripts/demo_motor.py --pisos 2                    # ~3 min, para ensayar
```

No usa red ni APIs: el LLM del paso 13 es un proveedor caído simulado. CP-SAT corre en modo
determinista (`cp_deterministic_time`), así que las cifras deberían repetirse entre corridas. Con el
pasivo anterior, dos corridas dieron lo mismo; con el pasivo corregido hay una sola corrida, así que
la repetibilidad no está medida de nuevo. Los supuestos del caso base son ficticios.

## Resultado medido: caso base de 12 pisos y 384 actividades (`demo_12_pisos.json`)

| Paso | Qué pasa | Resultado |
|---|---|---|
| 1 | Programa base | 9224 h, verificado |
| 2–3 | Abastecimiento informa un atraso de 10 días del lote de acero AC-P2, sin respaldo | `requiere_confirmacion`: no calcula y pide evidencia |
| 4 | Con la guía de despacho: pasivo, CP-SAT, verificación, hipótesis y Pareto | Pasivo 9392 h (+168 h). A1 y S1 también 9392 h: CP-SAT no encuentra un programa más corto sin costo, y se recomienda S1 (menor perturbación, 0 CLP) |
| 5 | Bodega registra un corte de inventario antes de aprobar | Aprobación **bloqueada**: la propuesta venció |
| 6–7 | Recálculo y aprobación humana (`jefe_obra`) | Versión 2, 9392 h; abastecimiento conciliado |
| 8 | Falla de grúa de 120 h | Pasivo 9560 h; recomendada A1 9560 h. H1 (cuadrilla de moldaje adicional) llega a 9368 h, pero queda exploratoria y con **costo no cotizado**: el 0 CLP no es un costo real |
| 9–11 | Rechazo con "No puedo contratar otra cuadrilla… 500.000 CLP", nueva propuesta y aprobación | Restricciones interpretadas sin texto sin entender. La nueva propuesta ya no trae la cuadrilla adicional. Aparece H2 (hormigón de alta resistencia inicial, 9314 h, 77.013.345 CLP), exploratoria. Se aprueba A1: versión 3, 9560 h |
| 12 | Falla de grúa después del término | `NO_ACTION_NEEDED` |
| 13 | Segunda contingencia con el LLM caído | Respaldo determinista; la falla del LLM queda registrada. Pasivo 9704 h; recomendada S1 9560 h (recupera 144 h sin costo) |
| 14–16 | Historial, registro de eventos y transiciones auditadas | `PENDING_APPROVAL → APPROVED (human:jefe_obra) → APPLIED → MONITORING` |

El paso 13 deja la propuesta pendiente, para que se vea en el panel. El tiempo total fue de
310 s (corrida del 19-dic-2026, después de corregir el programa pasivo).

El pasivo ahora es un desplazamiento a la derecha: nada parte antes que en el programa vigente, y
un atraso solo empuja a sus sucesoras y a quienes comparten recurso. Antes exigía que todas las
actividades de la obra partieran en orden, lo que inflaba el pasivo (9728 h en el paso 4) y con él
la recuperación atribuida a la optimización. Con el pasivo corregido, el atraso del paso 4 cuesta
168 h y la optimización no encuentra un programa más corto sin costo.
