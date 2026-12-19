# ConstructIQ · Pitch Demo Day (v2)

Versión revisada del guion. Todas las cifras que se dicen en el escenario están verificadas contra el repositorio (ver la sección 6). Lo que falta confirmar en el ensayo está marcado con **[ENSAYO]**.

---

## 1. Qué cambió respecto de la v1 y por qué

| # | Problema de la v1 | Cambio en la v2 |
|---|---|---|
| 1 | **Demasiado largo.** El texto hablado de la v1 tiene ~800 palabras. En 4 minutos, con ~25 s de demo en silencio, caben unas 480–520. | Guion de ~500 palabras. Se fusionaron los actos IV y V. |
| 2 | **El gancho y el remate no hablan de lo mismo.** La v1 abre con «¿cuándo les gustaría *saber*?» (anticipar), pero el valor del producto es *decidir mejor* («lo que cambia es lo que hacemos mientras esperamos»). | El gancho prepara el remate: la fecha depende de lo que el jefe de obra decida en la próxima hora. |
| 3 | **El insight más potente queda escondido.** Que 5 días del proveedor se conviertan en 7 días de obra es contraintuitivo y *es* el problema. En la v1 aparece de pasada en la tabla. | Se anuncia antes («un atraso no se queda quieto, se contagia») y se cobra en la demo: 5 → 7 → 0. |
| 4 | **La pregunta de gerencia era confusa.** «¿A quién le estamos pasando el problema?» no se entiende a la primera. | Se reemplaza por la pregunta que de verdad tiene un gerente: «¿Y si el agente se equivoca?», respondida con pruebas medidas. |
| 5 | **Cero decisiones técnicas en el escenario.** Valen 25 % y el jurado evalúa la *justificación*. Evitar la jerga está bien; omitir la decisión, no. | Una sola frase técnica, memorable: «la IA entiende el mensaje, pero no calcula el plan». |
| 6 | **Las preguntas obligatorias de las bases quedaban dispersas** (responsable, cuándo actúa, autonomía, corrección, requisitos). | Una lámina de 20 s, «Ficha del agente», que las responde en orden. Fácil de puntuar para el jurado. |
| 7 | **El acto V era hipotético** («¿qué pasaría si…?»). | Se dice con datos reales: con 20 días de atraso el motor no recupera todo, y lo informa. |
| 8 | **Credibilidad desaprovechada.** No se menciona que el caso base es un edificio real documentado por la Universidad de Chile. | Se menciona en el cierre comercial, con la salvedad de los supuestos ficticios. |
| 9 | **El silencio del cálculo (~5 s) no tenía texto.** | Frase de relleno escrita para durar lo que tarda el cálculo. |
| 10 | **El cierre pedía un piloto en abstracto.** | Pedido concreto: qué obra, cuánto tiempo, qué datos necesitamos. |

---

## 2. Guion (4:00)

**Roles:** Benjamín expone. Ignacio maneja la interfaz (chat a la izquierda, Gerencia a la derecha). Alexis atiende contingencias y preguntas de abastecimiento.

**Regla de oro:** el expositor nunca lee la pantalla; la señala. Ignacio escribe solo cuando el expositor termina la frase.

### 0:00–0:25 · La promesa
*Pantalla: el edificio y una sola línea grande: «Entrega: viernes».*

> Una familia recibe este viernes las llaves de su departamento. Ya avisaron al arrendador. Ya pagaron la mudanza.
>
> Lo que no saben es que, meses antes, un martes a las ocho de la mañana, al jefe de obra le llegó este mensaje.

*Ignacio escribe en el chat:* **No llegó el hormigón**

> Cuatro palabras. Y de lo que él decida en la próxima hora depende esa fecha.

### 0:25–0:55 · El problema
> Esa decisión hoy se toma con el teléfono en una mano y la planilla en la otra. ¿Muevo las cuadrillas? ¿Adelanto otro piso? ¿Pago más para no atrasarme?
>
> **[CITA REAL DEL MENTOR: una frase textual, con nombre y cargo si lo autoriza. Una cita específica vale más que «nos explicaron que…».]**
>
> Y hay algo que casi nadie ve: un atraso no se queda quieto. Se contagia.

### 0:55–1:10 · El agente no adivina
*La respuesta del chat ya está en pantalla: pide los datos que faltan.*

> Lo primero que hace ConstructIQ es no adivinar. No sabe qué despacho ni cuánto atraso. Así que pregunta.

*Ignacio escribe:* **El hormigón del piso 6 viene atrasado 5 días**

### 1:10–1:20 · Mientras calcula (~5 s)
> Ahora revisa el stock, qué partidas dependen de ese hormigón, las cuadrillas y la grúa… y busca otra forma de ordenar la obra.

*(Esa frase dura ~5 s a ritmo normal: es lo que tarda el cálculo.)*

### 1:20–2:05 · El momento central
*Pantalla dividida. Señalar las dos alternativas.*

> Miren esto. El proveedor se atrasó **cinco** días. Si no hacemos nada, la obra termina **siete** días tarde, porque las cuadrillas y la grúa que esperan ese hormigón empujan todo lo que viene detrás.
>
> ConstructIQ encontró otra secuencia: **cero días de atraso, sin costo adicional**. Y antes de mostrárnosla, la verificó contra todas las restricciones de la obra.

*Pausa de dos segundos.*

> **El hormigón llega igual de tarde. Lo que cambia es lo que hacemos mientras esperamos.**

*Ignacio abre el detalle de la alternativa: qué partidas cambian.*

> El jefe de obra ve exactamente qué cambia. Y decide él.

*Ignacio aprueba. En Gerencia desaparece el aviso de 7 días en riesgo.* **[ENSAYO: confirmar que el panel muestra el riesgo pendiente antes y lo limpia después de aprobar.]**

> Y gerencia lo ve en ese mismo momento.

### 2:05–2:45 · ¿Y si se equivoca?
> Si yo fuera gerente, tendría una sola pregunta: ¿y si el agente se equivoca?
>
> Por eso lo diseñamos con una regla: **la IA entiende el mensaje, pero no calcula el plan.** El plan lo calcula un optimizador matemático, y un verificador independiente revisa cada alternativa. Si la IA se cae, el cálculo sigue funcionando.
>
> Y lo pusimos a prueba en dieciséis situaciones difíciles: mensajes contradictorios, avisos sin respaldo, inventario que cambia justo antes de aprobar, una IA que intenta aprobar sola. Setecientos veinte chequeos. Cero violaciones.
>
> Y cuando un atraso no se puede recuperar, no lo esconde: dice cuánto queda y por qué.

### 2:45–3:05 · Ficha del agente
*Lámina con cinco filas. El expositor las recorre sin leerlas palabra por palabra.*

| | |
|---|---|
| **Responsable** | El jefe de obra |
| **Cuándo actúa** | Cuando llega un imprevisto desde terreno o abastecimiento |
| **Autonomía** | Propone y explica. Nunca aprueba ni ejecuta |
| **Cómo se corrige** | Rechazando con una instrucción: «no puedo contratar otra cuadrilla» |
| **Qué necesita** | El programa que ya usan (MS Project o Excel), sus recursos y sus despachos |

> El responsable es siempre el jefe de obra. El agente actúa cuando llega un imprevisto, propone y nunca ejecuta. Si no le gusta la propuesta, la rechaza con una instrucción en palabras normales y el agente recalcula. Y para funcionar necesita lo que la constructora ya tiene.

### 3:05–3:40 · El siguiente paso
> Lo construimos sobre un edificio real de doce pisos, documentado en una memoria de la Universidad de Chile, completando con supuestos los datos que no eran públicos.
>
> El siguiente paso es una obra de verdad. Cuatro semanas, en paralelo a las decisiones de su equipo. Comparamos nuestras propuestas con lo que ustedes deciden y medimos tres cosas: cuánto tiempo toma decidir, cuántas propuestas son ejecutables y cuántos días se recuperan.
>
> Lo que necesitamos de su obra: el programa, los recursos y los despachos.

### 3:40–4:00 · Cierre
*Volver a la lámina del edificio: «Entrega: viernes».*

> Para esa familia, toda la complejidad de una obra se resume en una fecha.
>
> Proteger esa fecha empieza mucho antes. Empieza el día en que no llega el hormigón.
>
> **Somos ConstructIQ.** El hormigón llega igual de tarde. Su obra, no.

**Opciones de frase final** (elegir una y no cambiarla después del ensayo):
1. «El hormigón llega igual de tarde. Su obra, no.» (recomendada: repite el momento central, el público ya la conoce)
2. «Cada día que recuperamos comienza con una mejor decisión.» (la de la v1: correcta, pero más larga y abstracta)

---

## 3. Versión de emergencia (60 s)

> Cuando a un jefe de obra le avisan que el hormigón viene cinco días atrasado, si no hace nada la obra termina siete días tarde: el atraso se contagia a las cuadrillas y a la grúa.
>
> *(Demo: frase de 5 días → resultado.)*
>
> ConstructIQ entiende el aviso, pregunta lo que falta y en unos cinco segundos propone otra secuencia: cero días de atraso, sin costo adicional, verificada contra las restricciones de la obra.
>
> La IA entiende el mensaje; un optimizador calcula el plan y un verificador lo revisa. El agente nunca aprueba: decide el jefe de obra.
>
> Buscamos una obra para un piloto de cuatro semanas. El hormigón llega igual de tarde. Su obra, no. Somos ConstructIQ.

---

## 4. Preparación de la demo

| Riesgo | Prevención | Si pasa en vivo |
|---|---|---|
| Sin internet o la API del LLM lenta | Correr la demo con `CONSTRUCTIQ_LLM=none`: todo es local y determinista | No aplica |
| El cálculo tarda más de lo normal | Ensayar en el mismo computador. p95 medido: 5,8 s | Seguir hablando: «está revisando las cuadrillas y la grúa…» |
| El resultado no es 7 → 0 | Ensayar la frase exacta, con la misma línea base, al menos 5 veces el día de la final | Decir lo que muestra la pantalla, nunca la cifra del guion |
| Se cae el servidor | Video grabado de la demo completa (sin cortes), abierto en otra pestaña | «Les muestro la misma corrida grabada esta mañana» |
| Error de tipeo de Ignacio | Las dos frases en el portapapeles o en un archivo al lado | Pegar en vez de escribir |
| Sesión con estado de un ensayo anterior | Reiniciar el servidor antes de subir al escenario | Reiniciar: el arranque es rápido **[ENSAYO: medir]** |

**Lo que no se dice en el escenario:** «óptimo» (el resultado es factible y verificado, no demostrado óptimo), porcentajes de ahorro empresarial, ni que la grúa o el hormigón tienen datos reales.

---

## 5. Preguntas difíciles del jurado

**¿Esto funciona con datos reales?**
El edificio es real: Brisas de Costa Laguna, 12 pisos, documentado en una memoria de título de la Universidad de Chile (Mancilla, 2021). Lo que no era público, como inventario, cotizaciones y fechas de despacho, son supuestos nuestros. Justamente por eso el siguiente paso es un piloto.

**¿Por qué no usan solo un modelo de lenguaje?**
Porque un modelo de lenguaje puede proponer un plan que viola una precedencia o usa una grúa dos veces al mismo tiempo, y no siempre se nota. El LLM interpreta el mensaje y explica. El plan lo calcula CP-SAT (programación por restricciones) y un verificador independiente lo revisa. En nuestras pruebas simulamos un LLM caído y uno que inventa hipótesis e intenta aprobar: en ambos casos el sistema sigue funcionando y la aprobación queda bloqueada.

**¿Cuánto tarda?**
En el escenario de la demo (12 pisos, hormigón del piso 6 atrasado 5 días): mediana de 4,97 s y p95 de 5,83 s en 20 corridas, todas con recuperación completa y verificada. Medido sin el LLM activo y con datos ficticios.

**¿Y si el atraso no se puede recuperar?**
Lo informa. Con 20 días de atraso en el mismo lote no se recupera todo: el motor recupera una parte (hasta 2 días según la configuración), lo dice y deja visible el atraso pendiente en el panel de gerencia.

**¿Qué pasa si los datos cambian entre la propuesta y la aprobación?**
La propuesta vence y hay que recalcular. Por ejemplo, si bodega registra un corte de inventario después de calcular, la aprobación se bloquea. Está probado como escenario E08.

**¿«Sin costo» es real?**
Es el costo incremental calculado en este escenario: la alternativa solo reordena actividades con los recursos que ya están. Cuando una alternativa necesita algo que no tenemos cotizado, como una cuadrilla extra, se muestra como exploratoria y con «costo no cotizado». Nunca presentamos un cero como costo real.

**¿Cómo se integra con lo que ya usamos?**
Por conectores. Planificación: leer y escribir el XML de MS Project. ERP: solo lectura, por API, Excel o CSV. Terreno: chat. El motor no cambia si cambia el software del cliente.

**¿Cómo ganan plata?**
Hipótesis: suscripción por obra activa. El piloto sirve para medir el valor (días recuperados, tiempo de decisión) antes de ponerle precio.

**¿Qué pasa si el jefe de obra rechaza todo?**
Se conserva el programa vigente. El rechazo puede llevar una instrucción («no puedo pagar más de 500.000 pesos») y el agente recalcula respetándola.

---

## 6. Trazabilidad de las cifras

| Cifra en el guion | Fuente en el repositorio |
|---|---|
| 5 días → +7 días sin actuar → 0 días, $0 | `docs/motor/rendimiento_demo.md` (tabla HO-P6 +5 días; 168 h = 7 días) y `backend/integraciones/test_api.py::test_demo_ho_p6_con_doce_pisos` |
| ~5 s; p50 4,97 s; p95 5,83 s; 20/20 | `docs/motor/rendimiento_demo.md`, configuración Ds3b |
| 16 situaciones, 720 chequeos, 0 violaciones | `docs/eval/eval_report.md` (16 escenarios × 3 semillas) |
| LLM caído / LLM que intenta aprobar | `docs/eval/eval_report.md`, escenarios E11 y E12 |
| Pide datos ante «No llegó el hormigón» | `backend/integraciones/canal.py` (estado `falta_dato`, el siguiente mensaje se combina con el pendiente) |
| 20 días: recuperación parcial | `docs/motor/rendimiento_demo.md` (0–48 h según configuración) |
| Edificio real de 12 pisos | `README.md`, sección «Fuente de los datos» |

Si cambia el motor o la configuración antes de la final, volver a correr la frase de 5 días y actualizar esta tabla.
