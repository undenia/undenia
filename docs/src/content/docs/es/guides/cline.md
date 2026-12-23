---
title: Cline
description: Registrar cada llamada a herramienta del agente de código Cline con sus hooks, y sus llamadas al modelo y MCP a través de undenia-gateway.
---

[Cline](https://github.com/cline/cline) funciona en VS Code y, sin interfaz, como Cline CLI. Sus llamadas al modelo y sus llamadas MCP pueden pasar por `undenia-gateway`, que las registra y las firma con su propia clave. Sus herramientas integradas (comandos, lecturas y modificaciones de archivos) se ejecutan dentro de Cline: el paquete `@undenia/cline-hooks` instala hooks de Cline que declaran cada una de ellas como un evento `mcp.call` y un evento `mcp.result`. Solo salen de la máquina hashes de los argumentos y de los resultados de las herramientas.

| Cline | Evento de Undenia | Registrado por |
| --- | --- | --- |
| llamada al modelo | `llm.request` / `llm.response` | `undenia-gateway` (observado) |
| llamada MCP | `mcp.call` / `mcp.result` | `undenia-gateway` (observado) |
| herramienta integrada | `mcp.call` / `mcp.result`, `server: cline:local` | los hooks (declarado) |

## Instalar los hooks

Node.js 20.19 o posterior.

```bash
npm install --global @undenia/cline-hooks
undenia-cline-hooks install --endpoint https://gateway.example.com --token-file ~/.config/undenia/token
undenia-cline-hooks check --gateway https://gateway.example.com
```

`install` escribe un archivo de hook `PostToolUse` en `<Documents>/Cline/Hooks/` (su carpeta Documentos tal como la encuentra Cline para VS Code; en un equipo habitual, `~/Documents/Cline/Hooks/`, que también lee Cline CLI: cuando difieren, `install` lo indica y Cline CLI necesita `--hooks-dir ~/.cline/hooks`), y su configuración en `~/.config/undenia/cline-hooks.json`. Reinicie Cline. El token se queda en su archivo (modo 600) o en `UNDENIA_TOKEN`: nunca se escribe en los archivos de hook. Cline para VS Code suele arrancar sin las variables de su shell, así que allí es mejor usar `--token-file`.

Opciones útiles: `--mode pre-and-post` (declarar también cada llamada antes de que se ejecute), `--strict`, `--project CARPETA` (un solo espacio de trabajo: `<CARPETA>/.clinerules/hooks`), `--hooks-dir CARPETA` (otra carpeta, por ejemplo `~/.cline/hooks`), `--agent-id`. `undenia-cline-hooks uninstall` los quita.

Probado con Cline CLI 3.0.3, 3.0.77 y la última versión cada semana, y con Cline CLI 2.18.0, que incluye el núcleo de Cline para VS Code y por tanto su formato de hooks.

## Llamadas al modelo y servidores MCP

Haga que el proveedor de Cline apunte a la pasarela, con el token de la pasarela como clave de API. La pasarela registra cada llamada al modelo y la clave del proveedor nunca llega al equipo.

```bash
# Cline CLI
cline auth -p openai -k "$UNDENIA_TOKEN" -b https://gateway.example.com/openai/v1 -m <modelo>
```

En Cline para VS Code, elija el proveedor **OpenAI Compatible**, con la URL base `https://gateway.example.com/openai/v1` y el token de la pasarela como clave de API.

Para los servidores MCP, deje que la pasarela genere la entrada de Cline y péguela en `cline_mcp_settings.json` (panel de Cline → MCP Servers → Configure; Cline CLI: `~/.cline/data/settings/cline_mcp_settings.json`). Consulte [Clientes MCP](/es/guides/mcp-clients/).

```bash
undenia-gateway mcp-config --client cline --server filesystem --gateway https://gateway.example.com \
  --token-file ~/.config/undenia/token -- npx -y @modelcontextprotocol/server-filesystem ~/work
```

Los hooks omiten los servidores MCP que ya pasan por la pasarela, así que nada se registra dos veces. `undenia-cline-hooks check --gateway <url>` enumera los servidores MCP y el proveedor de Cline CLI que eluden la pasarela.

## Qué agente se registra

La pasarela atribuye cada evento al token que lo envió: dé a cada instalación de Cline su propio token. Los hooks declaran el identificador de agente de `--agent-id` (por defecto `cline`), que se conserva en `declared_agent_id`, y añaden el identificador de tarea de Cline, su identificador de agente, el agente padre (subagentes) y el hash de la ruta del espacio de trabajo.

## Modo estricto

Con `--strict`, un hook `PreToolUse` envía cada `mcp.call` antes de que se ejecute la herramienta y espera a que Undenia lo acepte. Si Undenia no lo acepta a tiempo, Cline detiene la tarea antes de que se ejecute la herramienta: un hook de Cline puede detener una tarea, no saltarse una sola llamada. En el modo normal, un fallo de Undenia nunca rompe ni ralentiza Cline: el hook siempre deja continuar la llamada, el envío está acotado (2 s, un reintento) y los eventos perdidos se registran sin contenido y se cuentan en los eventos siguientes (`connector_dropped`).

## Qué sale de Cline

El nombre de la herramienta, los nombres del servidor y de la herramienta MCP, el identificador de la llamada, los identificadores de tarea y de agente de Cline, la iteración, el código de salida de un comando, el número de elementos fallidos, la duración y los hashes SHA-256 de los argumentos, del resultado, de un texto de error y de la ruta del espacio de trabajo. Nunca un comando, un nombre o contenido de archivo, una salida, un texto de error, un prompt, el identificador de usuario que Cline pasa a los hooks ni un remoto de git.

## Modelo de confianza

Lo que registra la pasarela (llamadas al modelo y MCP) lo observa y lo firma la pasarela: Cline no puede cambiarlo. Lo que registran los hooks lo declara un programa que se ejecuta con la cuenta del usuario de Cline: quien controle esa cuenta puede desactivar los hooks o enviar eventos falsos. Undenia encadena y firma estos eventos, los atribuye al token de la pasarela y los marca como declarados.

## Límites

- Las herramientas que no ejecutan ningún hook no se registran: `attempt_completion` en Cline para VS Code.
- Cline para VS Code 4.x pasa a los hooks el resultado de las herramientas con salida estructurada como el texto `[object Object]`: su hash prueba entonces poco. Cline CLI 3.x pasa la salida real.
- Cline guarda su propio historial de tareas, prompts incluidos, en la máquina.
- En Windows, Cline CLI ejecuta los hooks `.ps1` sin `-ExecutionPolicy Bypass`: permita los scripts locales con `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.
