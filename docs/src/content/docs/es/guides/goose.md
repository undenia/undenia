---
title: Goose
description: Registrar cada llamada al modelo y cada llamada a una herramienta MCP de Goose haciendo pasar su proveedor y sus extensiones por undenia-gateway.
---

[Goose](https://github.com/aaif-goose/goose) envía sus llamadas al modelo a un proveedor y sus llamadas a herramientas a extensiones MCP. Basta con apuntar ambos a [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta en un evento `mcp.call` y un evento `mcp.result`, observados y firmados por la pasarela. No se instala nada en Goose, y solo se encadenan hashes de los prompts, las respuestas y los argumentos y resultados de las herramientas.

Probado con Goose 1.30.0 (la versión más antigua admitida), 1.64.0 y la última versión publicada, cada semana.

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

## Qué se registra

| Lo que hace Goose | Evento |
| --- | --- |
| una llamada al modelo, con o sin streaming | `llm.request`, `llm.response` (`body_sha256`, `status`, tokens) |
| una llamada al modelo rechazada por el proveedor | `llm.response` con su estado HTTP |
| una llamada a una herramienta MCP | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`) |
| una llamada denegada por la política de la pasarela | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| una llamada que necesita la aprobación de una persona | `approval.requested`, `approval.decided` |

Cada evento se atribuye al agente del token de la pasarela.

## El modelo de confianza, en pocas palabras

Goose no informa de nada por sí mismo: la pasarela ve las llamadas porque pasan por ella, y firma lo que ha visto. Quien controla la máquina de Goose puede dejar de usar la pasarela, pero no puede hacer que firme una llamada que no la ha atravesado. Si la pasarela está caída, las llamadas al modelo y las llamadas a herramientas encapsuladas fallan: nada ocurre sin quedar registrado.

## Evitar que se eluda la pasarela

Las extensiones de tipo `builtin` o `platform` (el shell y el editor de `developer`, `extensionmanager`, `summon`…) se ejecutan dentro de Goose, así que la pasarela no ve sus llamadas. `--strict` las desactiva y `check` señala las que estén activas. No deje claves de proveedores en la máquina de Goose y bloquee la salida directa hacia los proveedores, como explica la sección [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la pasarela.

## Limitaciones

- Las extensiones `builtin` y `platform` no se registran.
- Los registros locales de Goose guardan los prompts y las respuestas en claro en la máquina de Goose.
- Goose puede exportar trazas de OpenTelemetry, pero contienen los prompts en campos heredados incluso con la captura de contenido desactivada, y el receptor de OpenTelemetry de Undenia aún no está disponible.
- El archivo del proveedor `undenia` debe existir en la máquina: una receta no puede fijar la URL de un proveedor.
