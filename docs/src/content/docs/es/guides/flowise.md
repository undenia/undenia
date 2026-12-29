---
title: Flowise
description: Registrar cada llamada al modelo y cada llamada a una herramienta MCP de sus chatflows y agentflows de Flowise enviándolas a través de undenia-gateway.
---

[Flowise](https://github.com/FlowiseAI/Flowise) es un creador visual de agentes que usted mismo aloja. Envíe sus llamadas al modelo y sus servidores MCP a través de [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, cada llamada a una herramienta MCP en un evento `mcp.call` y un evento `mcp.result`, observados, encadenados y firmados por el gateway. Solo se guardan hashes del contenido.

No hay nada que instalar en Flowise. Probado con la imagen oficial 3.1.0 y 3.1.4, y con la última versión cada semana.

:::note
La imagen oficial 3.1.4 se detiene al arrancar con su base de datos SQLite por defecto (`this.db.exec is not a function`). Nuestras pruebas usan PostgreSQL (`DATABASE_TYPE=postgres`), que funciona.
:::

## Entorno

El gateway necesita sus proveedores como upstreams (`openai`, `anthropic`) y sus servidores MCP en `mcp.servers`. Cree un token para la instalación de Flowise:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent flowise-prod --name "Flowise"
```

Añada estas variables a Flowise ([`flowise.env`](https://github.com/undenia/undenia/blob/main/integrations/flowise/config/flowise.env)) y reinícielo:

```bash
UNDENIA_GATEWAY_TOKEN=<token del gateway>
OPENAI_BASE_URL=https://gateway.example.com/openai/v1
ANTHROPIC_BASE_URL=https://gateway.example.com/anthropic
```

Los modelos de OpenAI y Anthropic pasan entonces por el gateway, en todos los flujos.

## Modelos

1. En **Credentials**, cree una credencial de OpenAI o Anthropic cuya clave sea el **token del gateway**. Sus claves de proveedor se quedan en el gateway.
2. Use esta credencial en el nodo del modelo de sus flujos.
3. Si un nodo de OpenAI tiene un **Base Path**, póngalo en `https://gateway.example.com/openai/v1`: tiene prioridad sobre la variable. Para otro proveedor compatible con OpenAI, use la dirección de su upstream.

## Herramientas MCP

1. En **Variables**, cree `UNDENIA_GATEWAY_TOKEN` con el tipo **Runtime**: Flowise la lee de su entorno.
2. En un nodo **Custom MCP**, use esta configuración ([`mcp.json`](https://github.com/undenia/undenia/blob/main/integrations/flowise/config/mcp.json)), con el nombre de su servidor:

```json
{
  "url": "https://gateway.example.com/mcp/records",
  "headers": { "Authorization": "Bearer {{$vars.UNDENIA_GATEWAY_TOKEN}}" }
}
```

3. Actualice las acciones disponibles y elija sus herramientas.

Flowise rechaza los servidores MCP en direcciones privadas. Si su gateway tiene una, desactive este control y enumere los rangos que deben seguir rechazados. Para un gateway en `10.0.0.0/8`:

```bash
HTTP_SECURITY_CHECK=false
HTTP_DENY_LIST=127.0.0.0/8,169.254.0.0/16,172.16.0.0/12,192.168.0.0/16,::1,fc00::/7,fe80::/10,localhost
```

## Qué se registra

| Flowise hace | Eventos de Undenia |
| --- | --- |
| una llamada al modelo | `llm.request` + `llm.response`: modelo, estado, número de tokens, hashes de la petición y de la respuesta |
| una llamada que el proveedor rechaza | lo mismo, con su estado HTTP, cada vez que Flowise lo intenta de nuevo |
| una llamada a una herramienta MCP | `mcp.call` + `mcp.result`: servidor, herramienta, desenlace, hashes de los argumentos y del resultado |

Los eventos se atribuyen al agente del token. Para distinguir dos flujos, dé a cada uno su propia credencial, con su propio token.

## Interrupciones del gateway

Si el gateway está detenido o rechaza el token, el flujo no responde: ninguna llamada puede ocurrir sin quedar registrada.

## Límites

- Flowise se conecta de nuevo al servidor MCP en cada llamada a una herramienta, lo que requiere varias peticiones. Si el gateway responde 429, aumente `limits.requests_per_minute` y `limits.burst` en su configuración.
- Las herramientas propias de Flowise, como su calculadora, sus funciones personalizadas y su nodo HTTP, no pasan por el gateway y no se registran.
- Quien edita los flujos puede usar otra credencial u otra dirección. Guarde las claves de proveedor solo en el gateway y bloquee el acceso directo a los proveedores, como se describe en [Impedir que se eluda](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Flowise guarda las conversaciones en claro en su propia base de datos. Undenia no cambia eso.
