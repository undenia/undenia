---
title: LangChain y LangGraph
description: Registrar cada llamada a un modelo de chat y a una herramienta de las cadenas y agentes de LangChain y de los grafos de LangGraph, en Python y en TypeScript.
---

El conector de LangChain es un manejador de callbacks de LangChain. Cada llamada a un modelo de chat o a un LLM se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta en un evento `mcp.call` y un evento `mcp.result`, ya se ejecute en una cadena, en un agente predefinido o en un grafo de LangGraph. Los eventos van al sensor local o a `undenia-gateway`, que los encadenan y los firman. Solo salen de tu aplicación hashes de los mensajes, los prompts, las respuestas, los argumentos y los resultados de las herramientas.

## Instalación

```bash
pip install langchain-undenia            # Python: LangChain y LangGraph
npm install @undenia/langchain           # TypeScript: LangChain.js y LangGraph.js
```

Python 3.11 o posterior con `langchain-core` 1.0 o posterior; Node.js 20.19 o posterior con `@langchain/core` 1.x.

## Registrar un grafo

```python
from langchain_undenia import undenia_config

graph.invoke(inputs, config=undenia_config("billing-agent"))
```

```ts
import { undeniaConfig } from "@undenia/langchain";

await graph.invoke(inputs, undeniaConfig("billing-agent"));
```

El manejador lee `UNDENIA_ENDPOINT` (el sensor local por defecto, o una dirección `https://` para la pasarela) y `UNDENIA_TOKEN`. También puedes pasar un manejador a cualquier runnable, `config={"callbacks": [UndeniaCallbackHandler()]}`, o, en Python, registrar todas las ejecuciones de LangChain del proceso con `langchain_undenia.enable()`.

## Qué agente se registra

La pasarela o el sensor atribuye cada evento a tu proceso o a su token de pasarela. El conector registra además el agente que hizo la llamada en `declared_agent_id`: el `undenia_agent_id` definido con `undenia_config()` o en los metadatos de la ejecución; si no, el nombre del grafo de LangGraph (`compile(name=...)`); si no, el nombre de la ejecución. Cada evento lleva también el grafo, el nodo y el paso de LangGraph, y un hash del identificador del hilo (`thread_id`). `UNDENIA_LANGCHAIN_AGENT_FROM` cambia este orden, por ejemplo `node,graph`.

## Herramientas MCP

Las herramientas que vienen de servidores MCP a través de `langchain-mcp-adapters` se registran con el nombre de su servidor si las cargas con `get_mcp_tools(client)` en lugar de `client.get_tools()`, o si las marcas con `with_mcp_server(tools, "nombre")` (`withMcpServer` en TypeScript). Las demás herramientas se registran con `server` igual a `langchain:local`.

## Modo estricto

Con `strict=True` en Python, `strict: true` en TypeScript, o `UNDENIA_LANGCHAIN_STRICT=true`, el conector declara cada llamada a un modelo o a una herramienta antes de que empiece (`send_now()` / `sendNow()` del SDK, ver [SDK](/es/guides/sdks/)). Si Undenia no acepta la declaración a tiempo (2 segundos por defecto; `strictTimeoutMs` en TypeScript), el manejador lanza `UndeniaUnavailableError` y la llamada no se hace: para ello, el manejador activa la opción `raiseError` de LangChain. En el modo por defecto, una caída de Undenia nunca bloquea ni ralentiza una llamada. Los eventos que no se pudieron enviar se cuentan, y ese número se encadena en los eventos siguientes (`connector_dropped`).

## La configuración más sólida

El conector convierte tu aplicación en un testigo: alguien que controle la aplicación podría omitir llamadas. Para registrar también lo que realmente salió hacia el proveedor, firmado por construcción, apunta tus modelos de chat a `undenia-gateway` (por ejemplo `ChatOpenAI(base_url="https://gateway.example.com/openai/v1", api_key=<token de la pasarela>)`). El conector registra el identificador de respuesta del proveedor, de modo que cada respuesta declarada se puede cotejar con el registro de la pasarela.

## Límites

- Los hashes cubren lo que se dijo: cada mensaje se reduce a su tipo, su contenido, su nombre y sus llamadas a herramientas antes de calcular el hash, así que una misma conversación da el mismo hash en Python y en TypeScript. Un contenido corto o fácil de adivinar se puede recuperar a partir de su hash.
- El conector solo conoce lo que LangChain comunica a los callbacks. Un modelo o una herramienta llamados directamente, fuera de LangChain, no se registran.
- Las ejecuciones de retrievers (consultas y documentos RAG) no se registran.
- El paquete de TypeScript todavía no tiene `enable()` para todo el proceso.
