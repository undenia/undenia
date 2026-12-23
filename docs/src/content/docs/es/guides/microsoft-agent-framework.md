---
title: Microsoft Agent Framework
description: Registrar cada llamada al modelo y cada llamada a herramienta de sus agentes de Microsoft Agent Framework, en Python y en .NET, a partir de los spans OpenTelemetry del propio framework.
---

[Microsoft Agent Framework](https://github.com/microsoft/agent-framework) ya describe cada llamada al modelo y cada llamada a herramienta con spans OpenTelemetry que siguen las convenciones GenAI, tanto en Python como en .NET. Envíe esos spans al [receptor OpenTelemetry](/es/guides/otel/) de `undenia-gateway`: cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, cada llamada a herramienta en un `mcp.call` y un `mcp.result`, encadenados y firmados por la pasarela. Los prompts, las respuestas, los argumentos y los resultados de las herramientas se reducen a huellas SHA-256 en cuanto llegan a la pasarela.

No hay nada que instalar del lado de Undenia aparte de la pasarela. El paquete opcional de Python `undenia-agent-framework` lo configura todo en una sola llamada y nombra al agente en cada span de modelo y de herramienta, algo que Agent Framework solo hace en el span del agente.

Probado con Agent Framework para Python 1.0.0 y 1.29.0 (versiones admitidas: 1.0 y posteriores, anteriores a 2), OpenTelemetry Python 1.39 y posteriores, y Agent Framework para .NET (`Microsoft.Agents.AI`) 1.29.0 con OpenTelemetry .NET 1.22.

## Python, opción 1: la configuración de Agent Framework

Emita un token de pasarela para la aplicación (`undenia-gateway token --agent <id>`) y después:

```bash
pip install agent-framework-core agent-framework-openai opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer <token de pasarela>"
export ENABLE_SENSITIVE_DATA=true
export OTEL_SERVICE_NAME=invoice-app
```

```python
from agent_framework import Agent
from agent_framework.observability import configure_otel_providers

configure_otel_providers()

agent = Agent(client=client, name="invoice_agent", id="invoice-agent-1", tools=[...])
```

Tres detalles importan:

- **Escriba la cabecera con un espacio normal**, `Bearer <token>`, no `Bearer%20<token>`. `configure_otel_providers()` lee por sí mismo `OTEL_EXPORTER_OTLP_*_HEADERS` y no decodifica `%20`, así que la pasarela recibe `Bearer%20…` y rechaza el token (el SDK estándar de OpenTelemetry acepta las dos formas).
- **Use la variable propia de las trazas, `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`**, y `http/protobuf`: el protocolo por defecto de Agent Framework es gRPC, y una dirección base `OTEL_EXPORTER_OTLP_ENDPOINT` enviaría a `/v1/traces`, que no es la ruta de la pasarela. Las métricas y los logs no hacen falta.
- **`ENABLE_SENSITIVE_DATA=true`** es lo que pone los prompts, las respuestas, los argumentos y los resultados de las herramientas en los spans (vea [captura del contenido](#captura-del-contenido)). Está desactivado por defecto.

Dé a cada agente un `id` y un `name`: se convierten en `declared_agent_id` y `declared_agent_name`. Si mantiene su propia configuración de OpenTelemetry en lugar de `configure_otel_providers()` (Azure Monitor, un exportador OTLP que usted construye), llame después a `enable_instrumentation(enable_sensitive_data=True)` de `agent_framework.observability`.

## Python, opción 2: el paquete auxiliar

```bash
pip install undenia-agent-framework
export UNDENIA_ENDPOINT=https://gateway.example.com
export UNDENIA_TOKEN=<token de pasarela>
```

```python
import undenia_agent_framework

undenia_agent_framework.instrument(service_name="invoice-app", service_version="1.4.0")
```

`instrument()` exporta a `<UNDENIA_ENDPOINT>/v1/otlp/traces` con el token en la cabecera `Authorization`, en lotes comprimidos con gzip desde un hilo en segundo plano, con una cola acotada y un tiempo de espera acotado. Agent Framework escribe en el proveedor de trazas global: si ya hay uno definido (por `configure_otel_providers()`, `configure_azure_monitor()` o su propio código), el paquete le añade sus procesadores y sus demás exportadores siguen funcionando; si no, crea uno (muestreo siempre activo) y lo define. Después activa la instrumentación de Agent Framework con los datos sensibles, y mantiene las últimas convenciones GenAI aunque `OTEL_SEMCONV_STABILITY_OPT_IN` esté definido para otras bibliotecas (solo cambia el ajuste de Agent Framework, no el entorno). También copia el identificador y el nombre del agente en cada span de modelo y de herramienta, de modo que las llamadas conservan su agente aunque se exporten antes que el span del agente. `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` y `UNDENIA_CLIENT_KEY` se leen como en el SDK de Python. Rechaza un token en la URL y el `http` sin cifrar hacia cualquier dirección que no sea de bucle local (pase `allow_insecure_http=True` en una red privada). `instrument().stats()` devuelve el número de spans exportados y perdidos.

Para conservar por completo su propia configuración de OpenTelemetry, añada solo el procesador de spans:

```python
from undenia_agent_framework import AgentIdentityProcessor, enable_agent_framework

provider.add_span_processor(AgentIdentityProcessor())
enable_agent_framework()  # instrumentación y datos sensibles activados, últimas convenciones
```

## .NET

Agent Framework para .NET emite los mismos spans mediante `UseOpenTelemetry` en el cliente de chat y en el agente. Añada el SDK de OpenTelemetry y su exportador OTLP (`OpenTelemetry`, `OpenTelemetry.Exporter.OpenTelemetryProtocol`) y pase al exportador, en el código, la URL completa de trazas de la pasarela y el token:

```csharp
using Microsoft.Agents.AI;
using Microsoft.Extensions.AI;
using OpenTelemetry;
using OpenTelemetry.Exporter;
using OpenTelemetry.Resources;
using OpenTelemetry.Trace;

const string SourceName = "InvoiceApp";

using var tracerProvider = Sdk.CreateTracerProviderBuilder()
    .SetResourceBuilder(ResourceBuilder.CreateDefault().AddService("invoice-app", serviceVersion: "1.4.0"))
    .AddSource(SourceName)
    .AddOtlpExporter(o =>
    {
        o.Endpoint = new Uri("https://gateway.example.com/v1/otlp/traces");
        o.Protocol = OtlpExportProtocol.HttpProtobuf;
        o.Headers = "Authorization=Bearer " + Environment.GetEnvironmentVariable("UNDENIA_TOKEN");
    })
    .Build();

IChatClient chatClient = openAIClient.GetResponsesClient().AsIChatClient("gpt-5")
    .AsBuilder()
    .UseOpenTelemetry(sourceName: SourceName, configure: c => c.EnableSensitiveData = true)
    .Build();

AIAgent agent = new ChatClientAgent(chatClient, new ChatClientAgentOptions
{
    Id = "invoice-agent-1",
    Name = "invoice_agent",
    ChatOptions = new ChatOptions { Instructions = "...", Tools = [/* AIFunctionFactory.Create(...) */] },
})
    .AsBuilder()
    .UseOpenTelemetry(sourceName: SourceName, configure: c => c.EnableSensitiveData = true)
    .Build();
```

Configure el exportador en el código: el exportador OTLP de .NET configurado así no lee `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` ni `OTEL_EXPORTER_OTLP_TRACES_HEADERS`, y añade `/v1/traces` a `OTEL_EXPORTER_OTLP_ENDPOINT`, que no es la ruta de la pasarela. Instrumente el cliente de chat (llamadas al modelo, y llamadas a herramientas a través del cliente que invoca las funciones) y el agente (span del agente con su identificador y su nombre). El mismo `sourceName` debe pasarse a `AddSource`. Hay una aplicación completa en [`integrations/microsoft-agent-framework/dotnet/`](https://github.com/undenia/undenia/tree/main/integrations/microsoft-agent-framework/dotnet); la CI la ejecuta a través de una pasarela real. No existe paquete auxiliar para .NET: los spans de modelo y de herramienta de .NET son hijos del span del agente y salen con él en las ejecuciones cortas, pero en una ejecución más larga que un lote de exportación (5 segundos por defecto) su agente declarado pasa a ser `service.name`, como en Python sin el paquete auxiliar.

## Captura del contenido

Agent Framework no pone el contenido en sus spans por defecto, ni en Python (`enable_sensitive_data`, `ENABLE_SENSITIVE_DATA`) ni en .NET (`EnableSensitiveData`). Actívelo para los spans que se envían a Undenia: la pasarela calcula la huella del contenido y descarta el texto en claro al recibirlo, de modo que `body_sha256`, `args_sha256` y `result_sha256` permiten demostrar más adelante qué contenido exacto se intercambió. La documentación de Agent Framework desaconseja los datos sensibles en producción porque la mayoría de los backends los guardan; la pasarela de Undenia no. Sin ellos, los eventos siguen registrando quién llamó a qué modelo o herramienta, cuándo, con cuántos tokens y con qué resultado, y llevan `body_missing` / `args_missing` / `result_missing`. Si el contenido nunca debe llegar a la pasarela, configure `otlp.content: reject` en la pasarela y deje desactivados los datos sensibles.

**Mantenga las últimas convenciones GenAI** (Python 1.15 y posteriores). Agent Framework las usa por defecto, pero en cuanto `OTEL_SEMCONV_STABILITY_OPT_IN` se define sin `gen_ai_latest_experimental` (por ejemplo `http` para otra instrumentación), vuelve a la base v1.36: los mensajes salen como eventos de logs OTLP en lugar de atributos del span, y los argumentos y resultados de las herramientas dejan de emitirse. Cada evento lleva entonces `*_missing`. Añada `gen_ai_latest_experimental` a la variable, o use el paquete auxiliar, que lo hace para Agent Framework.

El contenido viaja en claro hasta la pasarela, dentro de TLS: use `https` y entregue el token de pasarela solo a esta aplicación. La huella cubre la serialización del contenido que hace Agent Framework (el JSON de `gen_ai.input.messages`, los argumentos de la herramienta tal como Agent Framework los escribió), que difiere entre Python y .NET y puede cambiar de una versión a otra. Para comprobar una huella, conserve el span (o reconstruya exactamente el atributo) y calcúlela como [documenta el receptor](/es/guides/otel/#captura-del-contenido):

```python
from undenia.client import content_sha256

content_sha256({"attributes": {"gen_ai.tool.call.arguments": arguments_json}, "events": []})
```

## Qué se registra

| Span de Agent Framework | Eventos de Undenia | Notas |
| --- | --- | --- |
| `chat <modelo>` | `llm.request` + `llm.response` | `provider`, `model`, `tokens_in`, `tokens_out`, `response_id`, `finish_reasons`, `conversation_id` (el identificador de la respuesta anterior en una ejecución con la API Responses); `body_sha256` de `gen_ai.input.messages`, `gen_ai.system_instructions` y `gen_ai.tool.definitions` (petición) y de `gen_ai.output.messages` (respuesta). Las llamadas en streaming y los clientes Responses y Chat Completions se registran igual. |
| `execute_tool <herramienta>` | `mcp.call` + `mcp.result` | `tool`, `call_id` (el identificador de llamada a herramienta del modelo), `server` = `<service.name>:local`; `args_sha256` de `gen_ai.tool.call.arguments`, `result_sha256` de `gen_ai.tool.call.result` |
| `invoke_agent <agente>` | ninguno | nombra al agente de sus llamadas (`gen_ai.agent.id`, `gen_ai.agent.name`); sus totales de tokens no se cuentan dos veces |
| llamada al modelo o a herramienta fallida | `error` | el tipo de la excepción (`ChatClientException`, `RuntimeError`, `System.ClientModel.ClientResultException`...), y `error_message_sha256` cuando el span tiene un mensaje de estado. El mensaje en sí no se registra. |

La conversación completa del agente, las definiciones de herramientas del span del agente, los parámetros de la petición, las trazas de pila, `server.address` y todos los demás atributos se descartan.

## Qué agente se registra

Los eventos se atribuyen al token de pasarela, nunca a nada de lo que digan los spans. El agente nombrado por Agent Framework (`gen_ai.agent.id`, si no `gen_ai.agent.name`) se conserva como `declared_agent_id`. Agent Framework solo lo pone en el span `invoke_agent`, que termina el último. El receptor lo encuentra en el antecesor cuando ambos llegan en la misma petición OTLP; las llamadas exportadas antes que el span de su agente (ejecuciones más largas que un lote de exportación) toman el nombre de `service.name`. El procesador `AgentIdentityProcessor` del paquete auxiliar copia la identidad en cada span en cuanto empieza, lo que lo resuelve sea cual sea el orden de exportación.

## Configuración más robusta

Los spans son lo que la aplicación declara. Para registrar también lo que realmente salió hacia el proveedor, firmado por la pasarela, haga pasar además las llamadas al modelo por el proxy LLM de la pasarela (`base_url=https://gateway.example.com/openai/v1` en el cliente de OpenAI, el token de pasarela como clave de API). Mantenga las claves de los proveedores fuera de la máquina de la aplicación y bloquee la salida directa hacia los proveedores, como explica la sección [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass) de la pasarela: así, una aplicación que se salte el exportador, o que llame directamente a un proveedor, sigue siendo visible.

## Comportamiento ante fallos

Los spans salen desde un hilo en segundo plano. Una pasarela caída, lenta o que rechaza el token nunca rompe ni bloquea al agente: el procesador por lotes descarta spans cuando su cola está llena y el exportador se rinde tras su tiempo de espera. La prueba de extremo a extremo ejecuta el agente (Python con cada configuración, y .NET) con la pasarela caída, con un token rechazado y con una cabecera `Bearer%20`, y comprueba que termina sin retraso.

## Límites

- Los spans llegan cuando terminan; la aplicación puede omitir algunos. El muestreo da pruebas incompletas: mantenga el muestreador por defecto, que lo conserva todo.
- **Ejecuciones en streaming de Agent Framework para Python 1.0.0 a 1.2.1**: los spans de una ejecución en streaming no tienen padre, así que nada vincula sus llamadas con el agente (`declared_agent_id` pasa a ser `service.name`, incluso con el paquete auxiliar). Corregido en 1.2.2.
- Agent Framework para Python 1.0 a 1.5 tiene la instrumentación desactivada por defecto: `configure_otel_providers()`, `enable_instrumentation()` o el paquete auxiliar la activan.
- En .NET, una llamada a herramienta fallida lleva el resultado `"null"`: su `mcp.result` contiene la huella de `"null"` en lugar de `result_missing` (su `error` sí está informado).
- Con las convenciones base v1.36, el receptor puede adjuntar los mensajes de los eventos de logs de Agent Framework (exporte también los logs a `/v1/otlp/logs`) una vez que el token ya ha enviado logs, pero los argumentos y resultados de las herramientas nunca se emiten: mantenga las últimas convenciones.
- Los totales de tokens que Agent Framework pone en los spans `invoke_agent` no se registran; cada llamada al modelo lleva los suyos.
