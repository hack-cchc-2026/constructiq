# Canal de terreno

El jefe de obra manda un mensaje por el chat y recibe una propuesta corta que aprueba con un toque. Este módulo no modifica el motor, el agente ni abastecimiento: usa `Integracion` (`preparar`, `proponer`, `aprobar`) y las novedades de `backend/abastecimiento/modelos.py`.

```
mensaje de texto → ReporteTerreno → normalizador → novedad de abastecimiento → Integracion.proponer
                                                                            → respuesta para el chat → aprobación
```

| Archivo | Qué hace |
|---|---|
| `reporte.py` | `MensajeTerreno`, `ReporteTerreno` y `ExtractorReglas`: extracción sin red de las frases de materiales |
| `normalizador.py` | De `ReporteTerreno` a una novedad. Devuelve `listo`, `falta_dato` con la pregunta, o `sin_cambios` |
| `canal.py` | `SesionTerreno`: remitentes autorizados, un solo procesamiento por mensaje, propuesta y aprobación |
| `api.py` | Router de FastAPI y app de demo con reinicio |
| `config.py` | Remitentes autorizados |

## Demo

Desde la raíz, con el motor y el agente instalados (`requirements.txt`) y las dependencias de abastecimiento:

```powershell
.venv\Scripts\python.exe -m uvicorn backend.integraciones.api:crear_app_demo --factory --port 8732
```

La app parte con el caso base de 12 pisos y el programa verificado del motor. El perfil de demo asigna 10 s al solver de línea base y un presupuesto de búsqueda de 5 s por propuesta. La compilación, las heurísticas y la verificación pueden añadir tiempo. El CI mide ambos recorridos por separado. `POST /terreno/demo/reiniciar` deja la sesión limpia, sin novedades ni riesgos abiertos, y no vuelve a calcular la línea base. Acepta `{"fecha": "2027-03-06"}` para avanzar el reloj de abastecimiento. `GET /terreno/demo/lotes` muestra el estado de los lotes.

**Caso 1: imprevisto con propuesta.** El reloj de la sesión es el 1 de marzo de 2027 y HO-P6 está comprometido para el 6 de agosto.

```json
POST /terreno/mensaje
{"mensaje_id": "WA-0001", "remitente": "jefe_obra", "texto": "El hormigón del piso 6 viene atrasado 2 días"}
```

```text
HO-P6: entrega del 6 ago pasa al 8 ago (2 días de atraso). Sin reorganizar, el término se atrasa 12 días.
1) Reprogramación verificada: 0 días de atraso, $0, 3 cambios (recomendada)
2) Mantener orden vigente (pasivo): 12 días de atraso, $0, 226 cambios
Toca una opción para aprobarla.
```

La respuesta trae además `propuesta_id` y, para cada opción, `alternativa_id`, `dias_atraso`, `costo_clp` y `cambios`. El impacto pasivo puede variar entre ejecuciones (12 o 14 días) porque CP-SAT calcula con tiempo límite. Aprobar es un toque:

```json
POST /terreno/aprobar
{"propuesta_id": "PR-…", "alternativa_id": "A1", "remitente": "jefe_obra"}
```

Con «La planta avisa que el hormigón del piso 6 llega el 8 de agosto» se llega a la misma novedad.

**Caso 2: el agente pregunta en vez de inventar.**

```json
{"mensaje_id": "WA-0002", "remitente": "jefe_obra", "texto": "No llegó el hormigón"}
```

El normalizador busca en abastecimiento una entrega de hormigón en tránsito (comprometida dentro de los próximos dos días y sin llegar). Si hay una sola, la usa y lo deja en la evidencia. Si hay varias o ninguna, pregunta:

```text
¿De qué piso es? Las próximas entregas son: piso 1 (HO-P1, entrega 8 mar), piso 2 (HO-P2, entrega 2 abr), piso 3 (HO-P3, entrega 10 may).
```

**Escenario verificado de Alexis.** `test_normalizador.py` reproduce el escenario `alertas` (13 de febrero de 2027): el aviso de terreno sobre HO-P6 deja la entrega el 19 y los mismos 2 días de impacto que `simular("alertas")`.

## Reglas

- **No se inventan datos.** Cada dato del reporte guarda el fragmento del texto del que salió, y el modelo rechaza datos sin respaldo. Lo vago («un par de días», «a las 3» sin «de la tarde») o contradictorio queda en `null`.
- **Primero se consulta abastecimiento y después se pregunta.** Se consultan el lote por material y piso, la entrega en tránsito, la fecha comprometida y las novedades ya registradas.
- **Días de atraso** = nueva fecha de entrega − fecha comprometida del lote en abastecimiento. «Mañana», «en 2 días» o «el jueves» se resuelven con el reloj de abastecimiento (`svc.hoy`). Un reporte extraído con otra fecha se rechaza.
- **Aviso repetido.** Si el lote ya tiene un `AtrasoDespacho` del mismo día, se pregunta si es el mismo atraso, porque abastecimiento suma los días de cada aviso.
- **Losas.** HO-P* cubre solo los muros. El hormigón de losas, vigas o escaleras no tiene lote, así que se pregunta.
- **Mensajes.** Cada `mensaje_id` se procesa una sola vez. Un reintento devuelve la misma respuesta con `repetido: true`, y el mismo id con otro texto da 409.
- **Remitentes.** Solo los autorizados reportan y aprueban; el resto recibe 403. La lista se define en `CONSTRUCTIQ_TERRENO_REMITENTES="+569…=Ana Pérez;jefe_obra=Jefe de obra"`, y sin esa variable vale `jefe_obra`.
- **Propuestas vencidas.** Si llegó otra novedad desde que se calculó la propuesta, `Integracion.aprobar` la rechaza y el chat pide reenviar el reporte (409).
- **Disponibilidad.** El chat filtra las opciones mediante la ficha de abastecimiento antes de ordenar. Al aprobar se revisa de nuevo la disponibilidad de los lotes modelados bajo bloqueo, incluso en la ruta directa del motor.

## Aprobación de eventos que no son de material

Las propuestas de material salen de `Integracion.proponer` y se aprueban con `Integracion.aprobar`, que comprueba que el corte de abastecimiento siga vigente. Los eventos de grúa o clima (`RESOURCE_UNAVAILABLE`, `WEATHER`) irán directo al motor con `ReplanningService.submit_events`, así que `Integracion` no conoce esas propuestas. `SesionTerreno.aprobar` las aprueba con `motor.approve` y luego llama a `Integracion.conciliar()` con el candado de abastecimiento, para que los lotes y los ciclos sigan el programa nuevo. `test_aprobar_evento_directo_al_motor_y_conciliar` cubre ese camino. Si abastecimiento expone un método para esto, se reemplaza esa rama.

## Cómo interpretar la demo

Los ejemplos de fechas y costos son ilustrativos. Para cada piso se mide el primer inicio y el último término en horas desde el origen del proyecto. El desfase entre inicios consecutivos puede diferir de la duración de un piso. El objetivo de 8 días se debe contrastar con las capacidades y el calendario. No se impone ajustando fechas en el chat. El lote HO agrupa hormigón de muros. La cobertura de losas requiere mapear sus propios suministros.

## Pendientes

**Para Alexis (abastecimiento)**

1. **Novedad de «no recibido».** Con el reloj en la fecha de entrega, la simulación marca el lote como recibido automáticamente (`auto_avance`). Un «no llegó el hormigón, llega en 2 días» dicho ese día choca con ese estado, y el normalizador pregunta «¿confirmas que no llegó?». Hace falta una novedad que revierta la llegada simulada (entrega vencida no es entrega recibida). Por eso la demo usa «viene atrasado 2 días».


**De este módulo**

- Frases de grúa, cuadrillas y clima hacia `DisruptionEvent` (`RESOURCE_UNAVAILABLE`, `WEATHER`), validadas con `validate_event`.
- Extractor con LLM que implemente el protocolo `Extractor`, con `ExtractorReglas` como respaldo sin red.
- Audio con Whisper y conector de MS Project con `mspdi`.
- La sesión vive en la memoria de un proceso: los ids procesados y las aprobaciones se pierden al reiniciar.
