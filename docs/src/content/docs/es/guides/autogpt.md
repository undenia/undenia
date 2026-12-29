---
title: AutoGPT
description: Registrar cada llamada al modelo y cada llamada a una herramienta MCP de sus agentes y del chat de AutoGPT enviándolas a través de undenia-gateway.
---

[AutoGPT](https://github.com/Significant-Gravitas/AutoGPT) es una plataforma para crear y ejecutar agentes hechos de bloques, que usted mismo puede alojar. Envíe sus llamadas al modelo y sus servidores MCP a través de [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, cada llamada a una herramienta MCP en un evento `mcp.call` y un evento `mcp.result`, observados, encadenados y firmados por el gateway. Solo se guardan hashes del contenido.

No hay nada que instalar en AutoGPT. Probado con la imagen oficial todo en uno `significantgravitas/autogpt` 0.12.2 y 0.12.27, y con la última versión cada semana.

## Entorno

El gateway necesita sus proveedores como upstreams (`openai`, `anthropic`) y sus servidores MCP en `mcp.servers`. Cree un token para la instalación de AutoGPT:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent autogpt-prod --name "AutoGPT"
```

Añada estas variables a AutoGPT ([`autogpt.env`](https://github.com/undenia/undenia/blob/main/integrations/autogpt/config/autogpt.env)) y reinícielo:

```bash
OPENAI_BASE_URL=https://gateway.example.com/openai/v1
ANTHROPIC_BASE_URL=https://gateway.example.com/anthropic
CHAT_USE_LOCAL=true
CHAT_BASE_URL=https://gateway.example.com/openai/v1
CHAT_API_KEY=<token del gateway>
CHAT_FAST_STANDARD_MODEL=gpt-5-mini
GRAPHITI_LLM_MODEL=gpt-5-mini
GRAPHITI_RERANKER_MODEL=gpt-5-mini
GRAPHITI_EMBEDDER_MODEL=text-embedding-3-large
```

Las dos primeras son para los bloques de IA. Las demás son para el chat, su memoria y el resumen que AutoGPT escribe después de cada ejecución. Puede sustituir `gpt-5-mini` por otro modelo del upstream.

## Bloques de IA

1. En los ajustes de integraciones, añada una clave de API de OpenAI o Anthropic cuyo valor sea el **token del gateway**. Sus claves de proveedor se quedan en el gateway.
2. Use esta clave en los bloques de IA de sus agentes, con un modelo de OpenAI o Anthropic.

## Bloque MCP Tool

1. En un bloque **MCP Tool**, introduzca la dirección de su servidor en el gateway, por ejemplo `https://gateway.example.com/mcp/records`.
2. Cuando el bloque pida un token, introduzca el **token del gateway** y elija una herramienta.

AutoGPT solo envía el token por HTTPS. También rechaza las direcciones privadas. Si su gateway tiene una, añádalo al entorno:

```bash
TRUST_ENDPOINTS_FOR_REQUESTS=["https://gateway.example.com"]
```

## Qué se registra

| AutoGPT hace | Eventos de Undenia |
| --- | --- |
| una llamada al modelo, por un bloque, el chat, su memoria o un resumen de ejecución | `llm.request` + `llm.response`: modelo, estado, número de tokens, hashes de la petición y de la respuesta |
| una llamada que el proveedor rechaza | lo mismo, con su estado HTTP, cada vez que AutoGPT lo intenta de nuevo |
| una llamada a una herramienta MCP | `mcp.call` + `mcp.result`: servidor, herramienta, desenlace, hashes de los argumentos y del resultado |

Los eventos se atribuyen al agente del token. Para distinguir dos agentes, dé a cada uno su propia clave de API, con su propio token.

## Interrupciones del gateway

Si el gateway está detenido o rechaza el token, el bloque no responde: ninguna llamada puede ocurrir sin quedar registrada.

## Límites

- Solo los bloques con un modelo de OpenAI o Anthropic pasan así por el gateway. AutoGPT llama a OpenRouter y a otros proveedores en direcciones fijas: no guarde claves para ellos.
- `CHAT_USE_LOCAL` desactiva el razonamiento ampliado del chat, que necesita el Claude Agent SDK.
- AutoGPT indexa sus bloques al arrancar, lo que requiere más de 1000 llamadas de embeddings la primera vez. También se registran. Si el gateway responde 429, aumente `limits.requests_per_minute` y `limits.burst` en su configuración.
- Los bloques que llaman a otros servicios, como la búsqueda web o las peticiones HTTP, no pasan por el gateway y no se registran.
- Quien edita los agentes puede usar otra clave. Guarde las claves de proveedor solo en el gateway y bloquee el acceso directo a los proveedores, como se describe en [Impedir que se eluda](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- AutoGPT guarda las entradas y salidas de las ejecuciones en claro en su propia base de datos. Undenia no cambia eso.
