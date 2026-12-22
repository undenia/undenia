---
title: OpenHands
description: Registrar cada acción, observación y llamada a un modelo de los agentes de código de OpenHands.
---

El conector `openhands-undenia` registra lo que hacen los agentes de [OpenHands](https://github.com/OpenHands/OpenHands). Se conecta desde fuera al SDK de agentes de OpenHands: sin fork y sin cambiar sus agentes. Cada acción (comando de shell, edición de un archivo, paso de navegación, herramienta MCP) se convierte en un evento `mcp.call` y su observación en un evento `mcp.result`, con `server` igual a `openhands:runtime`. Cada llamada a un modelo se convierte en un evento `llm.request` y un evento `llm.response`, a través del [conector de LiteLLM](/es/guides/litellm/). Los eventos se envían al sensor local o a `undenia-gateway`, que los encadenan y los firman. Del proceso de OpenHands solo salen hashes de los comandos, los contenidos de los archivos, las salidas, los prompts y las respuestas.

## Instalación

Junto a OpenHands, en el mismo entorno de Python:

```bash
pip install openhands-undenia
```

Python 3.12 o posterior, `openhands-sdk` 1.60 o posterior. El paquete no instala OpenHands.

## SDK de agentes

```python
import openhands_undenia

openhands_undenia.instrument()  # antes de crear las conversaciones

conversation = Conversation(agent=agent, workspace="/ruta/al/repositorio")
conversation.send_message("Corrige la prueba que falla")
conversation.run()
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # o unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<token de la pasarela>
```

## Servidor de agentes

El servidor de agentes carga el conector con su propia opción `--import-modules`:

```bash
python -m openhands.agent_server --import-modules openhands_undenia.auto --port 8000
```

`UNDENIA_OPENHANDS_AGENT_ID` fija el identificador del agente y `UNDENIA_OPENHANDS_LLM=false` deja fuera las llamadas a modelos.

## Qué agente se registra

La pasarela o el sensor atribuye cada evento al proceso de OpenHands o a su token de pasarela. El conector también registra el agente que está detrás como `declared_agent_id`: el identificador de la conversación, con la clase del agente en el nombre del agente. Las llamadas a modelos y las acciones de una misma conversación llevan el mismo agente.

## Qué se registra

- Acciones: el nombre de la herramienta, el tipo de acción, el identificador de la llamada a la herramienta, el riesgo que el modelo asignó a la acción, el identificador de la respuesta del modelo que la pidió y el hash de los argumentos.
- Observaciones: el tipo de observación, si la herramienta falló, el código de salida de los comandos de shell, la duración y el hash de la salida. Una llamada a una herramienta que no pudo ejecutarse o que una persona rechazó se registra con `error` igual a `agent_error` o `rejected`.
- Llamadas a modelos: lo que registra el conector de LiteLLM (proveedor, modelo, número de tokens, errores).

Los pensamientos y el razonamiento del agente nunca se leen. Un fallo de Undenia nunca bloquea ni ralentiza al agente. Los eventos que no se pudieron enviar se cuentan, y ese recuento se encadena en los eventos siguientes (`connector_dropped`).

## Configuración más sólida

El conector convierte el proceso de OpenHands en un testigo: alguien que controle la máquina del agente podría omitir acciones. Para registrar también lo que realmente salió hacia el proveedor del modelo, firmado por construcción, haga que la URL base del modelo apunte a `undenia-gateway`.

## Límites

- Todavía no hay modo estricto: una acción se ejecuta aunque Undenia no pueda registrarla.
- En las herramientas MCP no se conoce el nombre del servidor: `tool` es el nombre de la herramienta y `tool_kind` vale `mcp`.
- La aplicación gráfica de OpenHands fija una versión de LiteLLM más antigua que la que admite el conector. Registre sus llamadas a modelos con `undenia-gateway` y sus acciones con un servidor de agentes instrumentado.
