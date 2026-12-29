---
title: Haystack
description: Registrar cada llamada a un modelo y a una herramienta de los pipelines y agentes de Haystack, con una línea al arrancar.
---

El conector Haystack (`undenia-haystack`) se conecta al trazado de [Haystack](https://haystack.deepset.ai), el framework de deepset para pipelines de búsqueda documental y agentes. Activado una vez al arrancar su aplicación, ve cada ejecución de un generador y cada llamada a una herramienta de cada pipeline y de cada agente. Cada ejecución de un generador se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta en un `mcp.call` y un `mcp.result`. Los eventos van al sensor local o a `undenia-gateway`, que los encadenan y los firman. Solo salen de su aplicación hashes de los mensajes, las respuestas, los argumentos y los resultados de las herramientas.

## Instalación

```bash
pip install undenia-haystack      # Python 3.11+, haystack-ai 2.30+ (2.x y 3.x)
```

## Configuración

```python
import undenia_haystack
from haystack import Pipeline

tracer = undenia_haystack.enable()

pipeline = Pipeline(metadata={"name": "travel-desk"})
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # o unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<token del gateway>
```

En un script corto, llame a `tracer.close()` al final: envía los eventos que siguen en la cola.

Haystack tiene un solo trazador a la vez. Si ya usa uno (OpenTelemetry, Datadog, Langfuse), configúrelo primero y luego llame a `enable()`: el conector lo conserva y le transmite cada span.

## Qué se registra

| En Haystack | En Undenia |
| --- | --- |
| Una ejecución de un generador, en un pipeline o un agente | `llm.request` + `llm.response`: modelo, proveedor cuando se conoce, número de tokens, motivo de fin, hashes de la petición y de la respuesta |
| Una llamada fallida a un modelo | `llm.response` con `status: error` y la clase de la excepción, nunca el mensaje |
| Una llamada a una herramienta de un agente o de un `ToolInvoker` | `mcp.call` + `mcp.result` en el servidor `haystack:local`, con los hashes de los argumentos y del resultado |
| Una herramienta de un servidor MCP (`mcp-haystack`) | lo mismo, en el servidor `mcp:<host>` o `mcp:stdio:<comando>` |
| Una llamada fallida a una herramienta | `mcp.result` con `status: error` |
| La confirmación de una llamada por una persona (Haystack 3.1+) | `approval.decided`: aprobada o rechazada, y si la persona cambió los argumentos |

`HAYSTACK_CONTENT_TRACING_ENABLED` no es necesaria. Déjela desactivada: envía el contenido en claro a los demás trazadores.

## Qué agente se registra

El gateway o el sensor atribuye cada evento a su aplicación o a su token de gateway. El conector añade un nombre en `declared_agent_id`: el de los metadatos del pipeline (`Pipeline(metadata={"name": "travel-desk"})`), si no el nombre del componente que hizo la llamada, si no `haystack`. `UNDENIA_HAYSTACK_DEFAULT_AGENT` cambia este último valor.

## Interrupciones de Undenia

Una interrupción de Undenia nunca bloquea un pipeline. Los eventos pasan por una cola limitada y se envían en segundo plano. Los eventos que no se pudieron enviar se cuentan, y ese número se encadena en los eventos siguientes (`connector_dropped`).

## Modo estricto

Cuando una llamada no debe ocurrir sin prueba, active el modo estricto:

```python
undenia_haystack.enable(strict=True)      # o UNDENIA_HAYSTACK_STRICT=true
```

Cada llamada a un modelo o a una herramienta se declara entonces antes de ejecutarse. Si Undenia no acepta la declaración, se lanza `UndeniaStrictModeError` y la llamada no se ejecuta. La declaración espera como máximo dos segundos (`timeout`); una aplicación asíncrona espera con ella.

## Límites

- Solo se ve lo que Haystack traza. Un generador o una herramienta que su propio código llama directamente no se registra, ni tampoco los componentes de búsqueda y de embeddings.
- El nombre del modelo llega con la respuesta: una llamada fallida se registra con `model: unknown`. En un agente de Haystack 3.x, el proveedor también es desconocido.
- Una estrategia de confirmación que nunca pregunta (`NeverAskPolicy`) también aprueba: el evento nombra la estrategia, y Haystack no dice si se preguntó a una persona.
