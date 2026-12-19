# Integraciones de ConstructIQ

**ConstructIQ se conecta a lo que la constructora ya usa.** No le pedimos a nadie que cambie de software. Leemos el plan desde su herramienta de planificación, el stock y los despachos desde su ERP, y los imprevistos desde el teléfono del jefe de obra. Después devolvemos el plan actualizado a la misma herramienta y en el mismo formato.

## La idea: un modelo común y conectores intercambiables

Cada sistema externo habla distinto, pero adentro ConstructIQ trabaja siempre con un **modelo común de la obra**: el estado versionado que ya usan los agentes (hoy, la forma de `data/caso_base.json`). No es un modelo nuevo que haya que construir. Cada conector hace una sola cosa: traducir entre un sistema externo y ese estado.

Así, sumar un software nuevo es escribir un conector nuevo. El motor y los agentes no se tocan.

Todos los conectores cumplen el mismo contrato:

| Operación | Qué hace |
|---|---|
| `leer()` | Trae los datos del sistema externo y los traduce al modelo común |
| `escribir()` | Devuelve el resultado en el formato del sistema (solo si el conector lo permite) |
| `capacidades` | Declara qué puede hacer: solo lectura o lectura y escritura, y qué datos entrega |
| `permisos` | Obra y personas autorizadas, definidos por el harness |

## Tres niveles de integración: de cero TI a API

Cada constructora tiene un nivel distinto de tecnología, así que cada conector acepta tres formas de conectarse. Se parte por la más simple y se sube cuando el cliente quiera.

| Nivel | Cómo se conecta | Qué necesita el cliente |
|---|---|---|
| **1. Archivo** | Se sube el archivo exportado: XML de MS Project, XER de Primavera, Excel o CSV | Nada. Funciona desde el primer día |
| **2. Carpeta o correo** | ConstructIQ lee una carpeta compartida o un correo donde llegan los exportes | Configurar una exportación periódica |
| **3. API** | Conexión directa a la API del sistema | El área de TI del cliente |

Para la hackathon todo funciona en el nivel 1. Los niveles 2 y 3 son la hoja de ruta.

---

## 1. Planificación: MS Project, Primavera P6, Excel y Last Planner

**Lo que entra:** tareas (identificador, nombre, inicio, fin y duración), dependencias con su tipo y desfase, recursos y calendario.

**Lo que sale:** el mismo archivo, en el mismo formato, con el inicio y el fin de las tareas que cambiaron. Junto al archivo va la lista de cambios y por qué.

| Software | Formato | Estado en la demo |
|---|---|---|
| MS Project | XML (MSPDI) y .mpp | Real con XML |
| Primavera P6 | XER y PMXML | Hoja de ruta |
| Excel o CSV | Carta Gantt en planilla, con columnas mapeables | Hoja de ruta, o en la demo si sobra tiempo |
| Last Planner | Plan semanal en planilla: compromisos, PPC y causas de no cumplimiento | Hoja de ruta |

**Herramientas:** para MS Project en Python puro, la librería `mspdi`, que parchea un export real sin perder lo que no tocamos. Para la versión general, MPXJ (requiere Java) lee con un solo lector MS Project, Primavera P6 y otros formatos de planificación.

**Last Planner es una gran oportunidad en Chile, porque nació en la Universidad Católica.** Cada imprevisto que reporta el jefe de obra puede quedar registrado de forma automática como causa de no cumplimiento del plan semanal, sin que nadie llene una planilla.

**Reglas del harness**

- El archivo original del cliente nunca se sobrescribe. Cada salida es una versión nueva.
- Se registra qué tareas cambiaron, en qué versión y quién lo aprobó.

---

## 2. ERP y compras

**Lo que necesita el agente logístico:** stock por material, órdenes de compra abiertas y despachos programados (fecha, proveedor, material, cantidad y estado del certificado).

**Cómo se conecta:** no dependemos de un ERP en particular. El conector define qué datos necesita y acepta cualquier fuente que los entregue: un CSV o Excel exportado, una carpeta o correo con los exportes, o la API del ERP cuando exista. Qué ERP usan las constructoras de la CChC está pendiente de confirmar con los mentores.

**Para la demo (propuesta, a definir con Alexis):** un `data/erp_simulado.json` con la misma forma que tendría un conector real. En el pitch decimos con transparencia que este conector está simulado.

**Reglas del harness**

- Solo lectura: ConstructIQ no emite órdenes de compra.
- Si el agente propone comprar o cambiar de proveedor, queda como recomendación para que la apruebe una persona.

---

## 3. Canal de terreno: WhatsApp o chat

El jefe de obra no anda con computador. Habla, y el agente le responde en el mismo chat.

**Flujo**

1. El jefe de obra manda un audio: "no llegó el hormigón de las 10 para la losa del 7".
2. Se transcribe la voz a texto (Whisper).
3. El agente de monitoreo convierte el texto en un **evento estructurado**, con el mismo esquema que usan los eventos del ERP.
4. Si falta un dato (qué piso, cuántos días), le pregunta en el chat antes de seguir.
5. Si entendió con poca seguridad, confirma: "¿Entendí bien? Hormigón de la losa del piso 7, llega 3 días tarde".
6. La respuesta vuelve al chat: un resumen corto, 2 o 3 alternativas con días y costo, y botones para aprobar, ajustar o rechazar.

**Evento que genera (propuesta: hay que alinearlo con el esquema de eventos que usen Benjamín y Alexis)**

```json
{
  "id": "ev-0007",
  "tipo": "atraso_hormigon",
  "piso": 7,
  "partida": "hormigon_losa",
  "dias_atraso": 3,
  "certificado_faltante": "lote de hormigón",
  "origen": "voz",
  "texto_original": "no llegó el hormigón de las 10 para la losa del 7",
  "audio_ref": "audios/ev-0007.ogg",
  "confianza": 0.86,
  "reportado_por": "jefe_de_obra"
}
```

| Canal | Estado en la demo |
|---|---|
| Chat web con grabación de audio | Real: no depende de terceros ni de la red del evento |
| WhatsApp (sandbox de Twilio) | Factor wow, si sobra tiempo: el mismo flujo, el audio llega al webhook |
| Teams o correo para avisos a gerencia | Hoja de ruta |

**Reglas del harness**

- Solo las personas autorizadas en la obra pueden reportar imprevistos o aprobar propuestas.
- El audio y su transcripción quedan guardados junto al evento.
- Bajo cierto umbral de `confianza`, el agente siempre confirma antes de replanificar.

---

## Reglas del harness para todos los conectores

- **Permisos por obra:** cada conector solo ve los datos de la obra a la que está conectado.
- **Trazabilidad:** todo lo que entra (audio, archivo, consulta) queda guardado junto al evento o la decisión que generó.
- **Idempotencia:** una aprobación se aplica una sola vez y solo sobre la versión vigente del plan.
- **Límites:** reintentos acotados. Si un conector falla, el agente informa el bloqueo en vez de inventar datos.
- **Nada cambia afuera sin una persona:** ningún conector compra, sobrescribe ni envía nada sin aprobación.

## Pendiente con los mentores

- ¿Qué software de planificación y de compras usan de verdad las constructoras de la CChC?
- ¿Cuántas llevan Last Planner, y en qué herramienta?
- ¿Quién aprueba un cambio de proveedor: el jefe de obra o la gerencia?
