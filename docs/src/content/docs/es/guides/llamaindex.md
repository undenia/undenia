---
title: LlamaIndex
description: Registrar cada llamada a un LLM y a una herramienta de los agentes, workflows y motores de consulta de LlamaIndex.
---

El conector `llama-index-instrumentation-undenia` registra lo que hacen los agentes y aplicaciones de [LlamaIndex](https://github.com/run-llama/llama_index). Se conecta al módulo de instrumentación de LlamaIndex: sin cambiar sus agentes, sus workflows ni sus motores de consulta. Cada llamada a un LLM (chat o completado, en streaming o no) se convierte en un evento `llm.request` y un evento `llm.response`. Cada llamada a una herramienta (herramientas de función, herramientas de motor de consulta, herramientas MCP, traspasos entre agentes) se convierte en un evento `mcp.call` y un evento `mcp.result`, con `server` igual a `llamaindex:local`. Los eventos se envían al sensor local o a `undenia-gateway`, que los encadenan y los firman. De su proceso solo salen hashes de los mensajes, los prompts, las respuestas, los argumentos y los resultados de las herramientas.

## Instalación

Junto a LlamaIndex, en el mismo entorno de Python:

```bash
pip install llama-index-instrumentation-undenia
```

Python 3.11 o posterior, `llama-index-core` 0.13 o posterior (anterior a 0.15). El paquete no instala LlamaIndex: nunca cambia su versión de LlamaIndex.

## Activación

Una línea, antes de que se ejecuten sus agentes:

```python
import undenia_llamaindex

undenia_llamaindex.enable()

agent = FunctionAgent(name="contract_review", tools=[...], llm=OpenAI(model="gpt-4.1"))
await agent.run(user_msg="¿Podemos rescindir el contrato antes de tiempo?")
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # o unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<token de la pasarela>
```

`enable()` conecta el conector al dispatcher raíz de LlamaIndex, de modo que ve cada agente (`FunctionAgent`, `ReActAgent`, `AgentWorkflow`), sus propios workflows, los motores de consulta y de chat, y las llamadas directas `llm.chat()` o `tool.call()`. `disable()` lo desconecta. Para configurarlo en el código, cree un `UndeniaRecorder(endpoint, token=...)` y llame a `recorder.attach()`.

## Qué agente se registra

La pasarela o el sensor atribuye cada evento a su proceso o a su token de la pasarela. El conector registra además el agente que está detrás en `declared_agent_id`, a partir de la primera fuente que tenga un valor:

1. el nombre que usted da a un bloque de llamadas con `undenia_agent("contract-review")`;
2. el agente de LlamaIndex que hace la llamada: `FunctionAgent(name=...)`, o el agente actual de un `AgentWorkflow`, que cambia en cada traspaso;
3. el nombre de clase de su workflow.

Si no, el agente es `llamaindex` (`UNDENIA_LLAMAINDEX_DEFAULT_AGENT` permite cambiarlo). Cada evento lleva también la clase del workflow, el nombre del agente y el identificador de la ejecución del workflow.

## Qué se registra

- Llamadas a un LLM: el proveedor (`openai`, `anthropic`...), el modelo, el número de tokens, el identificador de respuesta del proveedor, si la llamada fue en streaming, la duración, y los hashes de los mensajes y de la respuesta. Una llamada fallida se registra con la clase de la excepción, nunca con su mensaje.
- Llamadas a herramientas: el nombre de la herramienta, el servidor, el identificador de llamada que dio el modelo, la duración, y los hashes de los argumentos y del resultado. Una herramienta que falló se registra con `error` o `tool_status: "error"`.

Para las herramientas cargadas desde un servidor MCP, `with_mcp_server(tools, "contracts")` registra el nombre del servidor en lugar de `llamaindex:local`.

Un fallo de Undenia nunca bloquea ni ralentiza LlamaIndex. Los eventos que no se pudieron enviar se cuentan, y esa cifra se encadena en los eventos siguientes (`connector_dropped`).

## Límites

- No hay modo estricto: LlamaIndex ignora los errores de sus handlers, así que el conector no puede impedir una llamada que Undenia no registró.
- Las búsquedas de documentos, los embeddings y el reranking aún no se registran (ningún tipo de evento los cubre); las llamadas a LLM que generan, sí.
- El hash de un contenido corto o previsible puede averiguarse probando candidatos. Téngalo en cuenta antes de compartir una exportación.

## Configuración más sólida

El conector convierte su aplicación en un testigo: alguien que la controle podría omitir llamadas. Para registrar también lo que realmente salió hacia el proveedor del modelo, firmado por construcción, apunte el `api_base` de su LLM a `undenia-gateway`. El `response_id` declarado coincide con el `upstream_response_id` de la pasarela.
