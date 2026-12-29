---
title: Open WebUI
description: Registrar cada intercambio con un modelo y cada llamada a una herramienta de Open WebUI con una función de filtro, por hash, sin cambiar la forma de conversar.
---

[Open WebUI](https://github.com/open-webui/open-webui) es una interfaz de chat autoalojada cuyos modelos pueden usar herramientas. El filtro de Undenia es un archivo Python que un administrador añade a ella. Cada intercambio se convierte en un evento `llm.request` y un evento `llm.response`, cada llamada a una herramienta en un evento `mcp.call` y un evento `mcp.result`, encadenados y firmados por el sensor local o por `undenia-gateway`. Los mensajes, los argumentos y los resultados se reducen a hashes SHA-256 dentro de Open WebUI.

Probado en un Open WebUI real 0.11.4 y 0.14.3, y con la última versión cada semana.

## Instalación

1. En Open WebUI, abra **Panel de administración → Funciones** y cree una función.
2. Pegue el contenido de [`undenia_filter.py`](https://github.com/undenia/undenia/blob/main/integrations/open-webui/undenia_filter.py) y guarde. Open WebUI instala el paquete `undenia` que necesita el filtro.
3. Active la función y hágala **global**, para que se aplique a todos los modelos.

Un servidor sin acceso a internet (`OFFLINE_MODE`) no instala paquetes: añada antes `undenia` a su imagen.

## Configuración

Cree un token del gateway (`undenia-gateway token --agent open-webui-prod`) y después rellene los ajustes de la función (`endpoint`, `token`), o defina dos variables en el servidor de Open WebUI:

```bash
UNDENIA_ENDPOINT=https://gateway.example.com
UNDENIA_TOKEN=<token del gateway>
```

Los ajustes se guardan en la base de datos de Open WebUI; las variables, no. Sin ninguno de los dos, los eventos van al sensor de la misma máquina.

| Ajuste | Por defecto | Qué hace |
| --- | --- | --- |
| `endpoint`, `token` | vacío | adónde enviar los eventos; vacío: las variables anteriores |
| `agent_id` | `open-webui` | el nombre de esta instalación en los eventos |
| `record_user` | desactivado | añade el SHA-256 del identificador del usuario |
| `priority` | 1000 | alta, para que Undenia vea los mensajes después de los demás filtros |

## Qué se registra

| En Open WebUI | Eventos de Undenia |
| --- | --- |
| un mensaje enviado a un modelo, desde el navegador o la API | `llm.request`: modelo, chat, hash de los mensajes |
| su respuesta | `llm.response`: hash, número de tokens, duración, número de llamadas al proveedor (`model_calls`) |
| una llamada a una herramienta, del espacio de trabajo o de un servidor MCP | `mcp.call` + `mcp.result`: herramienta, servidor, hashes de los argumentos y del resultado, duración |
| una herramienta que falla | lo mismo, con `error: tool_failed` |

Un modelo de su espacio de trabajo se registra con su modelo base en `model` y su propio nombre en `workspace_model`. El usuario nunca se registra, salvo que active `record_user`, y entonces solo como hash.

## Interrupciones de Undenia

El filtro nunca cambia ni bloquea un mensaje. Los eventos esperan en memoria y se reenvían durante un tiempo breve; si se pierde alguno, el evento siguiente dice cuántos (`connector_dropped`).

## Límites

- Una respuesta que usa herramientas requiere varias llamadas al modelo. Aquí forman un solo intercambio, con su número y el total de sus tokens.
- Una llamada al modelo que falla deja un `llm.request` sin respuesta.
- Las llamadas que Open WebUI hace por su cuenta, como los títulos de los chats, no pasan por los filtros.
- Un administrador puede desactivar el filtro. Para registrar lo que realmente sale hacia el proveedor, títulos incluidos, ponga también la dirección de la conexión OpenAI en `https://gateway.example.com/openai/v1`, con el token del gateway como clave, e [impida que se eluda](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
