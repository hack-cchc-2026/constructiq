# Integraciones de ConstructIQ

**ConstructIQ se conecta a lo que la constructora ya usa.** No le pedimos a nadie que cambie de software. Leemos el plan desde su herramienta de planificación, el stock y los despachos desde su ERP, y los imprevistos desde el teléfono del jefe de obra. Después devolvemos el plan actualizado a la misma herramienta y en el mismo formato.

**Estado:** este documento es una propuesta. Ningún conector está implementado todavía. La sección [Qué está implementado](#qué-está-implementado) dice qué existe hoy y qué prueba hace falta para declarar real cada conector.

## Contratos internos: el modelo del motor manda

Adentro, ConstructIQ trabaja con los modelos del motor, en `backend/motor/constructiq/domain/models.py`:

- **`Project`:** el estado operacional de la obra, con actividades individualizadas, precedencias, recursos, materiales, lotes, proveedores, presupuesto y versión.
- **`DisruptionEvent`:** el único formato de imprevisto que acepta el orquestador. Se valida con Pydantic y rechaza cualquier campo extra (`extra="forbid"`).

`data/caso_base.json` **no** es el modelo común: es una fuente de entrada más, que se convierte en `Project` con `caso_base_adapter.py`. Lo mismo vale para cada conector: traduce desde su sistema hacia `Project` o `DisruptionEvent`, y nunca al revés.

Así, cada módulo (captura, abastecimiento, motor) puede usar su propio formato, mientras el contrato matemático se mantiene estable.

## La idea: conectores intercambiables

Cada sistema externo entra por un conector que hace una sola cosa: traducir entre ese sistema y los contratos internos. Sumar un software nuevo es escribir un conector nuevo, sin tocar el motor ni los agentes.

| Operación | Qué hace |
|---|---|
| `leer()` | Trae los datos del sistema externo y los traduce a `Project` o a un reporte que luego se normaliza |
| `escribir()` | Devuelve el resultado en el formato del sistema (solo si el conector lo permite) |
| `capacidades` | Declara qué puede hacer: solo lectura o lectura y escritura, y qué datos entrega |
| `permisos` | Obra y personas autorizadas, definidos por el harness |

## Tres niveles de integración: de cero TI a API

| Nivel | Cómo se conecta | Qué necesita el cliente |
|---|---|---|
| **1. Archivo** | Se sube el archivo exportado: XML de MS Project, XER de Primavera, Excel o CSV | Nada |
| **2. Carpeta o correo** | ConstructIQ lee una carpeta compartida o un correo donde llegan los exportes | Configurar una exportación periódica |
| **3. API** | Conexión directa a la API del sistema | El área de TI del cliente |

Para la hackathon apuntamos solo al nivel 1. Los niveles 2 y 3 son la hoja de ruta.

---

## 1. Canal de terreno: del audio a un evento válido

El jefe de obra no anda con computador. Habla, y el agente le responde en el mismo chat.

### Regla principal: el agente no inventa datos

Cada valor del evento final tiene que venir del mensaje o de una fuente consultada (ERP, órdenes de compra, despachos, certificados). Lo que no se sabe queda vacío y se investiga o se pregunta. La fuente de cada dato queda en `evidence`.

### Flujo

```mermaid
flowchart TD
    A["Audio o mensaje del jefe de obra"] --> B["Transcripción"]
    B --> C["Extracción: reporte de terreno"]
    C --> V{"¿Remitente autorizado y mensaje nuevo?"}
    V -->|No| Z["Descartar y registrar"]
    V -->|Sí| INV["Agente investiga: ERP, órdenes de compra, despachos y certificados"]
    INV --> F["Normalizador de eventos"]
    F --> G{"Validación Pydantic y datos obligatorios"}
    G -->|Incompleto| H["Preguntar al jefe de obra lo que falta"]
    H --> C
    G -->|Válido| I["DisruptionEvent"]
    I --> J["Orquestador"]
```

### Paso 1: reporte de terreno (formato del canal)

La extracción solo guarda lo que el mensaje dice. Para "no llegó el hormigón de las 10 para la losa del 7":

```json
{
  "reporte_id": "RT-007",
  "categoria": "ENTREGA_NO_RECIBIDA",
  "material": "hormigon",
  "piso": 7,
  "sector": null,
  "hora_programada": "10:00",
  "nueva_hora_entrega": null,
  "estado_certificado": "DESCONOCIDO",
  "texto_original": "no llegó el hormigón de las 10 para la losa del 7",
  "audio_ref": "audios/RT-007.ogg",
  "reportado_por": "jefe_de_obra",
  "estado": "FALTA_EVIDENCIA"
}
```

El mensaje no dice cuántos días de atraso hay, ni qué sector de losa (el piso tipo tiene 3), ni si falta un certificado. Por eso esos campos quedan vacíos o como `DESCONOCIDO`.

### Paso 2: el agente investiga antes de preguntar

El agente consulta el puerto logístico (`supplier_status()`, `purchase_orders()`, `quality_certificates()`, `material_stock()`) para encontrar el lote programado, la nueva hora estimada y el estado del certificado. Si después de eso sigue la ambigüedad, pregunta en el chat:

> Identifiqué tres sectores de losa en el piso 7. ¿Qué sector estaba programado para hoy? ¿El proveedor confirmó una nueva hora de entrega?

### Paso 3: normalizador de eventos

Solo con los datos completos, el normalizador genera un `DisruptionEvent` del motor. Para un atraso de despacho (`SUPPLY_DELAY`), el motor exige `lot_id` y `new_arrival_h` o `delay_h` dentro de `magnitude`. Los identificadores y valores de este ejemplo son ilustrativos: los reales salen del adaptador del caso base y de las fuentes consultadas.

```json
{
  "id": "EV-007",
  "type": "SUPPLY_DELAY",
  "effective_h": 250,
  "source": "voz",
  "affected_ids": ["<actividad de hormigonado de la losa, piso 7, sector 2>"],
  "magnitude": { "lot_id": "<lote de hormigón programado>", "new_arrival_h": 274 },
  "evidence": ["audios/RT-007.ogg", "despacho del proveedor A", "respuesta del jefe de obra: sector 2"],
  "confidence": 0.9,
  "base_version": 4,
  "description": "No llegó el hormigón de la losa del piso 7, sector 2"
}
```

### Validación de mensajes de terreno (harness)

- **Remitente autorizado:** solo las personas registradas en la obra pueden reportar imprevistos o aprobar propuestas.
- **Sin duplicados:** el mismo audio o mensaje no genera dos eventos. Cada reporte tiene un identificador y se procesa una sola vez.
- **Versión vigente:** el evento se evalúa sobre la versión vigente del plan (`base_version`).
- **Datos obligatorios por tipo:** el normalizador revisa los campos que exige el motor para cada tipo de evento antes de enviarlo.
- **Confianza baja:** bajo cierto umbral, el agente confirma con el jefe de obra antes de replanificar.
- **Trazabilidad:** el audio, la transcripción, las consultas y las respuestas quedan guardados junto al evento.

### Canales

| Canal | Estado |
|---|---|
| Chat web con grabación de audio | Propuesta. Objetivo para la demo |
| WhatsApp (sandbox de Twilio) | Factor wow, si sobra tiempo |
| Teams o correo para avisos a gerencia | Hoja de ruta |

---

## 2. Planificación: MS Project, Primavera P6, Excel y Last Planner

**Lo que entra:** tareas (identificador, nombre, inicio, fin y duración), dependencias con su tipo y desfase, recursos y calendario. Se traducen a actividades y precedencias de `Project`.

**Lo que sale:** el mismo archivo, en el mismo formato, con el inicio y el fin de las tareas que cambiaron, más la lista de cambios y por qué.

| Software | Formato | Estado |
|---|---|---|
| MS Project | XML (MSPDI) y .mpp | Propuesta. Objetivo para la demo con XML |
| Primavera P6 | XER y PMXML | Hoja de ruta |
| Excel o CSV | Carta Gantt en planilla, con columnas mapeables | Hoja de ruta |
| Last Planner | Plan semanal en planilla: compromisos, PPC y causas de no cumplimiento | Hoja de ruta |

**Herramientas:** para MS Project en Python puro, la librería `mspdi`, que lee y escribe el XML y puede parchear un export real sin perder lo que no tocamos. Para la versión general, MPXJ (requiere Java) lee MS Project, Primavera P6 y otros formatos de planificación.

**Last Planner:** lo desarrolló Glenn Ballard en Estados Unidos durante los años noventa, y hoy se aplica en constructoras chilenas. Cada imprevisto que reporta el jefe de obra podría registrarse como causa de no cumplimiento del plan semanal, sin llenar planillas. Hay que confirmar con los mentores cuánto se usa en la práctica.

### Exportación con consistencia

La exportación puede fallar después de aprobar. Para no quedar con un estado interno distinto del archivo del cliente:

```mermaid
flowchart TD
    A["Aprobación humana"] --> B["Validar versión y permisos"]
    B --> C["Registrar decisión y exportación pendiente"]
    C --> D["Generar archivo actualizado"]
    D --> E{"¿Exportación verificada?"}
    E -->|Sí| F["Confirmar sincronización"]
    E -->|No| G["Registrar fallo y reintentar"]
    G --> H{"¿Quedan intentos?"}
    H -->|Sí| D
    H -->|No| I["Avisar sincronización pendiente"]
    F --> J["Actualizar indicadores de gerencia"]
```

**Reglas del harness**

- El archivo original del cliente nunca se sobrescribe. Cada salida es una versión nueva.
- Se registra qué tareas cambiaron, en qué versión y quién lo aprobó.

---

## 3. ERP y compras

**Contrato:** el agente logístico consulta el puerto `LogisticsPort` (`backend/agente/constructiq/agents/logistics_port.py`), con cuatro operaciones: `material_stock()`, `supplier_status()`, `purchase_orders()` y `quality_certificates()`. Cualquier ERP entra implementando ese puerto. El trabajo de abastecimiento de Alexis (PR #3) ya implementa `material_stock()` sobre ese puerto.

**Cómo se conecta:** el conector acepta cualquier fuente que entregue esos datos: un CSV o Excel exportado, una carpeta o correo con los exportes, o la API del ERP cuando exista. Qué ERP usan las constructoras de la CChC está pendiente de confirmar con los mentores.

**Fechas de entrega:** el conector tiene que distinguir cinco fechas o estados por lote: entrega programada, entrega estimada actualizada, recepción efectiva, inspección y liberación para uso. Una entrega programada que ya pasó no significa que el material llegó.

**Reglas del harness**

- Solo lectura: ConstructIQ no emite órdenes de compra.
- Si el agente propone comprar o cambiar de proveedor, queda como recomendación para que la apruebe una persona.

---

## Qué está implementado

| Pieza | Estado hoy |
|---|---|
| Solver CP-SAT, Pareto y validador | Implementado en la rama del motor |
| Contratos `Project`, `DisruptionEvent` y `LogisticsPort` | Implementados en la rama del motor |
| Abastecimiento y reservas | En el PR #3 de Alexis |
| Normalizador de eventos | Por hacer |
| Captura de audio y transcripción | Propuesta |
| Conector de MS Project | Propuesta |
| ERP real | Hoja de ruta |

**Para declarar real el conector de MS Project** hace falta una prueba que importe un XML, lo modifique, lo exporte y lo vuelva a importar, y que conserve los identificadores, las dependencias y los calendarios.

## Dependencias con el motor

Estas dos piezas no son de las integraciones, pero las integraciones las necesitan para funcionar:

- **Inventario en el caso base:** hoy el adaptador del caso base deja acero y hormigón sin control de inventario. Sin eso, un plan factible puede ignorar la falta de material.
- **Entrega vencida no es entrega recibida:** hoy el validador de eventos puede rechazar un atraso de despacho si ya pasó la hora programada, aunque el camión siga en camino. Ese es justo el imprevisto de la demo, así que necesita una corrección y una prueba que lo reproduzca.

## Pendiente con los mentores

- ¿Qué software de planificación y de compras usan de verdad las constructoras de la CChC?
- ¿Cuántas llevan Last Planner, y en qué herramienta?
- ¿Quién aprueba un cambio de proveedor: el jefe de obra o la gerencia?
