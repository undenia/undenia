---
title: OpenHands
description: Registrar cada acción, observación y llamada a un modelo de los agentes de código de OpenHands.
---

El conector `openhands-undenia` registra lo que hacen los agentes de [OpenHands](https://github.com/OpenHands/OpenHands). Se conecta desde fuera al SDK de agentes de OpenHands: sin fork y sin cambiar sus agentes. Cada acción (comando de shell, edición de un archivo, paso de navegación, herramienta MCP) se convierte en un evento `mcp.call` y su observación en un evento `mcp.result`. `server` es el servidor MCP en el caso de una herramienta MCP, y `openhands:runtime` para las demás herramientas. Cada llamada a un modelo se convierte en un evento `llm.request` y un evento `llm.response`, a través del [conector de LiteLLM](/es/guides/litellm/). Los eventos se envían al sensor local o a `undenia-gateway`, que los encadenan y los firman. Del proceso de OpenHands solo salen hashes de los comandos, los contenidos de los archivos, las salidas, los prompts y las respuestas.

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

`UNDENIA_OPENHANDS_AGENT_ID` fija el identificador del agente, `UNDENIA_OPENHANDS_LLM=false` deja fuera las llamadas a modelos y `UNDENIA_OPENHANDS_STRICT=true` activa el modo estricto.

## Modo estricto

Con `UNDENIA_OPENHANDS_STRICT=true` (o `instrument(strict=True)`), el conector declara cada acción antes de que se ejecute y espera a que el sensor o la pasarela la acepte, durante `UNDENIA_OPENHANDS_STRICT_TIMEOUT` segundos como máximo (2 por defecto). Si no lo consigue, la acción no se ejecuta. OpenHands la bloquea igual que una acción rechazada por un hook `PreToolUse`: el modelo recibe un mensaje de rechazo en lugar de un resultado, y el conector registra un `mcp.result` con `error: "rejected"` y `rejection_source: "hook"`. La llamada declarada lleva `declared_before_call: true` y se envía una sola vez.

- `finish` y `think` no se controlan: no actúan sobre nada fuera de la conversación.
- Una acción que ya bloqueó uno de sus hooks `PreToolUse` se registra sin esperar.
- Si adjunta usted mismo el callback (`auto_attach=False`), llame a `callback.attach(conversation)` una vez creada la conversación: el modo estricto la necesita para bloquear una acción.
- El conector no controla las llamadas a modelos. Para rechazar las que no se pueden registrar, haga pasar el modelo por `undenia-gateway`.

## Interfaz gráfica de OpenHands

La interfaz gráfica (`openhands-ai`, imagen `docker.openhands.dev/openhands/openhands`) ejecuta cada conversación en un sandbox lanzado desde su propia imagen de servidor de agentes, con un SDK y un LiteLLM más antiguos que los que admite el conector. Regístrela con `undenia-gateway`:

- Settings → LLM → Advanced: URL base `http://host.docker.internal:8787/openai/v1`, clave de API = un token de la pasarela, modelo con el prefijo `openai/`;
- Settings → MCP: servidores remotos en `http://host.docker.internal:8787/mcp/<nombre>`, declarados en la configuración de la pasarela, con el token de la pasarela como bearer.

La pasarela registra cada llamada a un modelo y cada llamada a una herramienta MCP de las conversaciones de la interfaz, atribuidas al token. El [ejemplo de Docker Compose](https://github.com/undenia/undenia/tree/main/integrations/openhands/examples/compose) lo deja todo listo (`configure.sh` guarda los ajustes a través de la API REST de la interfaz), y la CI lo ejecuta con una interfaz real y un sandbox real. Los comandos de shell y las ediciones de archivos dentro del sandbox no pasan por la pasarela: ejecute el sensor de Undenia en el host de Docker para observarlos.

## Qué agente se registra

La pasarela o el sensor atribuye cada evento al proceso de OpenHands o a su token de pasarela. El conector también registra el agente que está detrás como `declared_agent_id`: el identificador de la conversación, con la clase del agente en el nombre del agente. Las llamadas a modelos y las acciones de una misma conversación llevan el mismo agente.

## Qué se registra

- Acciones: el nombre de la herramienta, el tipo de acción, el identificador de la llamada a la herramienta, el riesgo que el modelo asignó a la acción, el identificador de la respuesta del modelo que la pidió y el hash de los argumentos.
- Herramientas MCP: `server` es el nombre del servidor en la configuración MCP del agente y `tool` el nombre de la herramienta en ese servidor, tal como los registra `undenia-gateway`. Cuando OpenHands muestra la herramienta con otro nombre (`<servidor>_<herramienta>` cuando el agente tiene varios servidores), ese nombre figura en `agent_tool`. Cuando no se puede determinar el servidor, `server` sigue siendo `openhands:runtime`.
- Agentes ejecutados a través del Agent Client Protocol (`ACPAgent`: Claude Code, Codex, Gemini CLI...): cada llamada a una herramienta se convierte en un `mcp.call` y un `mcp.result`, con `server` = `openhands:acp` y `tool` = el tipo de herramienta ACP (`execute`, `read`, `edit`...), declarados cuando la llamada ha terminado (con éxito o con error). El título que el servidor ACP da a la llamada se guarda como hash. Estas llamadas ya se ejecutan en el proceso del servidor ACP, así que el modo estricto no puede bloquearlas.
- Observaciones: el tipo de observación, si la herramienta falló, el código de salida de los comandos de shell, la duración y el hash de la salida. Una llamada a una herramienta que no pudo ejecutarse o que una persona rechazó se registra con `error` igual a `agent_error` o `rejected`.
- Llamadas a modelos: lo que registra el conector de LiteLLM (proveedor, modelo, número de tokens, errores).

Los pensamientos y el razonamiento del agente nunca se leen. Fuera del modo estricto, un fallo de Undenia nunca bloquea ni ralentiza al agente. Los eventos que no se pudieron enviar se cuentan, y ese recuento se encadena en los eventos siguientes (`connector_dropped`).

## Configuración más sólida

El conector convierte el proceso de OpenHands en un testigo: alguien que controle la máquina del agente podría omitir acciones. Para registrar también lo que realmente salió hacia el proveedor del modelo, firmado por construcción, haga que la URL base del modelo apunte a `undenia-gateway`.

## Límites

- El modo estricto cubre las acciones, no las llamadas a modelos (use la pasarela) ni las llamadas a herramientas ACP (se ejecutan en el servidor ACP).
- La interfaz gráfica solo se registra a través de la pasarela: sus llamadas a modelos y sus llamadas MCP, no las acciones que se ejecutan en sus sandboxes.
