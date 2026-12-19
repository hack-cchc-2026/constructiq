# Motor a escala y bucle de herramientas del agente

## CP-SAT en instancias grandes

| Caso | Actividades | Heurística (h) | Motor (h) | Cota inferior (h) | Estado CP-SAT | Verificado |
|---|---|---|---|---|---|---|
| Sintético 1 piso | 32 | 920 | 896 | 896 | OPTIMAL | sí |
| Caso base 1 piso | 32 | 896 | 896 | 896 | OPTIMAL | sí |
| Sintético 6 pisos | 192 | 4.976 | 4.952 | 3.968 | FEASIBLE | sí |
| Sintético 22 pisos | 704 | 18.416 | 18.056 (con LNS) | 14.192 | FEASIBLE | sí |
| Caso base 22 pisos | 704 | 17.360 | 17.360 | 14.192 | sin solución propia en 10 s; queda la heurística | sí |
| Red sin pisos | 40 | 85 | 76 | 76 | OPTIMAL | sí |

Tiempos: 10 s de CP-SAT por caso (más 60 s de LNS en la fila de 22 pisos sintéticos).
Valores de una corrida; dependen de la máquina y de la semilla.

Cambios que lo permiten:

- **Pista completa**: la heurística solo fija ~54 % de las variables (las auxiliares de
  calendario, elementos e intervalos quedan libres) y CP-SAT no la usaba. Ahora se completa
  resolviendo una copia del modelo con las variables sugeridas fijas, y entre fases
  lexicográficas se sugiere la solución completa.
- **Probing reducido** desde 200 actividades: en 22 pisos el probing del presolve consumía
  8,4 s y la búsqueda no alcanzaba a partir. Con nivel 0 el resultado en 12 pisos es igual o mejor.
- **LNS por ventanas** (`EngineConfig.lns_time_s`, desactivado por defecto): libera una
  ventana de tiempo, fija lo anterior y conserva el orden de lo posterior en recursos
  unitarios. Cada mejora se acepta solo si el verificador independiente la aprueba y mejora
  (plazo, costo); nunca se acepta una peor. En el caso base de 12 pisos no mejoró 9.224 h.
- **Cota inferior por recurso con cabeza y cola**: carga mínima del recurso más el menor
  inicio posible y la menor cola laboral posterior (válida también con actividades en curso).

Las pruebas de 22 pisos llevan la marca `slow` y no corren por defecto:

```bash
pytest -m slow
```

## Bucle de herramientas con LLM (opcional)

`backend/agente/constructiq/agents/tool_loop.py` implementa *function calling* sobre el `ToolRegistry`.
Hoy lo usa el agente investigador para priorizar hipótesis:

- el LLM ve solo las herramientas que su permiso admite (lectura);
- elige y ordena hipótesis **solo del catálogo derivado de los datos**; los identificadores
  inventados se descartan y quedan en la traza (`ids_rechazados`);
- toda hipótesis elegida pasa igual por optimización y verificación independiente;
- si no hay proveedor, falla la red, se agotan los pasos o la respuesta no es JSON válido,
  se usa el orden determinista y se registra `llm_seleccion_descartada`.

Proveedor por variables de entorno (`CONSTRUCTIQ_LLM=nvidia|groq|ollama`; detalle en
`backend/agente/README.md`). Sin ellas el sistema funciona igual, sin LLM, y cada propuesta
lo declara en `llm_status`.
