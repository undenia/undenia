---
title: Hermes Agent
description: Registrar cada llamada a un modelo y a una herramienta de un agente Hermes Agent (Nous Research), con un plugin.
---

El plugin `hermes-undenia` se conecta a [Hermes Agent](https://github.com/NousResearch/hermes-agent). Cada llamada del agente a un modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta (integrada, de un plugin o MCP) en un evento `mcp.call` y un evento `mcp.result`. Los eventos se envían al sensor local o a `undenia-gateway`, que los encadenan y los firman. De Hermes solo salen hashes de los prompts, las respuestas y los argumentos y resultados de las herramientas.

## Instalación

Hermes Agent 0.16 o posterior.

Con Hermes 1.x (script de instalación, Desktop, Docker), Hermes instala los plugins por sí mismo:

```bash
hermes plugins install undenia/undenia/integrations/hermes/plugin --enable
```

Si instalaste Hermes con pip o uv (versiones 0.16 a 0.19), instala el paquete en el mismo entorno y activa el plugin:

```bash
pip install hermes-undenia
hermes plugins enable undenia
```

## Configuración

Indica al plugin adónde enviar los eventos, en `~/.hermes/.env`:

```bash
UNDENIA_ENDPOINT=https://gateway.example.com   # o unix:///run/undenia/sdk.sock
UNDENIA_TOKEN=<token del gateway>
```

Después reinicia Hermes (`hermes gateway restart` con Hermes 1.x).

## Qué agente se registra

El gateway o el sensor atribuye cada evento al proceso de Hermes o a su token del gateway. El plugin también registra el agente en `declared_agent_id`: el nombre del perfil de Hermes (`hermes -p coder` se registra como `coder`), y `hermes` para el perfil por defecto. Con `UNDENIA_HERMES_AGENT_ID`, un solo nombre vale para todos los perfiles.

Las herramientas integradas y las de los plugins se declaran con `server: "hermes:local"` y su toolset de Hermes. Las herramientas MCP conservan el nombre de su servidor.

## Qué sale de Hermes

Solo hashes de la petición, la respuesta y los argumentos y el resultado de las herramientas, más algunas etiquetas: proveedor, modelo, host de la URL del proveedor, identificadores de sesión y de turno de Hermes, número de tokens, horas, estado de la herramienta, clase de error y código HTTP. Nunca el prompt de sistema, los mensajes, los identificadores de chat, los nombres de usuario, las claves ni los mensajes de error.

En el modo por defecto, un fallo de Undenia nunca bloquea ni ralentiza Hermes. Los eventos que no se pudieron enviar se cuentan, y ese total se encadena en los eventos siguientes (`connector_dropped`).

## Modo estricto

Con `UNDENIA_HERMES_STRICT=true`, el plugin declara cada llamada a una herramienta antes de ejecutarla. Si Undenia no acepta la declaración en `UNDENIA_HERMES_STRICT_TIMEOUT` segundos (2 por defecto), Hermes bloquea la llamada y le explica el motivo al modelo. Los hooks de Hermes no pueden rechazar una llamada a un modelo, así que el modo estricto solo cubre las herramientas. Para las llamadas a modelos, usa la configuración de abajo.

## La configuración más sólida

El plugin convierte a Hermes en un testigo. Quien controle la máquina de Hermes podría omitir llamadas. Hermes funciona con cualquier endpoint compatible con OpenAI, así que también puedes hacer pasar sus llamadas a modelos por `undenia-gateway`, que registra lo que realmente sale hacia el proveedor, firmado por construcción, y rechaza una llamada que no puede registrar:

```yaml
# ~/.hermes/config.yaml
model:
  provider: custom
  base_url: https://gateway.example.com/openai/v1
  default: gpt-4o
  api_key: <token del gateway>
```

Mantén también el plugin: añade las llamadas a herramientas y el perfil de Hermes, que el gateway no ve.

## Límites

- El modo estricto cubre las llamadas a herramientas. Las llamadas a modelos solo se rechazan con el gateway.
- Las llamadas auxiliares a modelos (títulos de sesión, compresión, visión) se registran con Hermes 1.x, que las comunica a los plugins.
- Un comando de shell ejecutado por la herramienta de terminal cuenta como una sola llamada. Lo que hace el comando le corresponde observarlo al sensor de Undenia.
