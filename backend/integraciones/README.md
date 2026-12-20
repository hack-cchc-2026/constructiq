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
| `chat.html` | Chat web para el celular, servido en `GET /terreno/chat`, con notas de voz (tocar para grabar y tocar para terminar) y respuesta hablada |
| `voz.py` | Modelos de voz: Whisper large-v3-turbo y small (faster-whisper) y Kokoro, todos locales |
| `voz_api.py` | Endpoints de voz: texto en vivo por WebSocket, voz del agente y transcripción de archivos |
| `config.py` | Remitentes autorizados y tiempos de cálculo |
| `nombres.py` | Una sola traducción de códigos a nombres amigables (solo presentación, ver [Nombres amigables](#nombres-amigables)) |
| `msproject.py` | Plan aprobado en XML de MS Project (MSPDI): exportar, leer y `GET /terreno/plan.xml` |
| `textos.py` | Textos del chat para la demo: costo total de cada opción, párrafo del ahorro y días redondeados del Gantt (solo presentación, ver [Textos del chat](#textos-del-chat)) |
| `gantt.py` | Mini Gantt de antes y después para el chat: `GET /terreno/plan/gantt` y `GET /terreno/propuesta/{id}/gantt` (ver [Ver el plan en el chat](#ver-el-plan-en-el-chat)) |
| `ajuste.py` | Condiciones del jefe de obra («no puedo gastar más de 800 mil», «sin horas extra») a `FeedbackConstraints`, con el monto leído por reglas propias |
| `analisis.py` | Objeto del panel «Ver análisis del agente» ([contrato](../../docs/contrato_analisis.md)): actividad, restricciones, alternativas, Pareto, costos y riesgos, diagnóstico |
| `gerencia.py`, `gerencia.html` | Vista de gerencia en `GET /terreno/gerencia`: estado del programa, visor de la torre, riesgos, desviaciones, acciones, presupuesto y caso real |
| `portada.html` | Portada en `GET /`: dos botones, «Chat del jefe de obra» y «Gerencia» |
| `static/visor3d.js`, `static/vendor/three/` | Visor 3D de la torre (Three.js r180 vendorizado, sin CDN), servido en `GET /terreno/gerencia/static/…` |

## Demo

Desde la raíz, con el motor y el agente instalados (`requirements.txt`) y las dependencias de abastecimiento:

```powershell
.venv\Scripts\python.exe -m uvicorn backend.integraciones.api:crear_app_demo --factory --port 8732
```

Con GPU NVIDIA en Windows, `scripts\demo-gpu.ps1` hace lo mismo con la voz en la GPU (ver [Voz con GPU](#voz-con-gpu)).

Abrir http://127.0.0.1:8732/: la portada lleva al chat del jefe de obra (`/terreno/chat`) y a la vista de gerencia (`/terreno/gerencia`). Desde el celular, con la IP del computador en la misma red y `--host 0.0.0.0`. El chat es un solo archivo HTML, sin frameworks ni build: burbujas, botones grandes para aprobar, ejemplos de la demo con un toque y un botón para reiniciar. La fuente Mona Sans se carga desde Google Fonts y, sin internet, se usa la del sistema.

La app parte con el caso base de 12 pisos y el programa verificado del motor. Calcular la línea base demora unos 12 s al iniciar y la propuesta de la frase de la demo unos 5 s con recuperación rápida (ver [Tiempos de cálculo](#tiempos-de-cálculo)). **Reloj de la demo.** El reloj de abastecimiento parte el **1 de julio de 2027**: los primeros pisos ya avanzan, así que la torre de gerencia no parte gris, y HO-P6 (6 de agosto) todavía no llega. Se cambia con `CONSTRUCTIQ_DEMO_FECHA=2027-05-03`, o `CONSTRUCTIQ_DEMO_FECHA=inicio` para partir con el reloj del caso (1 de marzo). La fecha por defecto es la del caso de 12 pisos: con otro número de pisos (`crear_app_demo(pisos=2)`, las pruebas) parte con el reloj del caso salvo que se declare la variable. El 1 de julio, «El hormigón del piso 6 viene atrasado 5 días» da +7 → 0 días, $0 y 6 cambios: 3 de 3 corridas con main después de #36 (procesos nuevos, `crear_app_demo()`, extractor de reglas porque no hay `ANTHROPIC_API_KEY` ni `CONSTRUCTIQ_LLM`), con la propuesta en 4,0 a 4,2 s.

`POST /terreno/demo/reiniciar` deja la sesión limpia, sin novedades ni riesgos abiertos, y no vuelve a calcular la línea base. Sin cuerpo (el botón «Reiniciar» del chat) vuelve a la fecha con que partió la demo. `{"fecha": "2027-07-06"}` avanza el reloj a otra fecha y `{"fecha": null}` vuelve al inicio del caso. Reiniciar también limpia la gerencia: versión 1, sin el rótulo «reprogramado» en el visor ni «Piso 6: motivó una propuesta del chat» (`test_demo.py`). `GET /terreno/demo/lotes` muestra el estado de los lotes. Cada sesión registra un corte de bodega simulado del día en 0 kg (`SIM-BOD-DEMO`): sin corte, abastecimiento no propone atrasos de acero y pide el inventario (P0 de abastecimiento).

**Caso 1: imprevisto con propuesta.** El reloj de la sesión es el 1 de julio de 2027 y HO-P6 está comprometido para el 6 de agosto.

```json
POST /terreno/mensaje
{"mensaje_id": "WA-0001", "remitente": "jefe_obra", "texto": "El hormigón del piso 6 viene atrasado 5 días"}
```

```text
HO-P6: entrega del 6 ago pasa al 11 ago (5 días de atraso). Sin reorganizar, el término se atrasa 7 días.
1) Reprogramación verificada: 0 días de atraso, $0 extra, 6 cambios (recomendada)
2) Mantener el programa actual: 7 días de atraso, ≈ $6,0 M por atraso, 222 partidas se atrasan
Toca una opción para aprobarla.
```

Encima de las opciones, el chat muestra el ahorro: «Recuperar los 7 días ahorra unos $6,0 M en gastos generales (supuesto: 50 % evitables).» (ver [Textos del chat](#textos-del-chat)).

La respuesta trae además `propuesta_id` y, para cada opción, `alternativa_id`, `dias_atraso`, `costo_clp` (la prima adicional), `costo_atraso_clp`, `costo_texto`, `cambios` y `cambios_texto`. El número de cambios puede variar entre ejecuciones porque CP-SAT calcula con tiempo límite. Aprobar es un toque:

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

## Nombres amigables

`nombres.py` traduce los códigos internos para el público de la demo, y solo al responder (`api.py` y el router de gerencia). Los ids, los endpoints, el motor, el XML de MS Project y las pruebas del canal siguen con los códigos.

| Código | Nombre completo | Corto (chat) |
|---|---|---|
| `HO-P6` / `HL-P2` / `AC-P6` | Hormigón de muros, piso 6 / Hormigón de losa, piso 2 / Acero, piso 6 | Hormigón muros P6 / Hormigón losa P2 / Acero P6 |
| `P07-LOS2-hormigon_losa` | Hormigón de losa, piso 7, sector 2 (igual con muros, moldaje, enfierradura y descimbre) | Hormigón losa P7-S2 |
| `Mantener orden vigente (pasivo)` | Mantener el programa actual | |

- **Chat.** El texto usa nombres completos; si pasa de 600 caracteres, usa los cortos. La respuesta trae `codigos` (nombre → código) y el chat muestra el código al pasar el mouse.
- **Panel y gerencia.** Nombre completo y el código en chico al lado, «Hormigón de muros, piso 6 (HO-P6)». Los campos `lote`, `lote_id` y `partida` siguen con el código, y `lote_nombre` / `partida_nombre` traen el nombre.
- La traducción se aplica una sola vez: no se vuelve a pasar sobre un texto ya traducido.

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

`time_budget_s` es el plazo global de la corrida y también limita a CP-SAT de A1. Con **recuperación rápida** (activa por defecto en la demo), A1 primero busca un programa que no atrase el término a costo incremental 0, con el programa aprobado como pista. Si lo encuentra y pasa el verificador, responde sin agotar el presupuesto (FEASIBLE, no se declara óptimo); si no, sigue la búsqueda general con el tiempo que quede. Medición y experimentos en [docs/motor/rendimiento_demo.md](../../docs/motor/rendimiento_demo.md): HO-P6 con 5 días recupera los 7 días del pasivo a $0 en 20 de 20 corridas, p50 5,0 s y p95 5,8 s (antes 17,3 s con CP-SAT 10 s). A1 corre después del corte, el pasivo y el portafolio heurístico (~1,2 s con 12 pisos): `time_budget_s` debe cubrir `cp_time_s` + 1,5 s; si no, `ConfigCalculo.desde_entorno()` lo advierte en el log. Esa condición es nominal: el tiempo efectivo de CP-SAT queda en la traza (`limit_s`) y en la decisión `reprogramacion_resultado`.

| Variable | Qué controla | Demo |
|---|---|---|
| `CONSTRUCTIQ_TERRENO_TIEMPO_S` | `time_budget_s`: plazo global de la propuesta | 10 |
| `CONSTRUCTIQ_TERRENO_CP_S` | `cp_time_s`: tiempo de CP-SAT para A1 | 8 |
| `CONSTRUCTIQ_TERRENO_HIPOTESIS_S` | `hypothesis_cp_time_s`: variantes e hipótesis | 1 |
| `CONSTRUCTIQ_TERRENO_RECUPERACION_RAPIDA` | `0` desactiva la recuperación rápida | 1 |

**Frase de la demo: «El hormigón del piso 6 viene atrasado 5 días».** Sin reorganizar, el término se atrasa 7 días, y la «Reprogramación verificada» recupera todo el atraso (0 días, $0). Con 2 días de atraso, el que se usaba antes, la línea base suele absorber el atraso con su holgura y no hay nada que recuperar.

**Regresión HO-P6 con 20 días (19 dic 2026).** Con 5 / 6 / 2 a A1 le quedaban ~4,7 s de CP-SAT. A veces su mejor candidato era el propio programa pasivo, y el chat mostraba solo «Mantener orden vigente» sin explicar por qué. Diagnóstico, matriz de 6 atrasos × 4 configuraciones y tabla antes/después en [docs/motor/diagnostico_ho_p6.md](../../docs/motor/diagnostico_ho_p6.md). Desde entonces:
- el canal deduplica por **huella del programa** (antes por plazo, costo y cambios, que ocultaba programas distintos);
- el motor marca con `same_schedule_as` una alternativa con el mismo programa que otra anterior (no se aprueba ni compite en Pareto; el pasivo queda como referencia);
- la respuesta trae `nota_calculo`: sin mejora en el tiempo dado (sin afirmar que el atraso sea inevitable), mejor programa encontrado sin óptimo demostrado, u óptimo demostrado (brecha 0).

**Referencia de benchmark, sin recuperación rápida** (medición de Ignacio, PR #22). 12 pisos y HO-P6 con 5 días. Cada corrida es un proceso nuevo, con su propia línea base, como al iniciar la demo. Se considera correcto si el pasivo atrasa el término y la recomendada queda en 0 días. `time_budget_s` se subió en proporción a `cp_time_s` (1,5 veces):

| `cp_time_s` / `time_budget_s` | Pasivo | Recomendada con 0 días | Tiempo de la propuesta |
|---|---|---|---|
| 6 / 5 (los valores anteriores) | +7 días en 5 de 5 | 1 de 5: en las otras 4 solo ofrece mantener el orden (+7) | 7,4 a 11,0 s |
| **7 / 10,5** | **+7 días en 5 de 5** | **5 de 5** | **13,1 a 14,1 s** |
| 8 / 12 | +7 días en 5 de 5 | 5 de 5 | 13,9 a 15,9 s |
| 9 / 13,5 | +7 días en 5 de 5 | 5 de 5 | 15,9 a 16,3 s |
| 10 / 15 | +7 días en 5 de 5 | 5 de 5 | 17,1 a 18,4 s |

La fila 6 / 5 se midió antes de fusionar el PR #17 (veto logístico único). Las demás, con #17 en `main`, salvo 10 / 15, que también es anterior.

El impacto pasivo no cambió con más tiempo. Lo que cambia es si el motor alcanza a encontrar y verificar la reprogramación que recupera todo el atraso. Con esta medición la demo usó 7 / 10,5, el mínimo probado que la encontró siempre, hasta adoptar la recuperación rápida (10 / 8 / 1): con la misma línea base congelada, 7 / 10,5 dio p50 12,6 s en 5 de 5 y 10 / 8 / 1 rápida p50 5,0 s en 20 de 20 ([rendimiento_demo.md](../../docs/motor/rendimiento_demo.md)). Mientras calcula, el chat muestra los segundos transcurridos y «El agente está evaluando alternativas y verificando que se puedan ejecutar».

CP-SAT corre con límite de tiempo y varios hilos, así que no es determinista. No está demostrado que la configuración rápida encuentre siempre la recuperación; la encontró en 20 de 20 corridas. En un computador más lento conviene subir `CONSTRUCTIQ_TERRENO_CP_S` y `CONSTRUCTIQ_TERRENO_TIEMPO_S`, o volver a la referencia con `CONSTRUCTIQ_TERRENO_RECUPERACION_RAPIDA=0` y 10,5 / 7 / 2. `test_demo_ho_p6_con_doce_pisos` (slow, en CI) es funcional e independiente del hardware: impacto pasivo positivo, alternativa recuperadora, costo 0, verificación, aprobación, sin vetos e integridad del programa. La latencia se mide aparte: `pytest -m benchmark -s backend/integraciones/test_benchmark_demo.py`.

## Textos del chat

Solo presentación (`textos.py`): los montos salen de lo que ya calculan el motor (prima adicional de cada alternativa) y abastecimiento (`EscenarioAhorro`: costo diario evitable y ahorro en gastos generales). Aquí solo se suman y se redactan.

- **Costo de cada opción.** Costo total = prima adicional + días de atraso × el costo diario evitable del párrafo del ahorro (el configurado con `CONSTRUCTIQ_COSTO_DIARIO_CLP` o el proyecto; sin él, el 50 % de los gastos generales de referencia, $859.599 por día). Con atraso: «≈ $6,0 M por atraso», más « + $X extra» si tiene prima. Sin atraso: «$0 extra» o «$X extra». Sin costo diario: «costo del atraso sin dato». Una prima desconocida (`cost_known` falso, o una hipótesis en $0 sin costo horario de las cuadrillas, como el turno extendido) dice «costo extra sin dato», nunca «$0». Una opción con días de atraso nunca muestra solo «$0».
- **Cambios.** «Mantener el programa actual» dice «222 partidas se atrasan»; las demás, «6 cambios».
- **Ahorro.** «Recuperar los 7 días ahorra unos $6,0 M en gastos generales (supuesto: 50 % evitables).» (`estimacion_gg.resumen_chat`), y debajo, en chico, el detalle en UF (`detalle_chat`): «Detalle: 7 días × 38,52 UF por día = 269,67 UF, unos $6.017.190 al valor de la UF del contrato ($22.313,43). Supuesto: se evita el 50 % de los gastos generales.» Chat y gerencia arman el mismo objeto con `textos.con_resumen_chat`. `estimacion_gg.resumen` conserva el texto de abastecimiento, que ya no se muestra.
- **Desglose.** En «Ver análisis del agente», «Costos y riesgos»: prima, costo del atraso y total por alternativa, el costo diario con su fuente, y el ahorro en UF y pesos.
- **Duraciones en la gerencia.** `/terreno/gerencia/resumen` pasa por `textos.horas_en_dias` todo lo que entrega: cualquier «N h», aunque lo redacte otro módulo (p. ej. «se mueve el término de obra en 24 h» del borrador de abastecimiento), se muestra en días redondeados («1 día», «3 días»; bajo medio día, «<1 día»). Solo `estimacion_gg` queda igual al del chat; lo que se ve de él ya está en días.
- **Nombres.** «Menor perturbación (plazo <= óptimo + 72 h)» se muestra como «Mínimos cambios (hasta 3 días más que el óptimo)» (`nombres.py`).
- Con HO-P6 (5 días, 12 pisos, 1 de julio) el texto mide 571 caracteres. Lo prueban `test_textos.py` (hormigón del piso 6, grúa con turno extendido, sin costo diario, ahorro y redondeo del Gantt) y `test_demo_de_punta_a_punta`.

## Ver el plan en el chat

Después de aprobar, la burbuja de confirmación trae la tarjeta **«Ver plan»**: se despliega dentro del chat con un mini Gantt del plan anterior y el nuevo, y debajo queda el botón «Descargar plan para MS Project». Cada opción de una propuesta trae además un enlace chico **«Ver cambios»** con el mismo Gantt, el plan vigente contra esa alternativa, antes de aprobarla.

```text
GET /terreno/plan/gantt?remitente=jefe_obra&version=2               última aprobación: plan anterior → vigente
GET /terreno/propuesta/{id}/gantt?remitente=jefe_obra&alternativa=A1  plan vigente → una opción de la propuesta
```

Los dos leen programas que la sesión ya tiene (`gantt.py`, sin llamar al motor): el vigente y la `original_schedule` de la propuesta aprobada, igual que `/terreno/plan/cambios`, o el programa guardado de cada alternativa. Solo remitentes autorizados (403); con `version`, 409 si el vigente ya es otro; propuesta o alternativa desconocida, 404.

- **Qué filas van.** Solo lo que cambió y su vecindad: la ventana es de 6 semanas y parte una semana antes del primer cambio, donde nace el imprevisto (o en hoy, si está a menos de 3 semanas antes). Entran las partidas que cambiaron en la ventana y, para dar contexto, las que no cambiaron en los mismos pisos. Se ven 10 filas, primero las que cambiaron, y el resto (hasta 30) con «Ver N más». El encabezado dice cuántas partidas cambian y cuántas quedan fuera de la ventana (están en el XML).
- **Cada fila.** Nombre corto de `nombres.py` en dos líneas («Hormigón muros» / «Piso 6 · sector 2 · +10 d»; si el subtítulo no cabe en la columna, «P6 · S2 · +10 d»), para que el piso y el sector no se corten en el celular. La barra del plan anterior va en gris tenue y punteada, y la del plan nuevo encima: naranjo `#FF6B1A` con «+N d» o «−N d» en días redondeados, nunca horas ni decimales («<1 d» si es menos de medio día; el dato exacto va en `desplazamiento_h` y en las fechas de la fila) si se movió, cian `#43C6DB` si no. La línea vertical punteada es hoy (reloj de abastecimiento); si cae fuera de la ventana, una marca «← hoy 1 jul» en el encabezado.
- **Encabezado.** «Plan versión 2 · término: 24 mar 2028 (sin cambios)» o «(+7 días)», en días redondeados (`termino_texto`; «<1 día» si es menos de medio día). En una opción: «Si apruebas esta opción · término: …». La fecha sale de `msproject.fecha_termino` (inicio del proyecto + `makespan_h`, en la zona del proyecto), la misma función del término vigente y base de la gerencia. Con la demo de 12 pisos y el reloj en julio, las dos muestran 24 mar 2028 antes y después de aprobar HO-P6. Una fecha distinta solo aparece si se comparan sesiones distintas (otro proceso u otro reloj de la demo), porque la línea base de CP-SAT cambia.
- **Celular y PC.** HTML y SVG dentro de `chat.html`, sin librerías. La burbuja pasa a ancho completo al abrir el Gantt; la columna de nombres queda fija y solo el Gantt se desliza en horizontal (al menos 8 px por día). En el PC la escala llena el ancho. La barra de scroll del Gantt es oscura (fondo `#0b0d0e`, pulgar `#2a2f33`, naranjo al pasar el mouse en Chrome y Edge; Firefox usa `scrollbar-color`, sin hover). Se revisó en Edge sin ventana a 390 × 844 y a 1280 × 900 con la demo de 12 pisos y HO-P6: sin scroll horizontal fuera del Gantt.
- Lo prueban `test_gantt.py` (filas, ventana, término y etiquetas calculados aparte, sin calcular otra propuesta, errores) y `test_el_chat_dibuja_el_plan`.

## Plan aprobado para MS Project

Después de aprobar, el chat muestra el botón «Descargar plan para MS Project», debajo de «Ver plan». Baja el programa vigente en XML MSPDI, que MS Project abre con Archivo › Abrir (tipo «Formato XML»).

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

`GET /terreno/gerencia` es un panel para pantalla de computador, con los datos clave para no tener que interpretarlos. Se actualiza solo cada 4 s. Cuando el jefe de obra aprueba desde el chat, el panel cambia sin recargar, y el estado y el visor se marcan un momento. Los datos están en `GET /terreno/gerencia/resumen` (solo lectura, sin identidad, como los paneles de abastecimiento en modo demo). Los bloques, de arriba hacia abajo:

| Bloque | De dónde sale | Semáforo |
|---|---|---|
| 1. Estado del programa | Término vigente contra el plan base (versión 1, la `original_schedule` de la primera aprobación): «Atrasado 7 días», «Al día» o «Adelantado». Si hay una propuesta abierta, dice cuánto se atrasa el término si no se decide | Verde sin atraso, ámbar hasta 7 días, rojo sobre 7 |
| 2. Visor de la obra | Torre 3D en alambre isométrico, un volumen por piso (ver [Visor 3D](#visor-3d)). Al lado, la barra de avance | Verde terminado, cian en ejecución, naranjo atrasado o con un imprevisto abierto (con pulso), líneas tenues pendiente |
| 3. Principales riesgos de desviación | Lotes en riesgo y las próximas entregas, hasta 5, ordenados por impacto. La holgura sale de `Integracion.sensibilidad`: «HO-P7 puede atrasarse hasta el 12 de agosto sin mover el término» | Rojo si el lote ya mueve el término, ámbar si está en riesgo o tiene 2 días de holgura o menos |
| 4. Principales desviaciones | Pisos que terminan después que en el plan base, con días y causa. El piso del lote lleva el aviso del chat. Los de arriba dicen «Arrastre de Hormigón de muros, piso 6». Los de abajo, si la reprogramación los movió, dicen «Reprogramación por…» | Rojo sobre 7 días |
| 5. Propuestas de acción de mejora | Propuestas abiertas del motor, «pendiente de decisión», con las mismas opciones, los mismos nombres y el mismo costo total que el chat («$0 extra», «≈ $6,0 M por atraso», «costo extra sin dato»), y el párrafo del ahorro. Gestiones de abastecimiento para los lotes en riesgo (`logistica.informe`), con su responsable. Las últimas decisiones aprobadas, con lo que recuperaron del atraso que dejaba no decidir: «Recupera los 7 días: el término no se mueve» o «Recupera 1 de 7 días (término +6 días)». Cada una con impacto en días, costo y quién aprueba | — |
| 6. Presupuesto | Base contra costo estimado vigente, desviación en $ y %, y la suma de los cambios aprobados | Gris si falta un dato para valorizar, rojo sobre 5 % |

### Visor 3D

`static/visor3d.js` dibuja la torre con Three.js (r180, `static/vendor/three`, integridad del tarball de npm en `VERSION.txt`). No usa CDN, así que la demo funciona sin internet. Las fuentes Mona Sans y JetBrains Mono vienen de Google Fonts; sin internet se usan las del sistema.

- **Colores.** Salen de `visor.pisos` del resumen. Verde = terminado, cian = en ejecución (con el avance como relleno) y líneas tenues = pendiente. Naranjo con pulso = atrasado frente al plan base o con `imprevisto_abierto`, es decir, el lote de una propuesta abierta o un lote en riesgo. `afectado` sigue marcando también los pisos de propuestas aprobadas, para las desviaciones y los resaltes.
- **Al aprobar en el chat.** La siguiente lectura (cada 4 s) cambia los colores con una transición de ~0,6 s y un destello en los pisos que cambiaron. La escena no se recrea. Si la reprogramación recupera el atraso, el piso del imprevisto vuelve a su color y queda rotulado «reprogramado». La primera lectura después de aprobar recalcula las holguras y puede tardar unos segundos (en la medición, el panel mostró la versión 2 a los 8,5 s).
- **Ficha al pasar el mouse.** Piso, estado, partida en curso o próxima con su nombre amigable (`actividad`), avance, fechas del plan base (`inicio_base`, `fin_base`), fechas vigentes y desvío en días.
- **Movimiento.** Gira solo, lento, y se puede arrastrar para girarlo. La rotación se detiene con el mouse sobre un piso. Con `prefers-reduced-motion` no hay rotación automática, pulso ni destello, y los colores cambian sin transición.
- **Sin WebGL**, o si el módulo no carga, queda la torre SVG estática con los mismos colores.

Se probó en Edge sin ventana (SwiftShader) con la demo de 12 pisos: torre, ficha, transición al aprobar HO-P6, movimiento reducido y respaldo sin WebGL. `test_el_visor_3d_se_sirve_sin_internet` comprueba que los módulos se sirvan como JavaScript y que no haya scripts desde internet.

**Avance.** La demo no registra avance real: todas las actividades parten `PLANNED`. El visor calcula el avance programado al día de la obra (reloj de abastecimiento), ponderado por duración, y lo rotula «Avance programado a la fecha». Al calcular una propuesta, el motor congela el avance en el corte (`freeze_progress`): las partidas anteriores al reloj de la simulación quedan terminadas o en curso. Ese avance sale de la simulación de abastecimiento (`auto_avance`), no de un reporte de terreno, y se rotula «Avance simulado a la fecha». Solo sin la simulación se rotula «Avance real».

**Lo que falta queda «Sin dato».** El caso base no trae presupuesto en pesos ni costo diario, y el agente no inventa datos. El equipo puede declarar dos supuestos:
- `CONSTRUCTIQ_COSTO_DIARIO_CLP`, o `budget.daily_avoidable_cost_clp` en el proyecto, valoriza los días de atraso.
- `CONSTRUCTIQ_VALOR_UF_CLP` convierte a pesos el presupuesto de materiales del alcance logístico (Anexo AB, en UF de 2012), que se usa como base si el proyecto no trae `budget.limit_clp`.

Ambos son montos en pesos, por ejemplo `2.500.000`. Sin ellos, el panel muestra «Sin dato» y explica qué falta.

**Caso real.** Los datos del Edificio Brisas de Costa Laguna salen de `data/caso_base.json`: 18 meses planificados y 23 reales, 2 pisos/mes proyectados y 1,33 reales. El ritmo del motor sale de `docs/motor/calibracion_pisos.json`. Con 2 cuadrillas de enfierradura y 2 de moldaje (2-2-1-1, 6 pisos medidos), el motor da 1,33 pisos/mes. La calibración advierte que es una coincidencia que falta validar con los mentores, y el panel lo dice. El caso base de la demo usa 1-1-1-1, que da 0,94 pisos/mes.

## Equipos y clima

Los avisos de la grúa detenida y del clima no son de material: no pasan por abastecimiento. `ExtractorReglas` los reconoce, el normalizador arma un `DisruptionEvent` y el motor lo replanifica con `ReplanningService.submit_events`, que suma los eventos abiertos anteriores. El chat ofrece «La grúa no funciona por 5 días» como ejemplo de un toque.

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

Con el caso de 12 pisos y los tiempos anteriores a la recuperación rápida (cp 7 s, presupuesto 10,5 s), «La grúa no funciona por N días» respondía en 11 a 13 s. Con 10 / 8 / 1 y recuperación rápida (main con #21 y #26, 19 dic 2026, 3 procesos nuevos, sin LLM), «La grúa no funciona por 5 días» atrasa el término 7 días sin reorganizar. La reprogramación deja 6 días ($0), es decir, recupera 1, y responde en 10,6 s en las tres corridas. La búsqueda rápida no encuentra un programa sin atraso y sigue la búsqueda general con el tiempo que queda («mejor programa encontrado en 7-8 s de cálculo»). En las mismas condiciones, «El hormigón del piso 6 viene atrasado 5 días» da +7 → 0 en 6,0 a 6,4 s. Con 1 a 4 días el término no se atrasa: el programa absorbe la detención al partir la obra. Con 5 días se atrasa 7 días sin reorganizar (4 de 4 corridas, en dos procesos), y por eso el ejemplo del chat usa 5 días. Con 10 días la reprogramación recupera 2 de esos 7 días. Lo cubren `test_frases_de_equipos_y_clima` (extractor), las pruebas de eventos de `test_normalizador.py` y `test_flujo_completo_de_un_evento_de_grua` (aviso, pregunta, propuesta, aprobación y conciliación).

## Ajustar, análisis del agente y diagnóstico

Cada propuesta del chat trae dos controles más: **Ajustar** y **Ver análisis del agente**. El objeto que llena el panel está acordado con Benjamín en [docs/contrato_analisis.md](../../docs/contrato_analisis.md), que también lista lo que el motor todavía no entrega.

| Endpoint | Qué hace |
|---|---|
| `POST /terreno/ajustar` | `{mensaje_id, propuesta_id, remitente, texto}`: interpreta las condiciones y recalcula |
| `POST /terreno/hipotesis` | `{mensaje_id, propuesta_id, remitente, tipo}`: recalcula probando un tipo de `HYPOTHESIS_KINDS` |
| `GET /terreno/propuesta/{id}/analisis?remitente=…` | El panel. El costo del atraso usa `CONSTRUCTIQ_COSTO_DIARIO_CLP`, el presupuesto del proyecto o, sin ellos, el costo diario evitable de la simulación de gastos generales (el mismo del chat); sin escenario, «Sin dato» |

**Ajustar.** El chat queda en modo ajuste y el próximo mensaje es una condición. `ajuste.interpretar` lee el tope de costo con reglas propias, porque `parse_feedback` (backend/agente) lee «800 mil» como 800 pesos y no reconoce «gastar más de» (pedido 8 del contrato). Entiende:

- montos escritos como «800 mil», «800.000», «$800.000», «2 millones», «1,5 millones», «un millón» o «800 lucas»;
- la intención de tope en «hasta», «máximo», «tope de», «presupuesto de», «no puedo gastar más de», «como máximo» o «sin costo adicional».

El monto sale de un fragmento del texto. Si es ambiguo («como 800», «hasta $800», dos topes distintos) o no se dice que sea un tope («la grúa cuesta 800 mil»), el chat pregunta y no cambia nada. El resto (sin cuadrilla, sin horas extra, sin cambiar proveedor) lo sigue leyendo `parse_feedback`. Lo que no se entiende se responde como «No entendí: …» y no se aplica. Las condiciones se acumulan en la conversación, y un tope nuevo reemplaza al anterior. La respuesta dice lo que se aplicó: «Recalculé con costo adicional ≤ $800.000 y sin turno extendido.».

- **Grúa y clima.** `motor.replan(constraints=...)` con el corte de la propuesta. La propuesta nueva reemplaza a la anterior: el motor marca la anterior `SUPERSEDED` y el chat cierra sus botones.
- **Material.** `Integracion.proponer(constraints=...)` (PR #21, pedido 9 resuelto) recalcula con las evidencias de la sesión, sin registrar otra novedad. La propuesta nueva reemplaza a la anterior (`supersede_previous`), igual que con la grúa, y abastecimiento conserva las condiciones en la reevaluación automática.
- **Aprobación.** Lo que no cumple las condiciones no se ofrece, y `aprobar` lo rechaza. Tampoco se aprueba una alternativa exploratoria: responde «requiere confirmar: …». El veto logístico y la aprobación del jefe de obra no cambian.

**Diagnóstico.** Aparece cuando la mejor alternativa ofrecida deja atraso. En el chat ocupa una sola línea (`diagnostico.linea`), para que la respuesta no pase de 600 caracteres en el celular. La línea es la nota de cálculo (`nota_calculo`, PR #23) seguida de «Detalle en «Ver análisis del agente».», o, si no hay nota, «Quedan 8 días de atraso. Detalle en…». No repite el impacto ni lo que recupera cada opción, que ya están en el chat. Debajo quedan los botones de hipótesis. Si la recomendada no termina antes que mantener el orden vigente, el chat muestra una sola opción, «Mantener el programa actual», sin marca de recomendada. Las demás no se ofrecen y el panel dice «mismo atraso que mantener el programa actual». Dos opciones con el mismo plazo, costo y cambios pero otro programa (#23) se marcan solo con «(otra secuencia)». Las horas de perturbación van en `perturbacion_h` de la opción y en la lista de alternativas del panel. Con HO-P2 atrasado 20 días (2 pisos) y tres opciones, la respuesta mide 553 caracteres. El detalle (`diagnostico.texto`) es la primera sección del panel y muestra:

- «Impacto estimado: X días.», cuánto recupera la mejor alternativa y por qué no hay más, tal como lo dice la traza (`detencion`, `sin_mejoras`, `omitido`);
- la cadena crítica (`restricciones_activas`);
- la mejor alternativa del agente que no se ofreció y su motivo: en la grúa de 10 días, el turno extendido llegaba a 0 días, pero lo vetó la llegada de HL-P2.

**Botones de hipótesis.**

- **Cuáles.** Solo tienen botón los tipos que el investigador deriva de la cadena crítica de la propuesta. Se calculan con la regla del propio orquestador (`Orchestrator.propose_hypotheses`, sin límite) sobre la cadena que dejó en la traza (`restricciones_activas`). Los demás aparecen atenuados con «No aplica a este imprevisto» y, si se piden por la API, se responde eso sin recalcular. No basta con `hipotesis_seleccionadas`: el investigador elige solo las `max_hypotheses` primeras, y en la grúa de 5 días el turno extendido, que siempre es candidato, quedó cuarto en las corridas medidas.
- **Tiempo.** Al tocar un botón se recalcula con los demás tipos excluidos y con más plazo que una propuesta normal: `time_budget_s` + (variantes de estabilidad + 2 × `max_hypotheses`) × `hypothesis_cp_time_s` + 1,5 s. Con la demo son 10 + 9,5 s. Con el plazo normal, A1 se llevaba casi todo y el investigador se detenía sin evaluar nada («tiempo de cálculo agotado»). Mientras calcula, el chat muestra el contador con el nombre de la hipótesis.
- **Respuesta.** «Evalué…» solo si la traza registra la evaluación. Si mejora, dice cuánto del atraso del imprevisto recuperaría («recuperaría los 7 días de atraso»), el costo y lo que falta confirmar para aprobarla. No dice cuánto antes terminaría la obra: ese detalle va en el panel (campo `nota` de la alternativa). Una alternativa exploratoria no se ofrece como opción. Si no se evaluó, da el motivo real: «se acabó el tiempo de cálculo antes de evaluarla», «la reprogramación ya recupera el atraso», «el investigador no se activó» o «no aplica a este imprevisto».
- **Costo sin dato.** El caso base no trae costo horario de las cuadrillas (`cost_per_hour_clp`), así que el recargo del turno extendido da $0. El chat dice «costo sin dato» en vez de «$0».
- **Medición: «La grúa no funciona por 5 días»** (12 pisos, 10 / 8 / 1, sin LLM, 3 procesos nuevos, 19 dic 2026). La propuesta inicial tarda 10,5 s y el pasivo atrasa 7 días. La reprogramación deja 6 días en 2 corridas; en la otra deja 7 y el chat muestra solo «Mantener el programa actual». Botones habilitados: cuadrilla adicional y turno extendido (3 de 3), y material alternativo (2 de 3, por esperas de curado en la cadena).

  | Botón | Tiempo | Resultado |
  |---|---|---|
  | Cuadrilla adicional | 17,0 / 19,3 / 19,2 s | Evalúa 2 o 3 cuadrillas (moldaje, hormigonado, enfierradura) y ninguna acorta el término: recupera 0 días |
  | Turno extendido | 15,6 / 15,6 / 15,9 s | El chat dice «recuperaría los 7 días de atraso». El panel agrega que el motor aplica el turno a toda la obra restante y el término quedaría 82 a 83 días antes del programa vigente. No se ofrece: adelanta losas antes de que llegue HL-P2 (veto logístico) y falta el acuerdo de los trabajadores y la autorización municipal. Costo sin dato |
- **Cuando se fusione el #25** (Benjamín, `/analisis_ampliado`: búsqueda exhaustiva a pedido), los botones pueden llamar a ese endpoint en vez de recalcular con más plazo. Esto es lo mínimo para que funcionen ahora.

**Panel.**

- **Diagnóstico:** el detalle completo, solo si la mejor alternativa deja atraso.
- **Actividad:** herramientas y transiciones ordenadas por hora. Las decisiones van aparte porque no traen hora (pedido 3). La actividad se muestra al terminar: el orquestador no informa avance en vivo (pedido 1).
- **Restricciones y verificaciones.**
- **Alternativas:** todas, con por qué no se ofrece cada una.
- **Gráfico plazo vs costo:** el tamaño del punto es el número de cambios y el color el frente (paleta validada en modo oscuro). Pasar el cursor sobre un punto muestra el detalle.
- **Tabla de costos y riesgos:** incluye el pasivo. El riesgo logístico es la holgura mínima entre el inicio de cada partida y la disponibilidad de su lote, y el criterio del nivel está a la vista.
- **Fundamentos del modelo y estado del solver** por alternativa. Lo que falta dice «Sin dato».

Con 12 pisos, HO-P6 atrasado 6 días se recuperó entero en la corrida medida (atraso residual 0, investigador omitido), así que no muestra diagnóstico. Lo cubre HO-P2 atrasado 20 días con 2 pisos, que deja 8 días y la traza dice «ninguna hipótesis mejora el plazo». Lo prueban `test_ajuste.py` (31 frases) y `test_analisis.py`.

## Aprobación de eventos que no son de material

Las propuestas de material salen de `Integracion.proponer` y se aprueban con `Integracion.aprobar`, que comprueba que el corte de abastecimiento siga vigente. Los eventos de grúa o clima (`RESOURCE_UNAVAILABLE`, `WEATHER`) van directo al motor con `ReplanningService.submit_events` y no tienen ficha de abastecimiento. `SesionTerreno.aprobar` revisa primero el estado de la propuesta y el veto con la regla única (para responder con la razón verificable) y aprueba con `motor.approve`: el guardián que `Integracion` registra en el motor (`register_approval_guard`) revalida el veto con el estado vigente y con los candados tomados, y luego se llama a `Integracion.conciliar()` para que los lotes y los ciclos sigan el programa nuevo. Si el motor no tiene ese guardián, el chat no aprueba.

**Veto único (P0 de Alexis).** Antes, el chat evaluaba las propuestas directas con `material_fuera_de_plazo(..., asignacion=None)`: trataba todo el acero como pendiente de despacho y vetaba ciclos cubiertos por reservas de bodega, mientras el guardián del motor (PR #15) calculaba la asignación con el corte vigente y aprobaba la misma alternativa. Ahora hay una sola regla, `Integracion.veto_logistico(propuesta)`, que usan el chat, `Integracion.aprobar` y el guardián del motor. Declara el criterio aplicado: `ficha`, `corte_vigente`, o `prudente_*` cuando no hay corte verificable o las reservas no se pueden asignar (entonces se veta todo el acero que depende del despacho). Lo cubren `test_veto_unico.py` (incluido el caso de los 29.001 kg de AC-P2 reservados, por grúa y por clima, y una prueba de propiedades) y `test_veto_llm.py` (misma factibilidad sin LLM, con LLM activo y con respaldo determinista).

## Voz

**Grabar como en WhatsApp.** El jefe de obra toca el micrófono, habla y lo vuelve a tocar para terminar. También puede mantenerlo apretado y soltarlo al terminar: un toque de menos de 0,35 s deja la grabación andando y uno más largo termina al soltar. En el computador, la barra espaciadora o Enter con el botón enfocado hacen lo mismo. El texto parcial aparece en la caja mientras habla, y al terminar queda el texto final para revisarlo, corregirlo y enviarlo como un mensaje normal. **La voz solo transcribe:** el audio no se procesa como reporte, así un error del reconocimiento no se convierte en una novedad sin que nadie lo vea. Ejemplo medido: «piso dos» se transcribió «piso nos»; enviado tal cual, el agente pregunta de qué piso es en vez de inventarlo.

**Respuesta hablada.** Si el mensaje salió de la voz, el agente dice «Recibido. Estoy evaluando alternativas.» al instante (queda en caché desde que se aprieta el micrófono) y lee la propuesta cuando el motor termina, frase por frase: la primera suena ~0,4 s después de la respuesta. También lee la confirmación de la aprobación. Apretar el micrófono corta la voz del agente, y 🔊 en el encabezado la apaga. **Aprobar sigue siendo un toque:** la voz no aprueba nada.

| Endpoint | Qué hace |
|---|---|
| `WS /terreno/voz/vivo?remitente=…` | Recibe PCM de 16 bits a 16 kHz mientras se graba; responde `parcial` cada ~1,5 s y `final` al recibir `fin` (protocolo en `voz_api.py`) |
| `POST /terreno/voz/hablar` | `{texto, remitente}` → WAV. Expande códigos y abreviaturas para leerlos: «HO-P6: 6 ago» → «hormigón del piso 6: 6 de agosto» |
| `POST /terreno/audio` | Archivo completo (multipart `archivo` y `remitente`). Lo usa el chat cuando el navegador no da micrófono |

Instalación (opcional; sin esto los endpoints de voz responden 503 y el resto del canal funciona):

```powershell
.venv\Scripts\python.exe -m pip install -r backend\integraciones\requirements-voz.txt
```

Los modelos se descargan la primera vez: Whisper `large-v3-turbo` (~1,6 GB) y `small` (~0,5 GB) de Hugging Face, y Kokoro (~120 MB) de GitHub a `~/.cache/constructiq/kokoro`. Con `CONSTRUCTIQ_VOZ_PRECARGAR=1` la demo los carga al iniciar, en segundo plano. Las variables están en `voz.py`.

**Modelos y costo (CPU de 4 núcleos, int8):**

| Uso | Modelo | RAM | Tiempo |
|---|---|---|---|
| Texto final | Whisper large-v3-turbo | ~2,1 GB | 5,5 a 6,3 s después de soltar (nota de 8,6 s); con texto en vivo, 7,1 a 7,4 s |
| Texto en vivo | Whisper small | ~1 GB | 1,3 a 2 s por actualización |
| Voz del agente | Kokoro-82M (ONNX), voz `ef_dora`, español latinoamericano | ~0,6 GB | ~1,2 s por frase de 3,5 s |

En total, ~3,7 GB de RAM con los tres modelos cargados.

- **El texto en vivo cuesta ~1,5 s al soltar en CPU:** el último parcial sigue ocupando núcleos cuando arranca el final. Con `CONSTRUCTIQ_VOZ_MODELO_PARCIAL=` (vacía) se desactiva: no hay texto mientras se habla y el final llega antes. Con GPU el texto final baja a menos de medio segundo (ver [Voz con GPU](#voz-con-gpu)); el texto en vivo con GPU no se midió.
- **Calidad del texto en vivo:** `small` es solo una vista previa y se equivoca bastante con voz sintética («Hay que sustenderlo»); el texto que queda es el de turbo.
- **turbo frente a large-v3:** turbo tarda la mitad (5,5 a 6,8 s contra 9,5 a 12 s por nota de 4 a 7 s) y usa la mitad de RAM (2,1 contra 4,1 GB), con la misma calidad en las notas de prueba. Whisper procesa siempre una ventana de 30 s, así que una nota corta cuesta casi lo mismo que una de 20 s; beam 1 no lo acelera.
- **Falta probar con voces reales:** las notas de prueba son voz sintética (espeak-ng). Falta medir con grabaciones reales desde la obra.
- **El micrófono del navegador exige HTTPS o `localhost`.** Desde el celular por la IP de la red local (`http://192.168…`) no hay micrófono: el botón abre el selector de archivos, donde se puede usar la grabadora del teléfono o una nota de voz de WhatsApp. Para pulsar y hablar desde el celular hace falta servir la demo con HTTPS (por ejemplo, un túnel).
- **Licencias:** faster-whisper y los modelos Whisper son MIT; Kokoro es Apache 2.0 y kokoro-onnx MIT. Para el español, Kokoro usa phonemizer y espeak-ng, que son GPL-3.
- **Pruebas con modelos reales:** `pytest backend/integraciones/test_voz.py -m benchmark -s` (necesita espeak-ng y ffmpeg). La voz de Kokoro se verifica pasándola de vuelta por Whisper.

### Voz con GPU

Con una GPU NVIDIA, Whisper corre en CUDA con float16. En Windows, CTranslate2 necesita las DLL de cuBLAS y cuDNN, que vienen en ruedas de pip:

```powershell
.venv\Scripts\python.exe -m pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
powershell -ExecutionPolicy Bypass -File scripts\demo-gpu.ps1          # agrega -Red para abrirla desde el celular
```

`scripts/demo-gpu.ps1` agrega al `PATH` `.venv\Lib\site-packages\nvidia\cublas\bin` y `\cudnn\bin` (relativos a la raíz del repo), pone `CONSTRUCTIQ_VOZ_PRECARGAR=1` y `CONSTRUCTIQ_VOZ_DISPOSITIVO=cuda` y levanta uvicorn en el puerto 8732.

**Medición (Ignacio, RTX 4060 Laptop):** una nota de 3 s se transcribe en 0,42 a 0,46 s con large-v3-turbo (2,5 s la primera vez, al iniciar CUDA), frente a 5,5 a 6,3 s en CPU.

**Si CUDA falla.** Con `CONSTRUCTIQ_VOZ_DISPOSITIVO=auto` (el valor por defecto), si hay GPU pero CUDA falla al cargar el modelo o al transcribir (por ejemplo, «Library cublas64_12.dll is not found or cannot be loaded», que aparece recién al decodificar la primera nota), el modelo se recarga en la CPU, se transcribe de nuevo la misma nota y queda una advertencia en el log. Los demás modelos (texto en vivo) cargan directo en la CPU desde entonces. El WebSocket no se corta: en el peor caso responde `{"tipo": "error"}` con un mensaje. Con `cuda` explícito (el script) no se cambia de dispositivo: si faltan las DLL, el error queda en el log y la nota responde que la GPU no pudo transcribirla y que se escriba el mensaje (503).

## Extractor con LLM (habla natural)

El canal intenta primero resolver el aviso con reglas locales. Una pregunta pendiente se resuelve
localmente con una opción exacta o un dato compatible. Un código parcial, una negación o varias
opciones no autorizan una selección. La evidencia separa el texto original de los turnos anteriores
y de la interpretación mostrada en el chat.

Cuando las reglas desconocen el tipo, el extractor configurado puede recibir el mensaje actual y,
si corresponde, la pregunta pendiente con las opciones ofrecidas. El catálogo se valida localmente. El canal no adjunta el historial de una
pregunta pendiente a un mensaje sin relación. Usa la configuración de reglas si los datos no
están autorizados para salir del servidor. Si se consulta al extractor, se omite la segunda
consulta de intención para ese turno. El clasificador opcional sigue disponible en la ruta de reglas.

Los datos se validan contra el texto, sus unidades y el catálogo. Si existen descartes, se pide
aclaración antes de registrar. ACTIVITY_DELAY, DURATION_CHANGE y PROGRESS_UPDATE se reconocen
sin crear novedades. La interpretación de otros recursos distintos de la grúa tampoco los programa.

El canal espera hasta CONSTRUCTIQ_EXTRACTOR_TIMEOUT_S (2 segundos por defecto) por la traducción.
Si vence o falla el transporte, esa instancia usa reglas durante 60 segundos.
El siguiente mensaje que necesite traducción vuelve a probar NVIDIA. La petición de red puede continuar en segundo plano hasta que termine
el cliente HTTP. Su respuesta tardía se ignora y el extractor ocupa como máximo una consulta a la vez.
El plazo no incluye CP-SAT ni la generación de la explicación.

Configuración en `CONSTRUCTIQ_EXTRACTOR`. El valor por defecto es `auto`:

| Valor | Usa |
|-------|-----|
| `auto` | NVIDIA si `CONSTRUCTIQ_LLM=nvidia`, en otro caso reglas |
| `nvidia` | NVIDIA con `NVIDIA_API_KEY` y el modelo del rol configurado, por defecto `NVIDIA_CHAT_MODEL` |
| `reglas` | Solo reglas |

Para probar Lightning en el extractor sin cambiar el modelo del orquestador, usa
`CONSTRUCTIQ_EXTRACTOR=nvidia` y `NVIDIA_EXTRACTOR_MODEL=nvidia/nemotron-3.5-lightning-30b-a3b`.
Mantén `NVIDIA_THINKING=0` (afecta al proveedor NVIDIA completo). Configura la clave en el servidor.
Sin modelo o clave se usan las reglas. Los 2 segundos son un presupuesto de interfaz, no una medición.
Para comparar modelos, usa los mismos mensajes que requieran traducción, mide p50 y p95,
proporción de traducciones correctas y respaldos, y cuenta las consultas omitidas por pausa
(`omitidas_pausa`) por separado. Prueba también negaciones y consultas sin registrar eventos.

Las reglas también entienden habla natural: «piso número 6»; un número después de piso, sector o
número nunca es fecha; «atrasado en 5 días» no se lee además como «llega en 5 días»; y se acepta
«el de muros del 6», «el segundo», «HL-P6» o «sí, ese» como elección entre las opciones ofrecidas.
«Hormigón» sin elemento es el de muros (HO), y así queda escrito en la evidencia.

## Pendientes

**Para Alexis (abastecimiento)**

1. **Novedad de «no recibido».** Con el reloj en la fecha de entrega, la simulación marca el lote como recibido automáticamente (`auto_avance`). Un «no llegó el hormigón, llega en 2 días» dicho ese día choca con ese estado, y el normalizador pregunta «¿confirmas que no llegó?». Hace falta una novedad que revierta la llegada simulada (entrega vencida no es entrega recibida). Por eso la demo usa «viene atrasado 5 días».

**Para Benjamín (motor)**

1. **Turno extendido acotado a una ventana de días.** La hipótesis `H-shift` cambia el calendario de toda la obra restante (L-V +2 h, sáb 08-13). Con la grúa de 5 días termina 82 a 83 días antes del programa vigente, lo que no corresponde a un imprevisto de 5 días, y por eso adelanta losas antes de que llegue HL-P2 y el veto logístico la descarta. Pedido: que el turno extendido se aplique solo a una ventana (por ejemplo, desde el corte hasta recuperar el atraso, o los días que diga el jefe de obra). Mientras tanto, el chat dice solo lo que recupera del imprevisto y el panel lo explica (`analisis.nota_alternativa`).

**Resuelto**

- **Partidas del lote agregado** (antes pendiente 2). `Integracion.preparar` restringía solo las partidas que empezaban antes de la nueva disponibilidad, y con 2 pisos el motor adelantaba MUR4 de HO-P2 antes de que llegara el hormigón. Lo resolvió 7a2bc2e (prevención y veto). `test_demo_de_punta_a_punta` ahora exige que, tras aprobar, HO-P2 no quede en riesgo.

**De este módulo**

- Frases de cuadrillas (ausencia de una cuadrilla) hacia `RESOURCE_UNAVAILABLE`. La grúa y el clima ya están (ver [Equipos y clima](#equipos-y-clima)).
- Duraciones en horas («la grúa está parada 4 horas»): hoy la ventana se cuenta en días.
- Extractor con LLM que implemente el protocolo `Extractor`, con `ExtractorReglas` como respaldo sin red.
- Voz: medir con grabaciones reales desde la obra; agregar al vocabulario de `PROMPT_OBRA` los términos que fallen.
- MS Project de ida: importar el XML del cliente a `Project` y, al exportar, parchear solo el inicio y el fin de las tareas cambiadas en su propio archivo (hoy se genera un XML nuevo desde el caso base). Es la prueba que pide `docs/integraciones.md` para declarar real el conector. Falta también probar el archivo en MS Project.
- La sesión vive en la memoria de un proceso: los ids procesados y las aprobaciones se pierden al reiniciar.

## Pruebas y no determinismo

Las fechas de los lotes salen de la línea base del motor, que CP-SAT calcula con límite de tiempo. Con el CPU cargado la línea base cambia (con 2 pisos se midieron 1592, 1616 y 1640 h), y con ella pueden moverse las fechas de entrega. Por eso las pruebas de la API leen las fechas de la sesión (`GET /terreno/demo/lotes`) en vez de suponerlas. `test_sin_piso_usa_la_entrega_en_transito` suponía que HO-P1 se entregaba el 8 de marzo, y eso la volvía inestable.

En el CI la línea base dejó el hormigón del piso 2 el 12 o 13 de abril, en vez del 2, y fallaron dos pruebas más. `test_mensaje_completo_no_se_mezcla_con_la_pregunta_anterior` tenía el «4 de abril» escrito a mano, y ahora arma el aviso con la entrega de HO-P2 más 2 días (`aviso_de_planta`). `test_aprobacion_directa_respeta_el_veto_de_abastecimiento` exigía que HO-P2 fuera el único lote vetado. La propuesta de la grúa sale directo del motor, sin las restricciones de suministro, y según la línea base puede adelantar partidas de otros lotes, así que ahora basta con que HO-P2 esté entre los vetados. Las fechas de `test_normalizador.py` salen de `servicio_base()`, que no usa el motor, así que no cambian.

Otra fuente de inestabilidad: con un atraso de solo 2 días, la línea base puede tener holgura y entonces el motor no ve impacto y responde `sin_cambios`. Por eso las pruebas que exigen una propuesta usan un atraso de 20 días (`ATRASO_CON_IMPACTO`). `test_mensaje_completo_no_se_mezcla_con_la_pregunta_anterior` solo comprueba que el mensaje se analice solo y registre la novedad, y acepta `propuesta` o `sin_cambios`. La demo de 12 pisos con HO-P6 sigue en la prueba slow, que el CI sí corre en el paso «Demo integrada de 12 pisos» (`pytest -m slow backend/integraciones/test_api.py`). Usa 5 días y una línea base con tiempo determinista, así el impacto pasivo no depende del hardware. Exige que el atraso tenga impacto y que la recomendada lo recupere todo (ver [Tiempos de cálculo](#tiempos-de-cálculo)).

Para revisar una prueba nueva con otra línea base, se puede calcular la línea base con el piso 2 retrasado (una restricción de inicio solo para el cálculo) y usarla sobre el proyecto original. Así se reprodujeron las dos fallas del CI, y con el arreglo pasaron todas con la entrega de HO-P2 entre el 2 y el 19 de abril.


### Texto libre e intención del reporte

El chat distingue un aviso de obra de consultas, supuestos, negaciones, varios incidentes y datos incompletos. Si no puede identificar el hecho pide una aclaración antes de registrar o recalcular. Una respuesta breve solo completa el campo solicitado. Escribir «cancelar» descarta la pregunta pendiente del remitente y conserva el programa. Los mensajes admiten hasta 1.000 caracteres. La interpretación es conservadora y puede pedir reformular reportes válidos.

La revisión semántica se desactiva por defecto. Para habilitarla se necesita el proveedor de chat NVIDIA ya configurado y CONSTRUCTIQ_REVISAR_INTENCION=1. Esta opción envía al proveedor el texto del reporte candidato, incluida la aclaración si corresponde. No adjunta el historial, el identificador del remitente ni las propuestas. Usar únicamente datos autorizados para el proveedor. Cada consulta pide un timeout HTTP de 1,5 segundos. No es un límite de tiempo total de la propuesta.

Solo la etiqueta REPORTE permite seguir con la normalización, las reglas y los vetos habituales. El clasificador no ejecuta herramientas ni aprueba alternativas. Una respuesta distinta, una caída o la ausencia de proveedor detienen ese intento sin registrar el hecho. Para reintentar con una nueva consulta se debe enviar el reporte como mensaje nuevo. Con la opción desactivada funciona el filtro determinista.

Ejecutar desde la raíz con python -m pytest -q backend/integraciones/test_texto_libre.py. Incluye mensajes generados con semilla fija, controles válidos, una interrupción entre turnos, negaciones, rangos y un proveedor simulado. Estas pruebas no miden la precisión del modelo real.
