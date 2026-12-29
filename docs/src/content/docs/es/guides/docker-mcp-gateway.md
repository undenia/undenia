---
title: Docker MCP Gateway
description: Registrar cada llamada a una herramienta hecha a través de Docker MCP Gateway colocando undenia-gateway delante, por HTTP o stdio.
---

[Docker MCP Gateway](https://github.com/docker/mcp-gateway) ejecuta servidores MCP en contenedores y los ofrece a su asistente como un solo servidor MCP. Coloque [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) delante: cada llamada a una herramienta se convierte en un evento `mcp.call` y un evento `mcp.result`, encadenados y firmados. Solo se guardan hashes de los argumentos y de los resultados.

No hay nada que instalar en Docker. Probado con la imagen oficial 0.40.4 y 0.44.3, y con la última versión cada semana.

## Nombrar claramente las herramientas

`undenia-gateway` ve Docker MCP Gateway como un solo servidor. Dos de sus funciones deciden lo que dice la evidencia:

```bash
docker mcp feature enable tool-name-prefix
docker mcp feature disable dynamic-tools
```

Con la primera, una herramienta lleva el nombre de su servidor, por ejemplo `github__create_issue`. La segunda permite que un modelo ejecute una herramienta a través de otra, `mcp-exec`: la evidencia diría entonces `mcp-exec`, y el nombre real solo estaría en los argumentos reducidos a un hash. Está activada por defecto.

## Su asistente inicia el gateway (stdio)

Es el caso más común. `undenia-gateway mcp-stdio` inicia Docker MCP Gateway y hace verificar y registrar cada llamada. En la configuración de su cliente MCP ([`mcp.json`](https://github.com/undenia/undenia/blob/main/integrations/docker-mcp-gateway/config/mcp.json)), sustituya la entrada `docker` por:

```json
{
  "mcpServers": {
    "docker": {
      "type": "stdio",
      "command": "undenia-gateway",
      "args": [
        "mcp-stdio",
        "--server",
        "docker",
        "--gateway",
        "http://127.0.0.1:8787",
        "--",
        "docker",
        "mcp",
        "gateway",
        "run"
      ],
      "env": { "UNDENIA_GATEWAY_TOKEN": "${UNDENIA_GATEWAY_TOKEN}" }
    }
  }
}
```

`undenia-gateway mcp-config --client <cliente> --server docker -- docker mcp gateway run` muestra la misma entrada para su cliente: véase [Clientes MCP](/es/guides/mcp-clients/).

## El gateway funciona como servicio (HTTP)

Inicie Docker MCP Gateway con un token de su elección:

```bash
export MCP_GATEWAY_AUTH_TOKEN=$(openssl rand -hex 32)
docker mcp gateway run --transport streaming --port 8811
```

Añádalo a la configuración de `undenia-gateway` ([`gateway.yaml`](https://github.com/undenia/undenia/blob/main/integrations/docker-mcp-gateway/config/gateway.yaml)), con el mismo valor en `DOCKER_MCP_TOKEN`:

```yaml
# Add to the configuration of undenia-gateway. Clients then use
# https://<undenia-gateway>/mcp/docker, with their gateway token.
mcp:
  servers:
    - name: docker
      # Docker MCP Gateway, started with --transport streaming --port 8811.
      url: http://127.0.0.1:8811/mcp
      # The value of its MCP_GATEWAY_AUTH_TOKEN.
      bearer: { env: DOCKER_MCP_TOKEN }
  # Host names that clients use to reach undenia-gateway.
  allowed_hosts: [localhost, 127.0.0.1]
  policy:
    version: 1
    default: allow
```

Después dé a sus clientes `https://<undenia-gateway>/mcp/docker` y un token de `undenia-gateway`. Nunca ven el token de Docker MCP Gateway.

## Qué se registra

| A través de Docker MCP Gateway | Eventos de Undenia |
| --- | --- |
| una llamada a una herramienta | `mcp.call` + `mcp.result`: servidor `docker`, herramienta, desenlace, hashes de los argumentos y del resultado |
| una herramienta que falla | lo mismo, con el estado `tool_error` |
| Docker MCP Gateway está detenido | lo mismo, con el estado `upstream_error` |

Los eventos se atribuyen al agente del token. Para rechazar algunas herramientas o pedir una aprobación, use la [política MCP](https://github.com/undenia/undenia/blob/main/gateway/README.md#mcp-policy-and-approvals).

## Interrupciones de Undenia

Si `undenia-gateway` está detenido o rechaza el token, la llamada a la herramienta se rechaza: ninguna llamada puede ocurrir sin quedar registrada.

## Límites

- Quien configura el cliente puede llamar a Docker MCP Gateway directamente. Cuando funciona como servicio, guarde su token solo en `undenia-gateway` e [impida que se eluda](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Los interceptores de Docker (`--interceptor`) no se usan: el que se ejecuta después de una llamada no recibe ni el nombre de la herramienta ni sus argumentos.
