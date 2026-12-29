---
title: DSPy
description: Registrar cada llamada a un modelo de lenguaje y a una herramienta de los programas DSPy, con una línea al arrancar.
---

El conector DSPy (`dspy-undenia`) es un callback para [DSPy](https://dspy.ai), el framework que escribe los prompts a partir de módulos y firmas. Activado una vez al arrancar su aplicación, ve cada llamada a un modelo de lenguaje y cada llamada a una herramienta de cada programa. Cada llamada a un modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta en un `mcp.call` y un `mcp.result`. Los eventos van al sensor local o a `undenia-gateway`, que los encadenan y los firman. Solo salen de su aplicación hashes de los prompts, las respuestas, los argumentos y los resultados de las herramientas.

## Instalación

```bash
pip install dspy-undenia      # Python 3.11+, dspy 3.0+
```

## Configuración

```python
import dspy
import dspy_undenia

dspy_undenia.enable()
dspy.configure(lm=dspy.LM("openai/gpt-5-mini"))
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # o unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<token del gateway>
```

En un script corto, llame a `dspy_undenia.disable()` al final: envía los eventos que siguen en la cola.

`enable()` conserva sus otros callbacks. Con DSPy 3.4 y anteriores, llámelo después de cualquier `dspy.configure(callbacks=[...])`, que reemplaza la lista.

Si el conector LiteLLM está activo en el mismo proceso, use `enable(models=False)`: DSPy 3.4 y anteriores pasan por LiteLLM, y cada llamada a un modelo se registraría dos veces.

## Qué se registra

| En DSPy | En Undenia |
| --- | --- |
| Una llamada a un modelo de lenguaje | `llm.request` + `llm.response`: modelo, proveedor, número de tokens, motivo de fin, hashes de la petición y de la respuesta |
| Una respuesta tomada de la caché de DSPy | lo mismo, con `cached: true` y ningún token |
| Una llamada fallida a un modelo | `llm.response` con `status: error` y la clase de la excepción, nunca el mensaje |
| Una llamada a una herramienta, por `dspy.ReAct`, por su código o desde un intérprete de DSPy | `mcp.call` + `mcp.result` en el servidor `dspy:local`, con los hashes de los argumentos y del resultado |
| Una llamada fallida a una herramienta | `mcp.result` con `status: error` |

## Qué agente se registra

El gateway o el sensor atribuye cada evento a su aplicación o a su token de gateway. El conector añade un nombre en `declared_agent_id`: la clase del módulo más externo (`TravelDesk`, `ReAct`), si no `dspy`. `UNDENIA_DSPY_AGENT_ID` fija un solo nombre para todos los programas.

## Interrupciones de Undenia

Una interrupción de Undenia nunca bloquea un programa. Los eventos pasan por una cola limitada y se envían en segundo plano. Los eventos que no se pudieron enviar se cuentan, y ese número se encadena en los eventos siguientes (`connector_dropped`).

## Límites

- No hay modo estricto: DSPy ignora los errores de un callback, así que el conector no puede detener una llamada. Cuando una llamada a un modelo no debe ocurrir sin prueba, hágala pasar por `undenia-gateway` con `api_base`.
- Con `disable_history=True`, pueden faltar el número de tokens y el modelo exacto.
- DSPy no guarda la dirección de las herramientas de un servidor MCP: se registran en el servidor `mcp:unknown`.
- Los componentes de búsqueda y de embeddings no se registran.
