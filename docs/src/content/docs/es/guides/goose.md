---
title: Goose
description: Registrar cada llamada al modelo y cada llamada a una herramienta MCP de Goose haciendo pasar su proveedor y sus extensiones por undenia-gateway.
---

[Goose](https://github.com/aaif-goose/goose) envía sus llamadas al modelo a un proveedor y sus llamadas a herramientas a extensiones MCP. Basta con apuntar ambos a [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta en un evento `mcp.call` y un evento `mcp.result`, observados y firmados por la pasarela. No se instala nada en Goose, y solo se encadenan hashes de los prompts, las respuestas y los argumentos y resultados de las herramientas.

Probado con Goose 1.30.0 (la versión más antigua admitida), 1.64.0 y la última versión publicada, cada semana. El [plugin de hooks](#herramientas-integradas-plugin-de-hooks) para las herramientas integradas requiere Goose 1.34.0 o posterior.

## Instalación

Hace falta un `undenia-gateway` en marcha con un upstream compatible con OpenAI llamado `openai`, y un token por instalación de Goose:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml \
  --agent goose-alice-laptop --name "Goose (alice, portátil)" --ttl 86400
```

Entregue el token a Goose a través de su entorno:

```bash
export UNDENIA_TOKEN=<token de la pasarela>   # clave del proveedor y extensiones HTTP
export UNDENIA_GATEWAY_TOKEN=$UNDENIA_TOKEN   # lo lee undenia-gateway mcp-stdio
```

Después ejecute el script de configuración de [`integrations/goose`](https://github.com/undenia/undenia/tree/main/integrations/goose):

```bash
uv run setup_goose.py install --gateway http://127.0.0.1:8787 \
  --model gpt-4o-mini --http github --set-default --strict
uv run setup_goose.py check --gateway http://127.0.0.1:8787
```

`install` escribe el proveedor `undenia` (`custom_providers/undenia.json`), coloca cada extensión stdio detrás de `undenia-gateway mcp-stdio`, apunta las extensiones Streamable HTTP indicadas con `--http` al proxy `/mcp/<nombre>` de la pasarela, convierte `undenia` en el proveedor por defecto y desactiva las extensiones que se ejecutan dentro de Goose. El `config.yaml` anterior se conserva, y `restore` lo restablece. `check` termina con el código 1 y enumera lo que todavía evita la pasarela.

## Configuración a mano

El proveedor, en `~/.config/goose/custom_providers/undenia.json`:

```json
{
  "name": "undenia",
  "engine": "openai",
  "display_name": "Undenia gateway",
  "api_key_env": "UNDENIA_TOKEN",
  "base_url": "http://127.0.0.1:8787/openai/v1/chat/completions",
  "models": [{ "name": "gpt-4o-mini", "context_limit": 128000 }],
  "supports_streaming": true,
  "requires_auth": true
}
```

Las extensiones, en `~/.config/goose/config.yaml`:

```yaml
GOOSE_PROVIDER: undenia
GOOSE_MODEL: gpt-4o-mini
extensions:
  filesystem:                      # servidor local, encapsulado
    type: stdio
    name: filesystem
    description: Archivos del proyecto
    enabled: true
    cmd: undenia-gateway
    args: [mcp-stdio, --server, filesystem, --gateway, "http://127.0.0.1:8787",
           --, npx, -y, "@modelcontextprotocol/server-filesystem@2.4.3", /srv/project]
    env_keys: [UNDENIA_GATEWAY_TOKEN]
    timeout: 300
  github:                          # servidor remoto, declarado en mcp.servers de la pasarela
    type: streamable_http
    name: github
    description: GitHub
    enabled: true
    uri: http://127.0.0.1:8787/mcp/github
    headers:
      Authorization: Bearer ${UNDENIA_TOKEN}
    env_keys: [UNDENIA_TOKEN]
    timeout: 300
```

Goose sustituye `${UNDENIA_TOKEN}` con el valor del entorno o de su almacén de secretos, así que el token nunca se escribe en un archivo. El proveedor OpenAI integrado en Goose también funciona: `GOOSE_PROVIDER=openai`, `OPENAI_HOST=http://127.0.0.1:8787`, `OPENAI_BASE_PATH=openai/v1/chat/completions`, `OPENAI_API_KEY=$UNDENIA_TOKEN`.

## La receta undenia-audited

```bash
goose run --recipe recipes/undenia-audited.yaml \
  --params task="Lista los archivos del proyecto" --params workdir=/srv/project
```

La receta selecciona el proveedor `undenia` y enumera sus extensiones explícitamente, de modo que Goose no carga nada más.

## Herramientas integradas (plugin de hooks)

El shell y el editor de archivos de `developer`, igual que las demás extensiones `platform`, se ejecutan dentro de Goose: sus llamadas nunca llegan a la pasarela. Para mantenerlas activas *y* en la evidencia, instale el plugin [`undenia-goose-hooks`](https://github.com/undenia/undenia/tree/main/integrations/goose-hooks) (Goose 1.34.0 o posterior). Sus hooks `PostToolUse` / `PostToolUseFailure` declaran cada llamada a la pasarela como `mcp.call` + `mcp.result` con el servidor `goose:local`, solo con hashes:

```bash
pipx install undenia-goose-hooks
undenia-goose-hooks install --endpoint https://gateway.example.com --agent-id goose-alice-laptop
undenia-goose-hooks check
uv run setup_goose.py check --gateway http://127.0.0.1:8787 --allow-hooks
```

`install` escribe el plugin en `~/.agents/plugins/undenia/`, donde Goose lo encuentra en su siguiente arranque. Lee el token de `UNDENIA_TOKEN` (o de un `--token-file` con permisos 600) y omite las extensiones que ya pasan por la pasarela, así que nada se registra dos veces. `--mode pre-and-post` declara además cada llamada antes de que se ejecute la herramienta. `check --allow-hooks` acepta las extensiones internas de Goose en cuanto el plugin está instalado.

El hook nunca rompe Goose: siempre termina con el código 0, no escribe nada en la salida estándar y se rinde tras `--timeout` segundos (2 por defecto). Un evento perdido se anota en un registro sin contenido y se cuenta, y el recuento se envía con los eventos siguientes. Goose 1.34 a 1.47 no envía el identificador de la llamada, y Goose anterior a 1.64 no pasa el resultado de la herramienta a los hooks: en ese caso los resultados se declaran con `result_missing: true`.

Estos eventos los **declara** un proceso que se ejecuta con la cuenta del usuario de Goose; la pasarela no los observa: quien controla esa cuenta puede quitar el plugin o enviar declaraciones falsas. `--strict` (herramientas integradas desactivadas) sigue siendo la configuración más sólida.

## Qué se registra

| Lo que hace Goose | Evento |
| --- | --- |
| una llamada al modelo, con o sin streaming | `llm.request`, `llm.response` (`body_sha256`, `status`, tokens) |
| una llamada al modelo rechazada por el proveedor | `llm.response` con su estado HTTP |
| una llamada a una herramienta MCP | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`) |
| una llamada denegada por la política de la pasarela | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| una llamada que necesita la aprobación de una persona | `approval.requested`, `approval.decided` |
| una llamada a una herramienta integrada, con el plugin de hooks | `mcp.call`, `mcp.result` (`server: goose:local`, declarados) |

Cada evento se atribuye al agente del token de la pasarela.

## El modelo de confianza, en pocas palabras

Goose no informa de nada por sí mismo: la pasarela ve las llamadas porque pasan por ella, y firma lo que ha visto. Quien controla la máquina de Goose puede dejar de usar la pasarela, pero no puede hacer que firme una llamada que no la ha atravesado. Si la pasarela está caída, las llamadas al modelo y las llamadas a herramientas encapsuladas fallan: nada ocurre sin quedar registrado.

## Evitar que se eluda la pasarela

Las extensiones de tipo `builtin` o `platform` (el shell y el editor de `developer`, `extensionmanager`, `summon`…) se ejecutan dentro de Goose, así que la pasarela no ve sus llamadas. `--strict` las desactiva y `check` señala las que estén activas, salvo si el [plugin de hooks](#herramientas-integradas-plugin-de-hooks) las declara y usted pasa `--allow-hooks`. No deje claves de proveedores en la máquina de Goose y bloquee la salida directa hacia los proveedores, como explica la sección [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la pasarela.

## Limitaciones

- La pasarela no registra las extensiones `builtin` y `platform`; el plugin de hooks solo las declara.
- Los registros locales de Goose guardan los prompts y las respuestas en claro en la máquina de Goose.
- Goose puede exportar trazas de OpenTelemetry, pero contienen los prompts en campos heredados incluso con la captura de contenido desactivada, y el receptor de OpenTelemetry de Undenia aún no está disponible.
- El archivo del proveedor `undenia` debe existir en la máquina: una receta no puede fijar la URL de un proveedor.
