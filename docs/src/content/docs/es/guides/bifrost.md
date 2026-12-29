---
title: Bifrost
description: Registrar cada llamada al modelo y cada llamada a una herramienta MCP que pasa por Bifrost, bajo la clave virtual que la hizo, enviando sus spans OpenTelemetry a undenia-gateway.
---

[Bifrost](https://github.com/maximhq/bifrost) es una pasarela situada delante de los proveedores de modelos y de los servidores MCP. Su plugin OpenTelemetry describe cada llamada que hace. Envíe esos spans al [receptor OpenTelemetry](/es/guides/otel/) de `undenia-gateway`: cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, cada llamada a una herramienta MCP en un evento `mcp.call` y un evento `mcp.result`, encadenados y firmados por el gateway. Los prompts, las respuestas, los argumentos y los resultados de las herramientas se reducen a hashes SHA-256 al llegar al gateway.

No hay nada que instalar y sus agentes no cambian. Probado con la imagen oficial de Bifrost 2.0.0 y 2.10.0, y con la última versión cada semana. Se necesita una versión de `undenia-gateway` posterior a la 0.1.1.

## Configuración

Cree un token del gateway para Bifrost (`undenia-gateway token --agent bifrost-prod`) y dé dos variables a Bifrost:

```bash
export UNDENIA_OTLP_URL=https://gateway.example.com/v1/otlp/traces
export UNDENIA_AUTHORIZATION="Bearer <token del gateway>"
```

Después añada el plugin al `config.json` de Bifrost:

```json
{
  "plugins": [
    {
      "name": "otel",
      "enabled": true,
      "config": {
        "service_name": "bifrost",
        "collector_url": "env.UNDENIA_OTLP_URL",
        "trace_type": "genai_extension",
        "protocol": "http",
        "headers": { "Authorization": "env.UNDENIA_AUTHORIZATION" },
        "insecure": false,
        "plugin_span_filter": { "mode": "include", "plugins": [] }
      }
    }
  ]
}
```

Mantenga `"insecure": false`: si falta, Bifrost no comprueba el certificado del gateway. `plugin_span_filter` descarta los spans de los plugins internos de Bifrost, que Undenia no lee.

Otros dos ajustes, en `client`:

- `"enable_logging": true`. Sin los registros de Bifrost, el texto de las respuestas en streaming falta en sus spans, y esas respuestas se registran sin hash. Añada `"disable_content_logging": true` para que el contenido no entre en la base de registros de Bifrost.
- `"enforce_auth_on_inference": true`, con una clave virtual por agente. La clave es lo que distingue a sus agentes en las pruebas.

Hay una configuración completa en [`examples/config.json`](https://github.com/undenia/undenia/blob/main/integrations/bifrost/examples/config.json).

## Qué se registra

| Acción de Bifrost | Eventos de Undenia |
| --- | --- |
| una llamada al modelo, en streaming o no | `llm.request` + `llm.response`: proveedor, modelo, número de tokens, hashes de la petición y de la respuesta |
| una llamada al modelo fallida | lo mismo, con el tipo del error en `error`, nunca su mensaje en claro |
| una llamada a una herramienta MCP | `mcp.call` + `mcp.result`: herramienta, servidor MCP, hashes de los argumentos y del resultado |
| una herramienta que falla | lo mismo, con `error: tool_failed` |

El gateway atribuye cada evento al token de Bifrost. El identificador y el nombre de la clave virtual se conservan en `declared_agent_id` y `declared_agent_name`, nunca su valor. Una llamada hecha sin clave virtual lleva el nombre `bifrost`.

## Interrupciones de Undenia

Los spans salen después de la respuesta. Un gateway caído o que rechaza el token no ralentiza ni rompe las llamadas, pero los spans se pierden.

## Límites

- Bifrost declara sus propias llamadas. Para registrar lo que realmente salió hacia el proveedor, ponga también el `network_config.base_url` del proveedor en `https://gateway.example.com/openai`, con el token del gateway como clave, e [impida que se eluda](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Una petición que Bifrost rechaza, por ejemplo con una clave virtual desconocida, no registra nada: no se llamó a ningún modelo.
- Antes de Bifrost 2.2, el nombre del servidor MCP y el fallo de una herramienta no se registran.
