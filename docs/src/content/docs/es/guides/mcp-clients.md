---
title: Clientes MCP
description: Registrar cada llamada a herramientas MCP de Claude Code, Codex, Gemini CLI, Cursor, VS Code y otros clientes MCP a través de undenia-gateway.
---

`undenia-gateway` se sitúa entre tu cliente MCP y sus servidores MCP. Cada llamada a una herramienta se convierte en un evento `mcp.call` y un evento `mcp.result`, firmados por la pasarela y atribuidos al token de pasarela del cliente, y la pasarela aplica tu política de herramientas (permitir, denegar, aprobación humana). Solo entran en la cadena hashes de los argumentos y de los resultados. Conservas tu cliente y su archivo de configuración: solo cambia la entrada de cada servidor.

Dos formas de pasar por la pasarela:

- **Servidores locales (stdio)**: el cliente arranca `undenia-gateway mcp-stdio`, que arranca el servidor real y pide a la pasarela que compruebe y registre cada llamada.
- **Servidores remotos (Streamable HTTP)**: declaras el servidor en la configuración de la pasarela (`mcp.servers`) y el cliente se conecta a `<pasarela>/mcp/<nombre>` con su token de pasarela.

## Obtener la configuración de tu cliente

`undenia-gateway mcp-config` muestra la entrada en el formato de tu cliente. Clientes compatibles: `claude-code`, `claude-desktop`, `codex`, `gemini`, `cursor`, `vscode`, `copilot`, `cline`, `continue`, `goose`, `opencode`, `zed`, `windsurf`.

```bash
# Un servidor local: su comando después de --
undenia-gateway mcp-config --client cursor --server filesystem \
  -- npx -y @modelcontextprotocol/server-filesystem /srv/work

# Un servidor remoto declarado en la configuración de la pasarela
undenia-gateway mcp-config --client codex --server github --config /etc/undenia/gateway.yaml
```

El fragmento sale por la salida estándar; dónde ponerlo, por la salida de error. En [`gateway/examples/mcp-clients/`](https://github.com/undenia/undenia/tree/main/gateway/examples/mcp-clients) hay archivos listos para cada cliente.

Cada cliente recibe un token de pasarela, emitido para su propia identidad de agente:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent laptop-alice --ttl 28800
export UNDENIA_GATEWAY_TOKEN=<el token>
```

Los fragmentos nunca contienen el token. Leen `UNDENIA_GATEWAY_TOKEN` con la sintaxis propia de cada cliente:

| Cliente | Archivo | Token |
| --- | --- | --- |
| Claude Code | `.mcp.json`, o `claude mcp add-json` | `${UNDENIA_GATEWAY_TOKEN}` |
| Claude Desktop | `claude_desktop_config.json` (solo stdio) | valor que reemplazar, o archivo de token |
| Codex CLI | `~/.codex/config.toml` | `env_vars`, `bearer_token_env_var` |
| Gemini CLI | `~/.gemini/settings.json` | `$UNDENIA_GATEWAY_TOKEN`, permitida en `security.environmentVariableRedaction` |
| Cursor | `~/.cursor/mcp.json` | `${env:UNDENIA_GATEWAY_TOKEN}` |
| VS Code (modo agente de Copilot) | `.vscode/mcp.json` | entrada oculta (`${input:undenia-gateway-token}`) |
| GitHub Copilot (formato portable) | `.mcp.json`, `~/.copilot/mcp-config.json` | `${UNDENIA_GATEWAY_TOKEN}` |
| Cline | `cline_mcp_settings.json` | valor que reemplazar, o archivo de token |
| Continue | `.continue/mcpServers/undenia-gateway.yaml` | `${{ secrets.UNDENIA_GATEWAY_TOKEN }}` |
| Goose | `~/.config/goose/config.yaml` | `env_keys` |
| OpenCode | `opencode.json` | `{env:UNDENIA_GATEWAY_TOKEN}` |
| Zed | `settings.json` (`context_servers`) | valor que reemplazar, o archivo de token |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` | `${env:UNDENIA_GATEWAY_TOKEN}` |

Una entrada stdio tiene este aspecto (Claude Code):

```json
{
  "mcpServers": {
    "filesystem": {
      "type": "stdio",
      "command": "undenia-gateway",
      "args": ["mcp-stdio", "--server", "filesystem", "--gateway", "http://127.0.0.1:8787",
               "--", "npx", "-y", "@modelcontextprotocol/server-filesystem", "/srv/work"],
      "env": { "UNDENIA_GATEWAY_TOKEN": "${UNDENIA_GATEWAY_TOKEN}" }
    }
  }
}
```

y una entrada remota, este (Codex CLI):

```toml
[mcp_servers.github]
url = "http://127.0.0.1:8787/mcp/github"
bearer_token_env_var = "UNDENIA_GATEWAY_TOKEN"
```

Notas por cliente:

- **Claude Desktop** solo lee servidores locales en su archivo de configuración. Sus servidores remotos son conectores personalizados (Configuración → Conectores) a los que la nube de Anthropic llega por HTTPS público en el puerto 443: publica la pasarela detrás de tu proxy inverso y elige la autenticación por clave de API enviada como `Authorization: Bearer`. `mcp-config --client claude-desktop` muestra estos pasos para un servidor remoto.
- **Gemini CLI** oculta a los servidores MCP las variables cuyo nombre contiene `TOKEN`, `KEY` o `SECRET`. El fragmento añade `UNDENIA_GATEWAY_TOKEN` a `security.environmentVariableRedaction.allowed`; consérvalo al combinar el fragmento.
- **Codex CLI** solo pasa unas pocas variables a los servidores stdio: el fragmento transmite el token con `env_vars`.
- **VS Code** pide el token una sola vez y lo guarda en su almacén de secretos. El formato `copilot` es el que leen el entorno de Copilot y la CLI de Copilot.
- **Claude Desktop, Cline y Zed** no expanden variables: reemplaza `<gateway token>` y mantén el archivo privado, o usa un archivo de token (más abajo) con los servidores stdio.
- `http://` sin cifrar es solo para una pasarela en la misma máquina. Si no, usa `https://` y añade el nombre de host de la pasarela a `mcp.allowed_hosts`.

## Rotación del token

Los tokens de pasarela caducan (como máximo `auth.max_token_ttl_secs`). Para un cliente que se ejecuta durante días, una tarea programada, en una máquina que tiene la clave de los tokens, escribe un token nuevo en el archivo de token del cliente, de forma atómica y legible solo por su propietario:

```bash
# cada 30 minutos (cron, temporizador de systemd, CronJob de Kubernetes)
undenia-gateway token --config /etc/undenia/gateway.yaml --agent laptop-alice --ttl 3600 \
  --out /home/alice/.config/undenia/gateway-token
```

Después genera el fragmento con `--token-file`:

- **servidores stdio, todos los clientes**: el envoltorio vuelve a leer el archivo antes de cada llamada (`mcp-stdio --token-file`). El token nuevo se usa sin reiniciar el cliente. Si el token falta o ha caducado, la llamada se rechaza al instante.
- **servidores remotos, Claude Code y Codex CLI**: el fragmento define un programa de cabeceras (`headersHelper`, `http_headers_helper`) que ejecuta `undenia-gateway mcp-headers --token-file <ruta>` en cada conexión.
- **servidores remotos, otros clientes**: leen el token al conectarse. Reinícialos (o vuelve a conectar el servidor) tras una rotación, o emite un token que dure la sesión de trabajo.

`undenia-gateway token --format env` muestra `UNDENIA_GATEWAY_TOKEN=<token>` para un archivo de entorno.

## Qué se registra

| Origen | Evento | Contenido |
| --- | --- | --- |
| llamada a herramienta | `mcp.call` | servidor, herramienta, identificador de llamada, `args_sha256`, decisión de la política |
| resultado | `mcp.result` | `result_sha256`, estado (`ok`, `tool_error`, `upstream_error`, `blocked`), duración |
| aprobación | `approval.requested`, `approval.decided` | para las herramientas que la exigen |

Los argumentos y los resultados nunca aparecen en claro en la cadena: la pasarela los guarda, con los secretos ocultos y cifrados, aparte de la cadena, o solo su hash con `store_bodies: false`. El token nunca se registra, ni se pone en una URL ni en una línea de comandos.

## El modelo de confianza, en palabras sencillas

La pasarela registra lo que ve y lo firma con su propia clave. Con Streamable HTTP, ve ella misma la llamada y el resultado. Con un servidor stdio, el envoltorio se ejecuta junto al agente, con el usuario del agente: la pasarela decide si la llamada puede seguir y la registra antes de que llegue al servidor, pero el resultado que registra es el que informa el envoltorio. Cada evento nombra al agente del token que lo envió: un token por instalación de cliente te dice quién hizo qué.

## Evitar que se eluda la pasarela

La pasarela solo registra lo que pasa por ella. Un usuario que edita la configuración del cliente puede arrancar el servidor solo. Distribuye la configuración del cliente de forma centralizada cuando el cliente lo permita (ajustes MCP gestionados de Claude Code, requisitos de administrador de Codex, políticas de organización de VS Code y Copilot), deja que solo la pasarela llegue a los servidores MCP remotos y tenga sus credenciales, y ejecuta el sensor de Undenia junto al agente. Consulta [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).

## Límites

- Las peticiones MCP del servidor al cliente (sampling, elicitation) y las notificaciones del servidor aún no se reenvían.
- A los servidores remotos se llega por una sola sesión compartida por servidor. Envuelve con `mcp-stdio` los servidores que guardan estado por sesión.
- Los conectores remotos de Claude Desktop necesitan una pasarela accesible desde Internet por HTTPS.
- Los formatos de configuración cambian. Cada semana se comprueba cada fragmento con los esquemas que publican Codex, Gemini CLI y OpenCode, y ejecuciones reales de Claude Code, Codex CLI, Gemini CLI, OpenCode y Goose llaman a una herramienta a través de la pasarela. Los demás clientes se prueban leyendo su configuración tal como la describe su documentación.
