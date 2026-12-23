---
title: agentgateway
description: Registrar las llamadas a modelos y a herramientas MCP que pasan por agentgateway, a partir de sus spans de OpenTelemetry o encadenándolo delante de undenia-gateway.
---

[agentgateway](https://agentgateway.dev) (Linux Foundation) es un proxy para el tráfico MCP, A2A y hacia los modelos. Muchos equipos aplican ahí sus reglas a los agentes: autenticación, autorización de herramientas MCP, límites de uso, salvaguardas. Undenia añade la evidencia: un registro firmado y encadenado de las llamadas que lo atravesaron, con el contenido reducido a hashes SHA-256. Dos configuraciones, de pocas líneas cada una:

| | OpenTelemetry (por defecto) | Cadena |
| --- | --- | --- |
| Cómo | agentgateway envía sus spans de peticiones al receptor OpenTelemetry de [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) | agentgateway reenvía el tráfico MCP y hacia los modelos a `undenia-gateway`, que lo pasa a los proveedores y a los servidores MCP |
| Eventos | declarados, atribuidos al token de pasarela de agentgateway, con el nombre del agente que agentgateway autenticó | observados y firmados por la pasarela, atribuidos al token de la ruta |
| Hashes del contenido | solo llamadas al modelo, con la variante «contenido» (ver Limitaciones) | todos los cuerpos de petición y de respuesta |
| Undenia caído | agentgateway sigue sirviendo; las llamadas de ese intervalo no se registran | las llamadas se rechazan (fallo cerrado) |
| Política y aprobaciones de Undenia sobre las herramientas MCP | no | sí |

Probado con agentgateway oficial 1.4.1 (la versión más antigua admitida), 1.8.1 y la última versión, cada semana, con el binario publicado, la imagen oficial y el ejemplo de Docker Compose.

## Configuración OpenTelemetry

Cree un token de pasarela para agentgateway (uno por despliegue):

```bash
undenia-gateway token --config gateway.yaml --agent agentgateway-prod --ttl 86400
```

Añada [`undenia-tracing.yaml`](https://github.com/undenia/undenia/blob/main/integrations/agentgateway/config/undenia-tracing.yaml) a su configuración de agentgateway (agentgateway lee un único archivo):

```yaml
frontendPolicies:
  tracing:
    host: $UNDENIA_OTLP_HOST
    protocol: http
    path: /v1/otlp/traces
    randomSampling: true          # la evidencia no se muestrea
    filter: has(llm.provider) || mcp.methodName == "tools/call"
    attributes:
      gen_ai.agent.id: coalesce(apiKey.agent, jwt.sub, basicAuth.username, source.spiffeId)
    policies:
      backendAuth:
        key: $UNDENIA_TOKEN       # Authorization: Bearer, solo en las exportaciones
      # backendTLS: {}            # undenia-gateway detrás de https
```

```bash
export UNDENIA_OTLP_HOST=undenia-gateway.internal:8787
export UNDENIA_TOKEN=<token de pasarela>
agentgateway -f config.yaml
```

agentgateway sustituye las variables al cargar el archivo y no arranca si falta alguna. El filtro exporta solo las llamadas al modelo y a herramientas MCP, los dos tipos de petición que registra el receptor. `gen_ai.agent.id` nombra al agente que llama tal como agentgateway lo autenticó: el campo `agent` de los metadatos de su clave de API, el sujeto de su JWT, su usuario de Basic Auth o su identificador SPIFFE. Hay un ejemplo completo, con un servidor MCP, un agente A2A, OpenAI y claves de API que nombran a los agentes, en [`examples/otel/config.yaml`](https://github.com/undenia/undenia/blob/main/integrations/agentgateway/examples/otel/config.yaml).

agentgateway tiene un solo exportador de trazas. Si ya envía sus trazas a su propia herramienta, envíelas a un [OpenTelemetry Collector](/es/guides/otel-collector/) y añada allí el pipeline de Undenia.

### Hashes del contenido

El bloque anterior no envía contenido. [`undenia-tracing-content.yaml`](https://github.com/undenia/undenia/blob/main/integrations/agentgateway/config/undenia-tracing-content.yaml) añade cuatro atributos, que agentgateway evalúa al terminar cada petición, para que el receptor registre el SHA-256 del prompt y de la respuesta de las llamadas al modelo (`body_sha256`) y de los argumentos y resultados de las herramientas (`args_sha256`, `result_sha256`):

```yaml
      gen_ai.input.messages: toJson(llm.prompt)
      gen_ai.output.messages: toJson(llm.completion)
      gen_ai.tool.call.arguments: toJson(mcp.tool.arguments)
      gen_ai.tool.call.result: toJson(mcp.tool.result)
```

El contenido viaja entonces en claro hasta `undenia-gateway`, que lo reduce a su hash al recibirlo y nunca lo almacena ni lo escribe en sus registros. Desde agentgateway 1.5, las llamadas a herramientas se siguen registrando sin esos hashes (ver Limitaciones).

## Configuración en cadena

agentgateway conserva el enrutamiento, la autenticación y sus propias reglas; `undenia-gateway`, detrás, registra cada llamada, aplica su política MCP y sus aprobaciones, y guarda las claves de los proveedores y las credenciales de los servidores MCP. Declare los servidores MCP y los proveedores en la pasarela (`mcp.servers`, `upstreams`), cree un token de pasarela por ruta de agentgateway y dirija las rutas a la pasarela ([`examples/chain/config.yaml`](https://github.com/undenia/undenia/blob/main/integrations/agentgateway/examples/chain/config.yaml)):

```yaml
binds:
- port: 3000
  listeners:
  - routes:
    - name: billing-mcp
      matches:
      - path:
          pathPrefix: /mcp
      backends:
      - mcp:
          targets:
          - name: billing
            mcp:
              host: $UNDENIA_GATEWAY_URL/mcp/billing   # la entrada mcp.servers de la pasarela
            policies:
              backendAuth:
                key: $UNDENIA_TOKEN_MCP
    - name: models
      backends:
      - ai:
          name: openai
          provider:
            openAI: {}
          hostOverride: $UNDENIA_GATEWAY_HOST          # host:puerto de undenia-gateway
          pathPrefix: /openai/v1                       # el upstream «openai» de la pasarela
          policies:
            backendAuth:
              key: $UNDENIA_TOKEN_MODELS
```

La configuración de agentgateway no contiene ninguna clave de proveedor ni credencial MCP. Una herramienta prohibida por la política de la pasarela nunca llega al servidor MCP, y el agente recibe el rechazo de la pasarela. El [ejemplo de Docker Compose](https://github.com/undenia/undenia/tree/main/integrations/agentgateway/examples/compose) ejecuta esta configuración con la imagen oficial de agentgateway. Detrás de `https`, use URL `https://` y añada `backendTLS: {}` a las políticas de cada backend.

## Qué se registra

- **OpenTelemetry**: cada llamada al modelo como `llm.request` + `llm.response` (proveedor, modelo, identificador de respuesta, motivos de fin, número de tokens, fallo a partir de agentgateway 1.6), cada `tools/call` MCP como `mcp.call` + `mcp.result` (nombre de la herramienta, `mcp_method`), con `trace_id`, `span_id` y `via` = `agentgateway` y su versión. Las peticiones `initialize`, `tools/list` y A2A no registran nada. Los eventos se atribuyen al token de agentgateway; el agente nombrado por `gen_ai.agent.id` se conserva en `declared_agent_id` (sin política de autenticación: `agentgateway`).
- **Cadena**: lo que la pasarela registra para cualquier cliente de su proxy (ver la [guía de la pasarela](https://github.com/undenia/undenia/tree/main/gateway#evidence)): hashes de los cuerpos de petición y respuesta, estado, streaming, tokens, decisión de la política MCP y resultado (`ok`, `tool_error`, `upstream_error`, `blocked`), atribuidos al token de la ruta.

## Qué sale de agentgateway

- OpenTelemetry: solo los spans de las llamadas al modelo y a herramientas MCP, hacia la pasarela, por OTLP/HTTP: identificadores, nombres de modelos y herramientas, número de tokens y nombre del agente. Ningún contenido con el bloque por defecto; con la variante «contenido», los prompts, respuestas, argumentos y resultados de herramientas, que la pasarela reduce a su hash al recibirlos. agentgateway también pone los mensajes de error JSON-RPC (`mcp.error.message`) en los spans MCP: la pasarela descarta todo atributo que no recoge.
- Cadena: las propias llamadas, como con cualquier proxy. La pasarela guarda los cuerpos cifrados y con los secretos ocultos (`recording.store_bodies`), y en los eventos solo van hashes.
- El token de pasarela solo está en el entorno de agentgateway y en la cabecera `Authorization`: nunca en una URL, nunca en los registros de agentgateway ni en su `config_dump` de administración (probado). Mantenga la escucha de administración de agentgateway en la interfaz local y use `https` hacia la pasarela cuando esté en otra máquina.

## El modelo de confianza, en palabras sencillas

Con OpenTelemetry, agentgateway informa de lo que ha reenviado; la pasarela firma lo que recibe, con la hora de recepción, y lo atribuye al token de agentgateway. El nombre del agente es una declaración, tan fiable como la política de autenticación de agentgateway. Quien controla agentgateway puede omitir llamadas, pero no puede modificar ni borrar los eventos ya encadenados. Con la cadena, la pasarela registra ella misma lo que reenvía: los eventos son evidencia por construcción, y el agente es la ruta cuyo token se usó.

## Evitar que se eluda

agentgateway solo puede informar de las llamadas que lo atraviesan, y `undenia-gateway` solo registra lo que le llega. Haga de agentgateway la única salida de los agentes (reglas de tráfico saliente, ninguna clave de proveedor ni credencial MCP en las máquinas de los agentes) y, en la cadena, haga de la pasarela la única salida de agentgateway, como describe la sección [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la pasarela. Distribuya la configuración de agentgateway de forma centralizada para que el bloque de trazas no pueda desaparecer sin que se note: un agentgateway que deja de enviar aparece como un hueco en los eventos de su token.

## Comportamiento ante fallos

- **OpenTelemetry**: los spans se exportan después de la respuesta, por lotes (cada 5 segundos por defecto). Una pasarela caída, que no responde o que rechaza el token nunca ralentiza ni rompe una llamada a través de agentgateway (probado con el binario real); las llamadas de ese intervalo no se registran. Los spans que siguen en memoria cuando agentgateway se detiene pueden perderse.
- **Cadena**: la pasarela registra antes de responder y rechaza lo que no puede registrar. Cuando está caída, agentgateway devuelve un error para las llamadas dirigidas a ella: nada elude la evidencia. Es el modo estricto.

## Limitaciones

- Las llamadas **A2A** aún no se registran. Serán eventos `agent.handoff` cuando se añada ese tipo (diseño 0013); A2A no tiene un tipo propio en Undenia.
- **Hashes de las herramientas MCP (OpenTelemetry)**: desde agentgateway 1.5, el span de la llamada al servidor MCP también nombra la herramienta, y la pasarela registra ese span interno, que no tiene contenido: las llamadas a herramientas llevan `args_missing` y `result_missing` incluso con la variante «contenido». agentgateway 1.4 obtiene los hashes. Está prevista una mejora del receptor. Use la cadena para tener los hashes de las herramientas.
- **Llamadas fallidas (OpenTelemetry)**: una herramienta que falla (resultado `isError` o error JSON-RPC) se registra como una llamada correcta, igual que una llamada al modelo rechazada por el proveedor antes de agentgateway 1.6. La cadena registra los resultados exactos.
- El `server` de las herramientas es `mcp`, no el nombre del destino de agentgateway; las rutas y los backends no se registran.
- agentgateway exporta a una sola herramienta de trazas: combínelo con la suya mediante un OpenTelemetry Collector.
- Los tokens de pasarela caducan: reinicie agentgateway con un valor nuevo antes de que caduquen (agentgateway recarga su archivo de configuración, no su entorno).
