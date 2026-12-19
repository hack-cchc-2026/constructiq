# Logística de obra gruesa

Desde la raíz del repositorio, con Python 3.12 y PowerShell

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend/abastecimiento/requirements.txt
.venv\Scripts\python.exe -m pytest -q backend/abastecimiento
.venv\Scripts\python.exe -m uvicorn backend.abastecimiento.api:app
```

Abrir [la API interactiva](http://127.0.0.1:8000/docs). Para integrar la sesión, compartir una instancia de servicio_base() con crear_app(svc). GET /logistica sin parámetros consulta la sesión. Los modos siguientes crean simulaciones independientes, sin alterar la sesión.

| GET /logistica?modo= | Fecha simulada | Resultado verificado |
|---|---|---|
| alertas | 13 feb 2027 | 24 lotes, 10 liberados. AC-P6 rechazado sin fecha, HO-P6 y AC-P7 con dos días de impacto cada uno |
| reposicion | 14 feb | AC-P6 llega el 16, utilizable el 18. Consultar a Bodega por stock liberado. Cinco días de impacto |
| certificado | 16 feb | AC-P6 en obra, retenido. Calidad debe confirmar el ensayo y la emisión |
| cierre | 24 feb | Cero riesgos. HO-P7 preventivo. El historial conserva los cinco días de AC-P6 |

Para HO-P6 confirmar hora y capacidad con la planta. La segunda planta es una alternativa sin disponibilidad confirmada. Para AC-P7 pedir al proveedor entrega a tiempo para certificar.

## Datos y supuestos

Se lee data/caso_base.json. GET /abastecimiento/caso expone las cantidades y sus fuentes. La torre de demostración tiene 12 pisos tipo. El inicio del 4 de enero de 2027 es ficticio. Se usan días corridos y el desfase de ocho días entre inicios. El primer hormigonado se deriva de las predecesoras del primer ciclo de muros. El motor del equipo conserva la planificación global.

AC agrupa los 29 000 kg estimados por piso y toma como hito la primera enfierradura. HO agrupa los 141,6 m³ de muros por piso y toma como hito el primer vertido. Son cantidades agregadas, no cargas de un camión. En la aplicación integrada, HL agrupa el hormigón de losa y vigas del piso (118,41 m³, como lo programa el motor) y toma como hito el primer vaciado de losa. Faltan el programa de despachos por ciclo y las escaleras. El modo independiente conserva los 24 lotes de acero y muros. Proveedores, eventos, entrega de acero tres días antes y certificación de dos días son supuestos del prototipo de Alexis (ConstructIQ-Prueba, e9928d2). El hormigón se libera al llegar en la simulación.

### Certificado de acero antes de la recepción

El certificado se conserva con su fecha original. Mientras la entrega comprometida sea futura, se usa esa fecha para planificar sin sumar de nuevo el plazo de certificación. Si llega el día de entrega y aún falta la recepción, la disponibilidad queda sin confirmar y se pide a bodega registrar la llegada. Los ciclos cubiertos por stock certificado conservan su reserva.

La liberación efectiva requiere ambos registros y toma la fecha más tardía entre recepción y certificación. Un rechazo invalida el certificado para la reposición. En simulación con avance automático, el sistema registra las llegadas según el calendario simulado.

## Sesión manual

En una instancia nueva, enviar POST /abastecimiento/reloj con `{"fecha":"2027-01-12"}`. Luego enviar una vez a POST /abastecimiento/novedades

```json
{"tipo":"atraso_despacho","fecha":"2027-01-12","lote_id":"AC-P3","dias":3}
```

GET /abastecimiento/lotes muestra la entrega el 20 y disponibilidad el 22. Avanzar el reloj al 22 de enero. GET /abastecimiento/eventos?despues_de=EV-001 devuelve el cierre con dos días efectivos. GET /abastecimiento/estado muestra la fecha y el número de eventos.

Sesión en memoria de un proceso. Avanzar el reloj antes de ingresar avisos del día. Repetir un aviso de demora suma días. Queda pendiente acordar un identificador único para reintentos. La simulación no valida documentos, envía mensajes ni autoriza materiales.

## Inventario y reservas de acero

GET /abastecimiento/inventario devuelve la versión, el último corte y la cobertura conjunta de lotes de acero en riesgo. GET /logistica incluye esa evaluación en cada tarea aplicable. EventoAbastecimiento conserva su contrato. La evaluación es una propuesta, no consume stock ni cierra alertas.

Para reproducir el ejemplo en una sesión nueva, avanzar el reloj al 2027-02-13, registrar un ensayo_rechazado de AC-P6 ese día y enviar PUT /abastecimiento/inventario con el corte completo.

```json
{
  "version_base": 0, "fecha": "2027-02-13",
  "fisico_kg": 38000, "certificado_kg": 35000,
  "reservas_kg": {"AC-P7": 12000},
  "evidencia_bodega": "SIM-BOD-01", "evidencia_calidad": "SIM-CAL-01"
}
```

Los 35 000 kg certificados incluyen las reservas. El resto del físico se considera retenido. Bodega declara solo acero alternativo compatible, sin duplicar el despacho afectado. Las referencias documentales son declaradas y no se comprueba su contenido. Cada corte reemplaza todas las reservas. Para modificar o liberar una, reenviar la lista completa con la versión vigente, omitiendo las liberadas. Reintentar con una versión anterior devuelve 409. GET /abastecimiento/inventario/historial conserva los cortes durante la sesión.

El cálculo protege todas las reservas declaradas. A cada lote en riesgo le asigna su reserva y luego el saldo libre en orden de fecha de necesidad e identificador. No anticipa despachos ni infiere reservas futuras del programa. Un corte antiguo o incompleto deja el déficit en null. La cobertura describe cantidades al día del corte y no corrige atrasos anteriores. La decisión final corresponde al jefe de obra.

GET /abastecimiento/inventario/demo?escenario=deficit admite también cubierto y sin_evidencia. Estas tres simulaciones independientes incluyen los riesgos de AC-P6 y AC-P7. El inventario es ficticio. Usar un solo proceso en entorno local, sin persistencia ni autenticación.

## Panel interactivo y orquestador

Desde la raíz con las dependencias instaladas, ejecutar
`python -m uvicorn backend.abastecimiento.panel:crear_demo --factory --port 8731`
y abrir http://127.0.0.1:8731/. La demo inicia un corte ficticio editable. Actualiza la vista cada 15 segundos y al guardar. Con 61 000 kg físicos y 58 000 certificados se cubren ambos lotes. Borrar la referencia de calidad deja la cobertura sin confirmar. Reiniciar borra la sesión.

Para probar con el orquestador se necesita el paquete constructiq de la rama claude/cool-bell-gcgers (3bf2579) y sus dependencias. Si está en otra copia, incluir su raíz en PYTHONPATH. Sin ese paquete se usa el modo local y pytest omite las pruebas de integración. La demo alinea el día cero del proyecto sintético con la fecha de la simulación, sin importar el programa real.

Para integrarlo en el mismo proceso con un proyecto aprobado y una sesión de abastecimiento existente:

```python
from backend.abastecimiento.api import crear_app
from backend.abastecimiento.panel import montar_panel
from backend.abastecimiento.puerto import conectar

app = montar_panel(crear_app(abastecimiento), abastecimiento, replanificador.ws)
# Tras cada aprobación, el motor limpia ws.logistics. Volver a conectar
# antes de procesar nuevos eventos si no se consultó el panel.
conectar(replanificador.ws, abastecimiento)
```

La herramienta get_material_stock mantiene StockInfo y añade estado_bodega y cobertura_bodega para acero en kg. GET /abastecimiento/consulta expone la misma lectura al panel. El saldo de bodega se informa por separado de las cantidades del proyecto para evitar sumarlas dos veces. Un corte en otra fecha no se usa. Las órdenes, proveedores y certificados provienen del adaptador de referencia del proyecto. El motor consulta la información, pero no descuenta reservas del modelo CP-SAT ni bloquea la aprobación por falta de evidencia de bodega. Para ello falta acordar la correspondencia de lotes agrupados y partidas con el equipo.

### Conexión con el programa del caso base (motor 03a181a)

En una copia que incluya las ramas del motor y abastecimiento, instalar las dependencias del equipo y las de `backend/abastecimiento/requirements.txt`. Para ejecutar con el motor y agente reorganizados:

```bash
python -m pip install -e ./backend/motor -e ./backend/agente
python -m uvicorn backend.abastecimiento.panel:crear_integrada --factory --port 8731
```

`GET /abastecimiento/programa` entrega el programa verificado del motor. Los lotes se inicializan con fechas de inicio de ese programa, IDs de las actividades de cada ciclo y cantidades de sus modos de ejecución. El acero suma la demanda de muros y losas; el hormigón cubre los muros. Por los redondeos del motor, la demanda agregada de acero puede diferir levemente del valor estimado del JSON. La fecha de entrega y los proveedores siguen siendo supuestos.

Registrar una novedad mediante `POST /abastecimiento/novedades` y consultar `GET /logistica`. Para calcular una propuesta, enviar `POST /abastecimiento/replanificacion` con las referencias de respaldo de los lotes en riesgo, por ejemplo `{"evidencias":{"AC-P2":["SIM-despacho"]}}`. Si existe una fecha confirmable y falta cobertura, se traducen los riesgos a eventos `ACTIVITY_DELAY` con los IDs canónicos y el límite de inicio correspondiente. Un riesgo sin fecha, sin respaldo o que afecte una actividad iniciada exige confirmación. El stock suficiente permite proponer mantener el programa. El motor evalúa y verifica las alternativas; el puente no las aprueba ni cambia el programa aprobado.

Este cálculo conserva los lotes agregados y aplica una restricción conservadora a las actividades pendientes que necesitan material antes de la disponibilidad. El inventario no se suma a los lotes del motor y todavía no se asigna por ciclo en CP-SAT. Una aprobación externa que cambie la versión del programa exige conciliar las fechas y reservas antes de generar otra propuesta. La sesión integrada es local y simulada.

### Reservas por ciclo y continuidad de la replanificación

En la aplicación integrada, GET /abastecimiento/ciclos identifica las actividades de acero del programa y sus demandas. PUT /abastecimiento/inventario acepta además `reservas_ciclo_kg`, un diccionario de ID de actividad a kg enteros. Las reservas por piso y por ciclo comparten el mismo saldo certificado. Las reservas específicas se protegen primero; luego se distribuyen las de piso y finalmente el saldo libre entre los ciclos en riesgo.

El escenario del motor recibe materiales exclusivos por ciclo, con dos aportes como máximo: stock certificado asignado y saldo pendiente del despacho. CP-SAT comprueba el balance por material y el verificador independiente rechaza consumos sin cobertura. Se conserva el consumo histórico y no se incorpora el inventario simulado a los lotes originales del motor. Los ciclos con cantidades variables entre modos requieren conciliar la demanda. Esta integración usa el caso base sin inventario canónico preexistente; combinarlo con otro inventario requiere verificar que no se duplique.

POST /abastecimiento/replanificacion captura el programa, las novedades y el inventario del día y ejecuta el motor fuera del bloqueo de abastecimiento. Si los datos cambian durante el cálculo, la propuesta queda superada. POST /abastecimiento/aprobar recibe `propuesta_id` y `alternativa_id` y comprueba que el corte de origen sigue vigente antes de aprobar. Al aprobar se concilian los hitos y ciclos con el nuevo programa, conservando el historial de eventos, stock y entregas. Una demora de inicio aprobada sigue las reglas del motor; aún falta el evento de recuperación que permita reducir una restricción si llega antes el material.

Validación con el caso base de 12 pisos (384 actividades y 96 consumos de acero): al retrasar 20 días el lote AC-P6, se reservaron 3.159 kg para un ciclo de muros. El programa base fue rechazado por balance de inventario y CP-SAT encontró un programa factible, verificado de forma independiente (9.488 horas de calendario frente a 9.368 del programa base en esa ejecución). Las fechas y cantidades de inventario de esa prueba son simuladas.

### Plan de acción de obra

Desde Inventario, abrir **Plan de acción** en `/acciones`. La vista lee las prioridades de la sesión al abrir, guardar o pulsar Actualizar. Muestra el atraso máximo conocido de los materiales respecto a su fecha de necesidad y cuenta los lotes en riesgo sin fecha. El atraso de un insumo por sí solo no determina la fecha final de obra.

`GET /abastecimiento/acciones` devuelve sugerencias, gestiones e indicadores. Para asignar, enviar por POST a esa ruta el lote, evento y acción sugeridos junto con responsable y límite. Cada lote admite una gestión abierta. En `POST /abastecimiento/acciones/{clave}/movimientos`, indicar versión, autor y operación. Se puede iniciar, presentar con referencia, devolver con observación o validar. El cumplimiento divide los cierres validados dentro del plazo por el total de cierres. Una gestión abierta vence al día siguiente del límite según el reloj de obra.

En la demo el historial vive en memoria y se pierde al reiniciar. Los nombres son declarados, sin control de roles. Se registran referencias, sin almacenar ni verificar archivos. El cierre documental no libera material ni modifica el programa.

### Presupuesto de materiales

`GET /abastecimiento/presupuesto` valora el acero en kg y el hormigón de muros en m³ con los precios de referencia del Anexo AB (UF de 2012). Los importes se entregan como cadenas decimales con cuatro posiciones. Se informan los lotes excluidos por falta de datos. El valor en riesgo corresponde a los lotes completos con alerta logística, sin descontar inventario. No representa gasto, pérdida ni presupuesto total de obra.

`POST /abastecimiento/presupuesto/simular` compara cotizaciones para lotes completos. El precio y los adicionales deben estar en UF comparables con la base. Las demás partidas conservan el precio de referencia. La simulación no cambia pedidos, programa ni precios.

```json
{"cotizaciones":{"AC-P6":{"precio_unitario_uf":"0.0400","adicional_uf":"10","referencia":"SIM-1"}}}
```

En el escenario de alertas de 12 pisos, el ejemplo suma 102,8 UF sobre 18.753,6 UF. Sin cotizaciones la variación queda sin determinar. El programa integrado usa las cantidades de los modos aprobados. En la prueba del caso base se obtuvieron 29.001 kg de acero y 141,6 m³ de hormigón de muros por piso, frente a los 29.000 kg estimados en el JSON.

### Historial y permisos de acciones

Configurar una ruta SQLite distinta por obra y simulación con `CONSTRUCTIQ_ACCIONES_DB` para la API independiente o `CONSTRUCTIQ_INTEGRADA_DB` para la aplicación integrada. También se admite `crear_app(svc, archivo=ruta, identidad=dependencia)` o el mismo par de argumentos en `crear_router`. Sin ruta, el registro queda en memoria. SQLite conserva únicamente las gestiones y su historial. Al reanudar, restablecer por separado el reloj, eventos, inventario y programa de la misma obra. Se rechazan movimientos anteriores al último registro.

La dependencia de FastAPI debe obtener la identidad autenticada del servidor y devolver `Actor(nombre=identificador_unico, rol=rol)`. En las rutas de acciones, el jefe de obra (`jefe_obra`) asigna, devuelve y valida. El responsable de terreno (`terreno`) inicia y presenta sus propias acciones. Ambos pueden consultar. El servidor sustituye el autor declarado por el autenticado. Sin dependencia se mantiene el modo demo sin autenticación. Conectar el proveedor de identidad del equipo antes de exponer la API.

**Aprobación de propuestas.** `crear_integrada(identidad=dependencia)` aplica la misma dependencia a `POST /abastecimiento/aprobar`. Solo el rol `jefe_obra` puede aprobar (401 sin identidad, 403 con otro rol). El responsable que queda en el historial y en las decisiones del motor es el nombre autenticado, aunque el cuerpo traiga otro `responsable`. Sin dependencia rige el modo demo: el cuerpo debe traer `responsable` (422 si falta o viene vacío). Las rutas de consulta y `replanificacion` siguen abiertas porque no deciden nada. Supuesto: el proveedor de identidad del equipo aún no existe; `uvicorn --factory` arranca en modo demo.

### Comparación de alternativas con los tres KPI

`POST /abastecimiento/replanificacion` devuelve ahora `comparacion`, una ficha que cruza cada alternativa del orquestador con el estado de abastecimiento del corte. La ficha no recalcula programas ni cambia la recomendación: conserva `recommended_id` y el criterio del orquestador (plazo, costo y perturbación, o beneficio si hay costo diario evitable). Si la respuesta es `requiere_confirmacion` o `sin_cambios`, incluye `contexto` con los lotes en riesgo, la fecha utilizable, la gestión y su responsable.

- **Programa:** término, atraso frente al programa aprobado, cambios, verificación y, por partida de abastecimiento, el inicio aprobado, el inicio propuesto, la disponibilidad certificada, los kg cubiertos por bodega y si el material llega a tiempo.
- **Presupuesto:** prima del motor en CLP, marcada como `calculada`, `supuesto` (despacho urgente sin cotización) o `indeterminada` si falta una cotización. Los materiales se informan por separado en UF de 2012, nunca sumados a los CLP. `POST /abastecimiento/propuestas/{id}/comparacion` con `{"cotizaciones": {...}}` recalcula solo esa parte, sin volver a correr el motor, mientras el corte siga vigente. `GET` en la misma ruta devuelve la ficha guardada.
- **Plan de acción:** gestión, contacto, evidencias informadas y estado de la gestión asignada para cada lote. También incluye la evidencia que pide cada alternativa condicionada, con su responsable sugerido.

`decision.definitiva` es falso cuando un dato desconocido podría cambiar la elección: un lote sin fecha, una entrega vencida sin llegada registrada (el motor la supone recibida) o una alternativa condicionada que terminaría antes pero no tiene cotización. La prima de 0 CLP de esas alternativas no significa gratis: la cotización no existe. `mensaje` resume la ficha en pocas líneas para el jefe de obra.

El puerto de logística expone `supply_context()` con la misma foto del día. Es un método opcional, igual que `state_version`. Para que el orquestador lo use falta acordar con el responsable del motor una herramienta de lectura (por ejemplo, `get_supply_context`): hoy los eventos de abastecimiento son `ACTIVITY_DELAY` sin `lot_id`, y por eso el agente logístico no consulta el puerto en este flujo.

Con el caso base de 12 pisos y AC-P6 atrasado 20 días, el lote queda utilizable el 18 de agosto de 2027 (19 días de atraso). La opción del orquestador termina 168 h después del programa aprobado y desplaza 8 partidas de acero. Con la cotización ficticia de 0,0400 UF/kg más 10 UF, la variación es de 102,8032 UF. Responsables, fechas y cotizaciones son simulados.

### Material antes de su llegada: prevención, veto y advertencia

Ningún programa aprobable puede usar un material antes de que esté disponible. Hay tres capas.

1. **Prevención.** Antes de llamar al motor, cada partida pendiente de un lote no liberado recibe como inicio mínimo (`release_h`) la fecha de disponibilidad de su lote, también en los lotes que no están en riesgo. Es el mismo campo que aplica `ACTIVITY_DELAY`. Los ciclos de acero con reserva quedan controlados por el balance de inventario. `restricciones_suministro` en la respuesta lista cada partida, su lote y su límite. Si una partida de un lote choca con la disponibilidad, también se emiten eventos para todas las partidas pendientes del lote.
2. **Veto.** `POST /abastecimiento/aprobar` revisa la alternativa contra todos los lotes no liberados y rechaza la aprobación con `Veto de abastecimiento` si una partida parte antes de su material o si el lote no tiene fecha. En la ficha esa alternativa queda `vetada`, con `material_fuera_de_plazo`.
3. **Advertencia.** `mensaje` incluye una línea `ADVERTENCIA` con la partida, su fecha y la fecha del material.

`decision.definitiva` exige además que la opción del orquestador sea ejecutable y que la propuesta siga vigente. `GET /abastecimiento/propuestas/{id}/comparacion` la deja en falso si la propuesta ya fue aprobada, venció o cambiaron los datos de abastecimiento.

Supuesto (P1-1 de la auditoría): las novedades solo traen fecha, y un certificado o una recepción pueden registrarse a las 16:00. Por eso el material con certificado (acero) se usa desde las 00:00 del **día siguiente** a su liberación, real o estimada (`reglas.DIAS_HASTA_USO_CERTIFICADO`). El hormigón se vacía el mismo día que llega. Una entrega estimada que ya venció sin llegada sigue el supuesto de «a lo más hoy»: el orquestador la marca como entrega vencida y la recomendación queda provisional hasta registrar la llegada. En cambio, si el acero ya se recibió y venció la fecha estimada de certificación sin registro del documento, la fecha de uso queda desconocida y solo pueden continuar los ciclos cubiertos íntegramente por bodega (regla del PR #20, que reemplaza el «a lo más mañana» propuesto en la revisión del #15). `/abastecimiento/lotes` separa `fecha_disponible_estimada` de `fecha_disponible_confirmada`, que solo existe con recepción y certificado registrados (`reglas.fecha_disponible_confirmada`). Las gestiones del día excluyen solo los lotes que ya se pueden usar; un lote liberado que se usa mañana aparece como «Programar uso». La fecha utilizable (`fecha_disponible`) es la misma para el atraso, la severidad, el riesgo, las restricciones al motor, el veto y la holgura; la alerta se resuelve el día en que el material ya se usa, e informa la liberación y desde cuándo se usa. Un lote liberado hoy que se usa mañana sigue en riesgo y recibe restricción y veto (`reglas.utilizable`), pero su respaldo es el propio certificado registrado: no se pide «respaldo del imprevisto». Supuesto: una partida que ya partió sigue con ese lote liberado; el día de espera solo restringe las partidas que aún no parten. En el caso base el acero se libera un día antes de su necesidad, así que el programa aprobado no cambia; un atraso de acero cuenta un día más que antes. Para resolver por horas, las novedades de llegada y certificado deberían informar la hora.

`ReplanningService.approve` llamado directamente también aplica este veto: `Integracion` lo registra con `register_approval_guard`. Una propuesta enviada directo al motor (grúa, clima) no tiene ficha, así que el veto calcula la asignación de bodega con el corte vigente y no veta los ciclos de acero que salen del stock. Sin inventario completo veta todo lo que dependa del despacho. La regla es una sola, `Integracion.veto_logistico`: el chat del canal de terreno, `Integracion.aprobar` y el guardián del motor la usan, y cada fila trae su `motivo` verificable.

Con el caso de 12 pisos y AC-P6 atrasado 20 días se agregan 148 restricciones de suministro. La opción del orquestador no cambia (término +168 h) y ninguna alternativa usa material antes de su llegada.

### Holgura de suministro: cuánto puede esperar cada material

Los días de atraso no dicen cuánto se mueve la obra. En el caso de 12 pisos, un día de atraso de AC-P3 (severidad baja) corre el término en 168 h, mientras que tres días de AC-P12 (severidad media) no lo mueven, porque ese piso tiene 10 días de holgura. En la aplicación integrada, cada lote en riesgo o en ventana preventiva informa:

- `holgura_dias` y `fecha_limite_sin_impacto`: hasta qué fecha puede quedar utilizable sin mover el término.
- `escalones`: desde qué fecha y cuántas horas se suman. AC-P6 y HO-P6 suben 168 h por semana; AC-P12 parte con 24 h.
- `impacto_actual_h`: el efecto de la fecha disponible hoy. Es null si el lote no tiene fecha, y en ese caso los escalones indican cuánto vale conseguirla.

Las gestiones de `/logistica`, la ficha y el contexto del puerto se ordenan primero por lotes sin fecha, luego por impacto en el término, luego por severidad y luego por fecha. La severidad no cambia. El borrador al proveedor pide una sola fecha: "¿Pueden entregar a más tardar el 3 ago, para certificar y usarlo el 5 ago? Desde el 6 ago se mueve el término de obra en 168 h". `GET /abastecimiento/sensibilidad` lista los lotes de las gestiones y acepta `?lote=` para cualquier otro.

Cálculo: se congela el avance al corte, se aplica la fecha al inicio de las partidas pendientes del lote y se mide el impacto pasivo del motor contra el pasivo sin cambios. Es una cota prudente: sin reorganizar el programa ni usar stock de bodega, porque el motor puede recuperar parte. La holgura se busca por bisección en un horizonte de 45 días; las pruebas comprueban que coincide con el recorrido día a día. Sin motor, en el modo independiente, el orden y los campos no cambian. La primera consulta tarda unos 2 s por lote en 12 pisos; luego se responde desde la caché hasta que cambie el programa, el reloj, una novedad o la bodega.

### Despacho mínimo urgente: cuánto acero anticipar

La holgura dice hasta cuándo puede esperar el lote completo. El despacho mínimo dice cuánto acero hay que anticipar para que el atraso no mueva el término. Se anticipan ciclos de enfierradura completos, en orden cronológico. Esos ciclos conservan su fecha y los demás quedan utilizables en la fecha disponible del lote. Se elige el menor número de ciclos con impacto pasivo 0, y esa alternativa pasa por el verificador independiente del motor (`verificado`).

En el caso de 12 pisos, AC-P6 (29.001 kg, 8 ciclos; primer uso el 30 jul 2027):

| Atraso | Impacto sin intervención | Anticipo mínimo | Impacto resultante |
|---|---|---|---|
| 3 días | 168 h | 3.159 kg (1 ciclo, 10,9 %) | 0 h |
| 7 días | 168 h | 6.318 kg (2 ciclos, 21,8 %) | 0 h |
| 14 días | 168 h | 6.318 kg (2 ciclos, 21,8 %) | 0 h |
| 21 días | 336 h | 9.477 kg (3 ciclos, 32,7 %) | 0 h |
| 30 días | 504 h | 20.197 kg (6 ciclos, 69,6 %) | 0 h |

Por cada ciclo anticipado se informa la fecha de uso y la fecha límite de entrega del parcial: uso − días de certificación − 1 día de uso. Un ciclo cuya fecha límite ya pasó se marca `solo_certificado`: solo sirve acero ya certificado. Con corte de bodega vigente, `deficit_kg` descuenta lo que la bodega cubre por ciclo (`asignar_ciclos`). Sin corte queda en null con el pendiente de registrarlo, porque no se supone stock cero.

`GET /abastecimiento/despacho-minimo?lote=AC-P6` permite consultar el cálculo. Sin el parámetro `lote` lista los lotes de acero de las gestiones. La ficha, el contexto logístico y el borrador usan la misma instrucción. Sin corte se pide respaldo a bodega. Con cobertura total se mantienen las reservas. Si falta acero, se cotiza únicamente el déficit para la fecha del primer ciclo sin cobertura completa. Si venció el plazo, se consulta por acero certificado. Un certificado anticipado elimina la espera de certificación, pero se exige la recepción física y se conserva el día previo al uso. Si falla la verificación o se desconoce el impacto, se solicita revisión a Planificación.

Contrato con el orquestador (acordado con Benjamín):

- Cada `ACTIVITY_DELAY` de abastecimiento lleva `magnitude["supply_lot_id"]` y el lote en su id (`AB-{solicitud}-{lote}-{partida}`). No usa `lot_id`, porque en el modo integrado `project.lots` está vacío y el motor lo rechazaría. Si dos lotes restringen la misma partida, el motor aplica la fecha mayor.
- `PuertoAbastecimiento.minimum_dispatch(lot_id)` es de solo consulta y separa lo calculado de lo que falta:
  - `estado` conserva la necesidad teórica antes de descontar bodega. Puede indicar `requiere_anticipo`, `no_requiere_anticipo`, `sin_fecha`, `no_aplica`, `sin_motor`, `sin_partidas_pendientes` o `sin_verificar`.
  - Para decidir la gestión se consulta `estado_gestion`. Refleja el estado anterior salvo cuando corresponde `requiere_inventario`, `cubierto_bodega`, `plazo_vencido` o `sin_verificar`. Tienen prioridad las gestiones de recepción, calidad, reposición y uso (`confirmar_recepcion`, `verificar_certificado`, `solicitar_reposicion`, `programar_uso`).
  - `kg_anticipados` y `porcentaje_anticipado`;
  - `inventario_conocido` y `deficit_tras_bodega_kg`, que queda en null sin corte;
  - `fechas_limite` por ciclo;
  - `verificado`;
  - `supuestos`;
  - `pendientes`, con `dato` (`inventario`, `evidencia`, `disponibilidad`, `stock_certificado` o `motor`) y su motivo.
  La evidencia es la de la propuesta vigilada. Benjamín integra `get_supply_context` y `get_minimum_dispatch` en el agente logístico.

Supuestos: no considera el costo ni la factibilidad comercial del parcial, que requieren cotización y confirmación del proveedor. El impacto es el pasivo del motor (cota prudente). Es solo una consulta: no cambia el programa, y la decisión es del jefe de obra.

### Reevaluación automática

Cada solicitud manual recibe un número de orden dentro de la sesión. Una reevaluación automática conserva el número de su solicitud original. Si entra otra solicitud mientras la anterior espera o calcula, el puente descarta el resultado antiguo antes de guardarlo y la reevaluación queda en `SUPERSEDED`. La última solicitud conserva sus propias evidencias y cotizaciones. Un cálculo ya iniciado puede terminar y consumir tiempo del motor.

Restricciones del jefe de obra («Ajustar» del chat): `Integracion.proponer(..., constraints=FeedbackConstraints(...))` y el campo `restricciones` de `POST /abastecimiento/replanificacion` las pasan al orquestador. Las alternativas que no cumplen quedan no aprobables, y la ficha muestra el motivo «Fuera de las restricciones del jefe de obra: …». La respuesta trae `restricciones_jefe` y `no_interpretado`. La propuesta vigilada las guarda, así que la reevaluación automática las mantiene. Límite: `max_incremental_cost_clp` es el costo incremental del motor en CLP, no la variación de materiales en UF de las cotizaciones.

Con `reevaluar=True`, el puente conserva en memoria la última solicitud que espera el inventario de acero, incluso antes de tener una propuesta. Cuando bodega registra un corte válido del día, reintenta el cálculo con las evidencias, cotizaciones y el límite de tiempo originales. Un corte incompleto mantiene la espera. Si falta el respaldo del imprevisto, hay que aportarlo para calcular. El reintento nunca aprueba el programa.

Cuando hay una propuesta vigente, el puente vigila los lotes que la condicionan: los lotes en riesgo, la reposición de un lote sin fecha y la llegada de una entrega vencida. Al registrar una novedad de esos lotes, vuelve a calcular con las mismas evidencias, en segundo plano en `crear_integrada`. La ficha nueva empieza con "Recalculado porque llegó: …" e informa si cambió la opción del orquestador. `GET /abastecimiento/reevaluacion` muestra el estado y qué se está vigilando. Si el dato nuevo deja un lote sin respaldo, la respuesta es `requiere_confirmacion` y la vigilancia sigue. Ejemplo: AC-P1 llega, queda retenido hasta su certificado y, al emitirse el certificado, la propuesta se recalcula sola. La aprobación sigue siendo del jefe de obra.

Corrección asociada: los despachos de acero por ciclo que se entregan al motor ahora toman el estado real del lote. Un lote liberado o retenido ya no aparece como "entrega vencida sin recepción".

### Inventario desconocido y hormigón de losas

**Inventario desconocido.** Si hay acero en riesgo y no existe un corte de bodega del día con su referencia, `POST /abastecimiento/replanificacion` responde `requiere_confirmacion` con el motivo "Inventario desconocido: …" en vez de calcular. Antes suponía en silencio que no había stock, o respondía 409 si el corte era de otro día. Si bodega no tiene acero compatible, basta registrar un corte en 0 kg con su referencia de bodega (`PUT /abastecimiento/inventario`), sin respaldo de calidad, y entonces se calcula. El hormigón no tiene inventario y no exige corte.

**Hormigón de losas.** En la aplicación integrada hay un lote `HL-Pn` por piso con las tres partidas de hormigón de losa del programa: 118,41 m³ (94,9 m³ de losa más 23,5 m³ de vigas, que se hormigonan juntas). Tiene las mismas alertas, gestión con la planta, restricciones de suministro, veto, ficha, holgura y reevaluación que los demás lotes. El Anexo AB (p. 132) da 3,46 UF/m³ para losas y 3,50 UF/m³ para vigas. Se usan los 23,5 m³ de vigas por piso del caso base. El rótulo de la partida 20.101.04C indica P5 a P22 y se superpone a otros tramos, por lo que esta cantidad requiere validación. El resto del volumen de HL se asigna a losas. Para comparar una oferta conjunta se usa la suma de ambos subtotales antes de redondear el precio medio.

## Presupuesto parcial de Gerencia

La aplicación de demo publica en `GET /terreno/gerencia/resumen` el objeto `presupuesto.referencia` cuando falta el presupuesto del proyecto y se conocen las seis partidas. Un límite explícito del proyecto tiene prioridad. Las cantidades salen de los lotes del programa para acero y hormigones, y del caso base por piso para los moldajes (áreas de referencia divididas por 23 niveles). El acero utiliza 0,0368 UF/kg, aproximación de 32.816,66 UF divididas entre 892.388 kg. El PDF imprime el unitario con dos decimales.

Para 12 pisos, los 36 lotes suman 23.681,7048 UF. Los moldajes de muros y losas agregan 7.987,68 UF. Total de 31.669,3848 UF a la UF contractual histórica de $22.313,43 por defecto. No incluye el resto del contrato, gastos generales, utilidad ni IVA. El ahorro por días recuperados se presenta por separado. En la sesión integrada, Gerencia y el chat comparten los parámetros económicos. CONSTRUCTIQ_VALOR_UF_CLP prevalece sobre CONSTRUCTIQ_GG_UF_BASE_CLP. CONSTRUCTIQ_COSTO_DIARIO_CLP prevalece sobre el costo diario del proyecto y la estimación desde gastos generales. Los importes se redondean al peso al final del cálculo. Los nombres de campos históricos se conservan por compatibilidad.

Solo cuentan los lotes AC, HO y HL de los pisos seleccionados. Si faltan lotes, precios o cantidades válidas se omite la referencia completa. Los 23,5 m³ de vigas son un supuesto uniforme del caso de demostración, pendiente de validación por tipología.

## Demo de gastos generales evitables

Ejecutar desde la raíz con las dependencias del proyecto. El chat existente queda en
http://127.0.0.1:18752/terreno/chat y permite reportar “El hormigón del piso 6 viene atrasado 5 días”.

```sh
export PYTHONPATH=backend/motor:backend/agente CONSTRUCTIQ_LLM=none
export CONSTRUCTIQ_GG_GASTOS_UF=42453.25 CONSTRUCTIQ_GG_PLAZO_DIAS=551
export CONSTRUCTIQ_GG_EVITABLE_PCT=50 CONSTRUCTIQ_GG_UF_BASE_CLP=22313.43
export CONSTRUCTIQ_TERRENO_CP_S=7 CONSTRUCTIQ_TERRENO_TIEMPO_S=10.5
python -m uvicorn backend.integraciones.api:crear_app_demo --factory --port 18752
```

La entrada anterior `backend.abastecimiento.demo_ahorro:crear_demo` delega en la misma aplicación.
Usar un único proceso para chat, `/terreno/gerencia` y MS Project. En la respuesta de
`POST /terreno/mensaje` y en la acción correspondiente de `GET /terreno/gerencia/resumen`,
`estimacion_gg` describe la alternativa recomendada visible, sus supuestos y su carácter provisional.
Se presenta aparte del resumen del incidente y de las primas. Si la ficha pierde vigencia,
la opción queda vetada o deja de coincidir con la recomendación, se devuelve null.
La comparación expone `vigente` y omite las estimaciones caducadas. Los reintentos vuelven
a validar la recomendación. Reiniciar descarta la sesión completa.

Los cuatro parámetros GG se leen al iniciar la demo y tienen los valores predeterminados del ejemplo.
Los dos primeros provienen de la [memoria de Mancilla, tabla 2.15 y anexo LLL](https://repositorio.uchile.cl/handle/2250/182523)
para el edificio original de 22 pisos. El porcentaje de 0 a 100 es hipotético, aplicado como
referencia a la simulación de 12 pisos. La UF base del contrato (figura 4.44, p. 97)
equivale a 22.313,43 pesos históricos. No se actualiza a la UF de hoy. Para otro servicio se puede asignar un
`EscenarioAhorro` a `svc.escenario_ahorro` antes de proponer. Sin escenario, la ficha habitual se conserva.

En cada alternativa ejecutable, `presupuesto.estimacion_gg` compara el atraso del programa pasivo
con el de la alternativa, medidos respecto del programa aprobado. Cada 24 horas evitadas equivalen
a un día. Multiplicar días evitados por gastos UF / plazo y por el porcentaje dividido por 100.
El cálculo convierte los importes en UF sin redondear y luego presenta dos decimales en UF
y pesos enteros en `diario_evitable_clp_historico` y `ahorro_bruto_clp_historico`.
Con los parámetros indicados, siete días evitados representan 269,67 UF o $6.017.190 históricos. Los valores negativos representan un sobrecosto. La prima incremental
en CLP se informa aparte. La estimación bruta no cambia el orden de las opciones ni aprueba
el programa. La ficha se consulta en `GET /abastecimiento/propuestas/{propuesta_id}/comparacion`.
