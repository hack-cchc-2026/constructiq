# Canal de terreno

El jefe de obra manda un mensaje por el chat y recibe una propuesta corta que aprueba con un toque. Este módulo no modifica el motor, el agente ni abastecimiento: usa `Integracion` (`preparar`, `proponer`, `aprobar`) y las novedades de `backend/abastecimiento/modelos.py`.

```
mensaje de texto → ReporteTerreno → normalizador → novedad de abastecimiento → Integracion.proponer ─┐
                                                   → DisruptionEvent (grúa, clima) → motor.submit_events ─┴→ respuesta para el chat → aprobación
```

| Archivo | Qué hace |
|---|---|
| `reporte.py` | `MensajeTerreno`, `ReporteTerreno` y `ExtractorReglas`: extracción sin red de las frases de materiales, equipos y clima |
| `normalizador.py` | De `ReporteTerreno` a una novedad de abastecimiento o a un `DisruptionEvent` (grúa, clima). Devuelve `listo`, `falta_dato` con la pregunta, o `sin_cambios` |
| `canal.py` | `SesionTerreno`: remitentes autorizados, un solo procesamiento por mensaje, propuesta y aprobación |
| `api.py` | Router de FastAPI y app de demo con reinicio |
| `chat.html` | Chat web para el celular, servido en `GET /terreno/chat` |
| `config.py` | Remitentes autorizados y tiempos de cálculo |
| `msproject.py` | Plan aprobado en XML de MS Project (MSPDI): exportar, leer y `GET /terreno/plan.xml` |
| `gerencia.py`, `gerencia.html` | Vista de gerencia en `GET /terreno/gerencia`: indicadores con semáforo, antes y después por piso, caso real |

## Demo

Desde la raíz, con el motor y el agente instalados (`requirements.txt`) y las dependencias de abastecimiento:

```powershell
.venv\Scripts\python.exe -m uvicorn backend.integraciones.api:crear_app_demo --factory --port 8732
```

Abrir http://127.0.0.1:8732/terreno/chat (desde el celular, con la IP del computador en la misma red y `--host 0.0.0.0`). Es un solo archivo HTML, sin frameworks ni build: burbujas, botones grandes para aprobar, ejemplos de la demo con un toque y un botón para reiniciar. La fuente Mona Sans se carga desde Google Fonts y, sin internet, se usa la del sistema.

La app parte con el caso base de 12 pisos y el programa verificado del motor. Calcular la línea base demora unos 12 s al iniciar y cada propuesta unos 8 s (ver [Tiempos de cálculo](#tiempos-de-cálculo)). `POST /terreno/demo/reiniciar` deja la sesión limpia, sin novedades ni riesgos abiertos, y no vuelve a calcular la línea base. Acepta `{"fecha": "2027-03-06"}` para avanzar el reloj de abastecimiento. `GET /terreno/demo/lotes` muestra el estado de los lotes. Cada sesión registra un corte de bodega simulado del día en 0 kg (`SIM-BOD-DEMO`): sin corte, abastecimiento no propone atrasos de acero y pide el inventario (P0 de abastecimiento).

**Caso 1: imprevisto con propuesta.** El reloj de la sesión es el 1 de marzo de 2027 y HO-P6 está comprometido para el 6 de agosto.

```json
POST /terreno/mensaje
{"mensaje_id": "WA-0001", "remitente": "jefe_obra", "texto": "El hormigón del piso 6 viene atrasado 2 días"}
```

```text
HO-P6: entrega del 6 ago pasa al 8 ago (2 días de atraso). Sin reorganizar, el término se atrasa 12 días.
1) Reprogramacion optima sin costo adicional: 0 días de atraso, $0, 3 cambios (recomendada)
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

**Responder la pregunta.** Si el siguiente mensaje del mismo remitente no es un reporte por sí solo, se suma al anterior con un rótulo y se analiza el conjunto: «El hormigón viene atrasado 2 días» → «¿De qué piso?» → «6» se analiza como «El hormigón viene atrasado 2 días. Piso: 6» y sale la propuesta. La respuesta trae ese texto en `interpretado`, y el chat lo muestra como «Entendí: …». En el caso 2, «No llegó el hormigón» → «6» identifica HO-P6, pero como la entrega aún no vence, vuelve a preguntar (pendiente 1 para Alexis).

**Escenario verificado de Alexis.** `test_normalizador.py` reproduce el escenario `alertas` (13 de febrero de 2027): el aviso de terreno sobre HO-P6 deja la entrega el 19 y los mismos 2 días de impacto que `simular("alertas")`.

## Reglas

- **No se inventan datos.** Cada dato del reporte guarda el fragmento del texto del que salió, y el modelo rechaza datos sin respaldo. Lo vago («un par de días», «a las 3» sin «de la tarde») o contradictorio queda en `null`.
- **Primero se consulta abastecimiento y después se pregunta.** Se consultan el lote por material y piso, la entrega en tránsito, la fecha comprometida y las novedades ya registradas.
- **Días de atraso** = nueva fecha de entrega − fecha comprometida del lote en abastecimiento. «Mañana», «en 2 días» o «el jueves» se resuelven con el reloj de abastecimiento (`svc.hoy`). Un reporte extraído con otra fecha se rechaza.
- **Aviso repetido.** Si el lote ya tiene un `AtrasoDespacho` del mismo día, se pregunta si es el mismo atraso, porque abastecimiento suma los días de cada aviso.
- **Losas.** HO-P* cubre solo los muros. Abastecimiento ya tiene lotes HL-P* (losa y vigas) en el modo integrado, pero el normalizador todavía no los usa y pregunta. Para escaleras no hay lote.
- **Mensajes.** Cada `mensaje_id` se procesa una sola vez. Un reintento devuelve la misma respuesta con `repetido: true`, y el mismo id con otro texto da 409.
- **Remitentes.** Solo los autorizados reportan y aprueban; el resto recibe 403. La lista se define en `CONSTRUCTIQ_TERRENO_REMITENTES="+569…=Ana Pérez;jefe_obra=Jefe de obra"`, y sin esa variable vale `jefe_obra`.
- **Propuestas vencidas.** Si llegó otra novedad desde que se calculó la propuesta, `Integracion.aprobar` la rechaza y el chat pide reenviar el reporte (409).
- **Material antes de su llegada.** Abastecimiento restringe cada partida pendiente a la disponibilidad de su lote antes de llamar al motor, y `Integracion.aprobar` veta la alternativa que use material antes de llegar (commit 7a2bc2e). El chat usa el mismo veto (`Integracion.veto_logistico`, la regla única que también revalida el motor al aprobar): una alternativa vetada no se ofrece como botón y queda en `descartadas` con la razón verificable (fechas, lote y kg cubiertos por bodega), y el detalle va en `vetos` con el `criterio_veto` aplicado, porque tocarla terminaría en 409. Con la prevención activa no debería ocurrir, así que es solo un resguardo.

## Tiempos de cálculo

`time_budget_s` solo corta las variantes de estabilidad y las hipótesis del orquestador. La reprogramación principal (A1) la limita `cp_time_s` del motor, que por defecto es 20 s. Por eso la demo ajusta los dos:

| Variable | Qué controla | Demo |
|---|---|---|
| `CONSTRUCTIQ_TERRENO_TIEMPO_S` | `time_budget_s` de la propuesta | 5 |
| `CONSTRUCTIQ_TERRENO_CP_S` | `cp_time_s`: tiempo de CP-SAT para A1 | 6 |
| `CONSTRUCTIQ_TERRENO_HIPOTESIS_S` | `hypothesis_cp_time_s`: variantes e hipótesis | 2 |

Medición con 12 pisos y «El hormigón del piso 6 viene atrasado 2 días». Se considera correcto si A1 recupera todo el atraso (0 días):

| `time_budget_s` / `cp_time_s` / hipótesis | Tiempo | A1 con 0 días |
|---|---|---|
| 30 / 20 / 8 (motor por defecto) | 22 a 25 s | 2 de 2 |
| 1 / 20 / 8 | 16 a 18 s | 2 de 2 |
| 5 / 4 / 2 | 6 s | 5 de 5 |
| 5 / 5 / 2 | 7 a 10 s | 2 de 3 (una vez quedó con 6 días) |
| **5 / 6 / 2** | **8 s** | **9 de 9** |
| 5 / 7 / 2 | 9 s | 6 de 6 |
| 1 / 2 o 3 / 8 | 9 a 12 s | 0 de 4 (8 días; además activa las hipótesis) |

CP-SAT corre con límite de tiempo y varios hilos, así que no es determinista: bajo 6 s puede perder la solución óptima. En un computador más lento conviene subir `CONSTRUCTIQ_TERRENO_CP_S` a 7 u 8. `test_demo_ho_p6_con_doce_pisos` (slow) imprime el tiempo y exige que la recomendada tenga 0 días.

## Plan aprobado para MS Project

Después de aprobar, el chat muestra el botón «Descargar plan para MS Project». Baja el programa vigente en XML MSPDI, que MS Project abre con Archivo › Abrir (tipo «Formato XML»).

```text
GET /terreno/plan.xml?remitente=jefe_obra&version=2   XML MSPDI (descarga)
GET /terreno/plan/cambios?remitente=jefe_obra         tareas que cambiaron con la última aprobación, y por qué
```

Solo remitentes autorizados (403). Con `version`, si el programa vigente ya es otro, responde 409: así un botón antiguo no baja otro plan sin avisar. El router está en `msproject.py` (`crear_router_msproject`) y lee la sesión sin modificarla: el programa vigente sale de `motor.ws`, la aprobación de `motor.history`, el programa anterior de la `original_schedule` de la propuesta aprobada y el mensaje que la originó de `sesion.mensajes`.

Qué lleva el archivo:

- Una tarea por actividad, agrupadas por piso. Inicio, fin y duración del programa aprobado: las actividades laborales en días del calendario del proyecto, las esperas físicas (curado) en días transcurridos.
- Dependencias con tipo (FS, SS, FF, SF) y desfase. Si el desfase depende de la mezcla, va el del modo elegido.
- Calendario semanal del proyecto (lunes a viernes de 8 a 16 en el caso base).
- Campos Texto1 «ID ConstructIQ», Texto2 «Modo» y Texto3 «Cambio» (por ejemplo «Inicio +2 d (03-03 → 05-03)»). Las tareas movidas llevan en las notas el motivo: el resumen del imprevisto, el mensaje del jefe de obra y quién aprobó.
- Línea base 0 = programa anterior, para ver lo que se movió en el Gantt de seguimiento.
- Restricción «No comenzar antes del» en el inicio aprobado. MS Project no conoce las cuadrillas ni la grúa con que el motor nivela el programa: sin la restricción, al abrir el archivo adelantaría tareas que el motor atrasó a propósito.

No lleva recursos ni asignaciones. Se escribe con `xml.etree` de la biblioteca estándar, sin sumar dependencias a `requirements.txt`. `test_msproject.py` exporta, vuelve a leer y comprueba que se conservan los ids, las fechas, las dependencias y el calendario. No se probó abriéndolo en MS Project (no está instalado en este equipo).

`test_mspdi_lee_el_xml_exportado` vuelve a leer el XML con la librería [`mspdi`](https://pypi.org/project/mspdi/), cuyo autor la verificó abriendo archivos en MS Project. La prueba es opcional: `mspdi` no está en `requirements.txt` y, si no está instalada, la prueba se salta (`pip install mspdi` para correrla). Además compara el orden de los elementos de cada tarea con el que `mspdi` midió en exportes reales. Esa comparación encontró un error: `ConstraintDate` iba justo después de `ConstraintType`. Según `mspdi`, en ese lugar MS Project descarta la fecha sin avisar y el programa vuelve a «lo antes posible». Ahora va después de `CalendarUID`.

## Vista de gerencia

`GET /terreno/gerencia` es un panel para pantalla de computador, con los datos clave para no tener que interpretarlos. Se actualiza solo cada 4 s: cuando el jefe de obra aprueba desde el chat, el panel cambia y marca los indicadores un momento. Los datos están en `GET /terreno/gerencia/resumen` (solo lectura, sin identidad, como los paneles de abastecimiento en modo demo).

| Indicador | De dónde sale | Semáforo |
|---|---|---|
| Desvío del término | Término vigente contra el plan base (versión 1, la `original_schedule` de la primera aprobación). Si hay una propuesta abierta, también muestra cuánto se atrasa si no se decide | Verde sin atraso, ámbar hasta 7 días, rojo sobre 7 |
| Costo estimado del atraso | Días de desvío por el costo diario de la obra, más las primas aprobadas | Gris si hay atraso y no se conoce el costo diario |
| Lotes en riesgo | Lotes en riesgo y las próximas entregas, con la holgura de `Integracion.sensibilidad`: «puede atrasarse hasta X días sin mover el término» | Rojo si un lote mueve el término, ámbar si está en riesgo pero la holgura lo absorbe |
| Decisiones | Aprobadas (`motor.history`) y por decidir (propuestas abiertas) | Ámbar si hay algo por decidir |

**Costo diario.** El caso base no lo trae, y el agente no inventa datos. Sin `CONSTRUCTIQ_COSTO_DIARIO_CLP` (en pesos, por ejemplo `2.500.000`) o `budget.daily_avoidable_cost_clp` en el proyecto, el panel muestra «Sin dato» y dice cuántos días faltan por valorizar.

**Antes y después.** Es un Gantt por piso con el plan anterior a la última aprobación y el vigente. Los pisos cuyas fechas cambiaron quedan en cian.

**Caso real.** Los datos del Edificio Brisas de Costa Laguna salen de `data/caso_base.json`: 18 meses planificados y 23 reales, 2 pisos/mes proyectados y 1,33 reales. El ritmo del motor sale de `docs/motor/calibracion_pisos.json`. Con 2 cuadrillas de enfierradura y 2 de moldaje (2-2-1-1, 6 pisos medidos), el motor da 1,33 pisos/mes. La calibración advierte que es una coincidencia que falta validar con los mentores, y el panel lo dice. El caso base de la demo usa 1-1-1-1, que da 0,94 pisos/mes.

## Equipos y clima

Los avisos de la grúa detenida y del clima no son de material: no pasan por abastecimiento. `ExtractorReglas` los reconoce, el normalizador arma un `DisruptionEvent` y el motor lo replanifica con `ReplanningService.submit_events`, que suma los eventos abiertos anteriores. El chat ofrece «La grúa está parada hasta mañana» como ejemplo de un toque.

| Frase | Evento | Ventana |
|---|---|---|
| «La grúa está parada hasta mañana» | `RESOURCE_UNAVAILABLE` sobre `grua` | Desde hoy hasta las 00:00 de mañana |
| «Se cayó la grúa» | `RESOURCE_UNAVAILABLE` sobre `grua` | No dice hasta cuándo: pregunta |
| «La grúa no funciona por 2 días» | `RESOURCE_UNAVAILABLE` sobre `grua` | Desde hoy, 2 días |
| «Llueve» | `WEATHER` sobre `hor` | No dice hasta cuándo: pregunta |
| «Hay mucho viento, no se puede usar la grúa» | `WEATHER` sobre `grua` | No dice hasta cuándo: pregunta |
| «Mañana se pronostica lluvia» | `WEATHER` sobre `hor` | El día de mañana |

- **Lo que no se dice se pregunta.** Si falta hasta cuándo («¿Hasta cuándo estará detenida la grúa? Por ejemplo: «hasta mañana» o «por 2 días»») o desde cuándo, queda en `null` y se pregunta, igual que con los materiales. La respuesta se suma al aviso: «Se cayó la grúa» → «por 10 días» se analiza como «Se cayó la grúa. por 10 días».
- **Inicio.** El presente («está parada», «se cayó», «llueve») es hoy. Un día dicho fuera de «hasta» («mañana se pronostica», «desde el lunes») es ese día.
- **Fin.** «hasta mañana» o «hasta el jueves» es el día en que se vuelve a trabajar. «por 2 días» se cuenta desde el inicio. Si el término y la duración no coinciden, se pregunta cuál es el correcto.
- **Horas.** Usan la misma convención que abastecimiento (`comparacion._hora`): las 00:00 de cada día en horas desde el inicio del proyecto, nunca antes del corte. El calendario laboral lo aplica el motor. Si la detención termina antes del programa vigente, la respuesta es `sin_cambios`.
- **Recursos expuestos al clima.** El motor pide en `WEATHER` la lista de recursos detenidos. Si el mensaje nombra uno («no se puede usar la grúa»), se usa ese. Si no, se aplica `EXPUESTOS_CLIMA` en `normalizador.py`: con lluvia no se hormigona (`hor`) y con viento la grúa no opera (`grua`). Es un criterio del equipo, no un dato del mensaje: queda en la evidencia del evento y hay que validarlo con los mentores.
- **Validación.** El evento se valida con `validate_event` antes de enviarlo. Si el motor no lo acepta, el chat responde con los problemas que encontró. La propuesta respeta el veto logístico como cualquier otra (ver abajo).

Con el caso de 12 pisos y los tiempos de la demo, «La grúa está parada hasta mañana», «por 2 días» y «hasta el viernes» responden en unos 5 s, y el término no se atrasa: el programa absorbe esas detenciones al partir la obra. Lo cubren `test_frases_de_equipos_y_clima` (extractor), las pruebas de eventos de `test_normalizador.py` y `test_flujo_completo_de_un_evento_de_grua` (aviso, pregunta, propuesta, aprobación y conciliación).

## Aprobación de eventos que no son de material

Las propuestas de material salen de `Integracion.proponer` y se aprueban con `Integracion.aprobar`, que comprueba que el corte de abastecimiento siga vigente. Los eventos de grúa o clima (`RESOURCE_UNAVAILABLE`, `WEATHER`) van directo al motor con `ReplanningService.submit_events` y no tienen ficha de abastecimiento. `SesionTerreno.aprobar` revisa primero el estado de la propuesta y el veto con la regla única (para responder con la razón verificable) y aprueba con `motor.approve`: el guardián que `Integracion` registra en el motor (`register_approval_guard`) revalida el veto con el estado vigente y con los candados tomados, y luego se llama a `Integracion.conciliar()` para que los lotes y los ciclos sigan el programa nuevo. Si el motor no tiene ese guardián, el chat no aprueba.

**Veto único (P0 de Alexis).** Antes, el chat evaluaba las propuestas directas con `material_fuera_de_plazo(..., asignacion=None)`: trataba todo el acero como pendiente de despacho y vetaba ciclos cubiertos por reservas de bodega, mientras el guardián del motor (PR #15) calculaba la asignación con el corte vigente y aprobaba la misma alternativa. Ahora hay una sola regla, `Integracion.veto_logistico(propuesta)`, que usan el chat, `Integracion.aprobar` y el guardián del motor. Declara el criterio aplicado: `ficha`, `corte_vigente`, o `prudente_*` cuando no hay corte verificable o las reservas no se pueden asignar (entonces se veta todo el acero que depende del despacho). Lo cubren `test_veto_unico.py` (incluido el caso de los 29.001 kg de AC-P2 reservados, por grúa y por clima, y una prueba de propiedades) y `test_veto_llm.py` (misma factibilidad sin LLM, con LLM activo y con respaldo determinista).

## Pendientes

**Para Alexis (abastecimiento)**

1. **Novedad de «no recibido».** Con el reloj en la fecha de entrega, la simulación marca el lote como recibido automáticamente (`auto_avance`). Un «no llegó el hormigón, llega en 2 días» dicho ese día choca con ese estado, y el normalizador pregunta «¿confirmas que no llegó?». Hace falta una novedad que revierta la llegada simulada (entrega vencida no es entrega recibida). Por eso la demo usa «viene atrasado 2 días».

**Resuelto**

- **Partidas del lote agregado** (antes pendiente 2). `Integracion.preparar` restringía solo las partidas que empezaban antes de la nueva disponibilidad, y con 2 pisos el motor adelantaba MUR4 de HO-P2 antes de que llegara el hormigón. Lo resolvió 7a2bc2e (prevención y veto). `test_demo_de_punta_a_punta` ahora exige que, tras aprobar, HO-P2 no quede en riesgo.

**De este módulo**

- Frases de cuadrillas (ausencia de una cuadrilla) hacia `RESOURCE_UNAVAILABLE`. La grúa y el clima ya están (ver [Equipos y clima](#equipos-y-clima)).
- Duraciones en horas («la grúa está parada 4 horas»): hoy la ventana se cuenta en días.
- Extractor con LLM que implemente el protocolo `Extractor`, con `ExtractorReglas` como respaldo sin red.
- Audio con Whisper.
- MS Project de ida: importar el XML del cliente a `Project` y, al exportar, parchear solo el inicio y el fin de las tareas cambiadas en su propio archivo (hoy se genera un XML nuevo desde el caso base). Es la prueba que pide `docs/integraciones.md` para declarar real el conector. Falta también probar el archivo en MS Project.
- La sesión vive en la memoria de un proceso: los ids procesados y las aprobaciones se pierden al reiniciar.

## Pruebas y no determinismo

Las fechas de los lotes salen de la línea base del motor, que CP-SAT calcula con límite de tiempo. Con el CPU cargado la línea base cambia (con 2 pisos se midieron 1592, 1616 y 1640 h), y con ella pueden moverse las fechas de entrega. Por eso las pruebas de la API leen las fechas de la sesión (`GET /terreno/demo/lotes`) en vez de suponerlas. `test_sin_piso_usa_la_entrega_en_transito` suponía que HO-P1 se entregaba el 8 de marzo, y eso la volvía inestable.

En el CI la línea base dejó el hormigón del piso 2 el 12 o 13 de abril, en vez del 2, y fallaron dos pruebas más. `test_mensaje_completo_no_se_mezcla_con_la_pregunta_anterior` tenía el «4 de abril» escrito a mano, y ahora arma el aviso con la entrega de HO-P2 más 2 días (`aviso_de_planta`). `test_aprobacion_directa_respeta_el_veto_de_abastecimiento` exigía que HO-P2 fuera el único lote vetado. La propuesta de la grúa sale directo del motor, sin las restricciones de suministro, y según la línea base puede adelantar partidas de otros lotes, así que ahora basta con que HO-P2 esté entre los vetados. Las fechas de `test_normalizador.py` salen de `servicio_base()`, que no usa el motor, así que no cambian.

Otra fuente de inestabilidad: con un atraso de solo 2 días, la línea base puede tener holgura y entonces el motor no ve impacto y responde `sin_cambios`. Por eso las pruebas que exigen una propuesta usan un atraso de 20 días (`ATRASO_CON_IMPACTO`). `test_mensaje_completo_no_se_mezcla_con_la_pregunta_anterior` solo comprueba que el mensaje se analice solo y registre la novedad, y acepta `propuesta` o `sin_cambios`. La demo de 12 pisos con HO-P6 y 2 días sigue en la prueba slow, que el CI sí corre en el paso «Demo integrada de 12 pisos» (`pytest -m slow backend/integraciones/test_api.py`). Es la única prueba del CI que depende de que 2 días de atraso tengan impacto.

Para revisar una prueba nueva con otra línea base, se puede calcular la línea base con el piso 2 retrasado (una restricción de inicio solo para el cálculo) y usarla sobre el proyecto original. Así se reprodujeron las dos fallas del CI, y con el arreglo pasaron todas con la entrega de HO-P2 entre el 2 y el 19 de abril.
