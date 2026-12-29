---
title: n8n
description: Registrar las llamadas al modelo, las llamadas a herramientas y las aprobaciones de sus flujos de IA en n8n.
---

[n8n](https://n8n.io) es una herramienta de automatización; con su nodo **AI Agent** muchos equipos construyen sus agentes. Undenia registra lo que hacen esos flujos de cuatro maneras, que puede combinar:

1. **Las llamadas al modelo a través de `undenia-gateway`**: la credencial de OpenAI apunta a la pasarela, que registra cada llamada al modelo que reenvía, firmada con su propia clave.
2. **Las herramientas MCP a través de la pasarela**: el nodo MCP Client Tool apunta a la pasarela, que registra cada llamada a una herramienta y aplica su política.
3. **Las trazas de n8n** (n8n autoalojado, 2.46 o posterior): n8n envía sus trazas OpenTelemetry a la pasarela, que registra las demás herramientas de los agentes (Code tool, HTTP Request tool, subflujos).
4. **El nodo Undenia** (`n8n-nodes-undenia`): declara las llamadas a herramientas y las aprobaciones que ocurren fuera de los nodos de IA.

Solo salen de n8n hashes SHA-256 del contenido. n8n es «fair-code» (Sustainable Use License), no código abierto; el nodo Undenia es Apache-2.0 y no contiene código de n8n. Probado con n8n 1.123 y 2.50.

## Llamadas al modelo a través de la pasarela

Cree un token de pasarela para la instancia de n8n (`undenia-gateway token --agent n8n-prod --name "n8n production" --ttl 2592000`) y, en n8n, una credencial **OpenAI**:

| Campo | Valor |
| --- | --- |
| API Key | el token de pasarela |
| Base URL | `http://<pasarela>:8787/openai/v1` |

Úsela en el **OpenAI Chat Model** de sus AI Agents. Funcionan los dos modos del nodo («Use Responses API» activado o no) y también las respuestas en streaming (*Options → Enable Streaming* del AI Agent con un disparador que transmite en streaming). La clave del proveedor se queda en la pasarela. Deje la URL en la credencial y no en *Options → Base URL* del nodo: n8n compara esa opción con la credencial.

Las credenciales de Anthropic y Gemini de n8n no tienen campo Base URL: envíe esos modelos a través de un proveedor compatible con OpenAI detrás de la pasarela, o regístrelos con las trazas de n8n (más abajo).

## Herramientas MCP a través de la pasarela

Declare el servidor MCP en la configuración de la pasarela (`mcp.servers`, consulte [Clientes MCP](/es/guides/mcp-clients/)) y, en el nodo **MCP Client Tool**:

| Campo | Valor |
| --- | --- |
| Endpoint | `http://<pasarela>:8787/mcp/<servidor>` |
| Server Transport | HTTP Streamable |
| Authentication | Bearer Auth, con una credencial Bearer que contiene el token de pasarela |

Añada el nombre de host de la pasarela a `mcp.allowed_hosts`. La pasarela registra el nombre de la herramienta MCP (`search_notes`), mientras que n8n muestra al modelo un nombre con el prefijo del nodo (`notes_search_notes`).

## Las trazas de n8n

n8n autoalojado, en la versión 2.46 o posterior, envía trazas OpenTelemetry con atributos de IA. Diríjalas al [receptor OTLP](/es/guides/otel/) de la pasarela:

```bash
N8N_OTEL_ENABLED=true
N8N_OTEL_EXPORTER_OTLP_ENDPOINT=http://<pasarela>:8787
N8N_OTEL_EXPORTER_OTLP_TRACING_PATH=/v1/otlp/traces
N8N_OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer <token de pasarela>"
N8N_OTEL_EXPORTER_SERVICE_NAME=n8n-prod   # se registra como agente declarado
```

Cada llamada al modelo de un agente se convierte en `llm.request` + `llm.response`, y cada llamada a una herramienta (cualquiera) en `mcp.call` + `mcp.result` con `server: "n8n:local"` y, si falla, `error` (la clase del error). Las trazas de n8n no llevan contenido: estos eventos tienen nombres, horas, recuentos de tokens y errores, no hashes. Las ejecuciones lanzadas a mano desde el editor no se trazan (`N8N_OTEL_TRACES_PRODUCTION_ONLY`).

## El nodo Undenia

Instálelo desde **Settings → Community nodes → Install**, paquete `n8n-nodes-undenia` (n8n autoalojado), o con `npm install n8n-nodes-undenia` en `~/.n8n/nodes` y un reinicio. Cree una credencial **Undenia Gateway API** con la URL de la pasarela y un token de pasarela; su prueba comprueba el token.

| Operación | Eventos | Campos |
| --- | --- | --- |
| Tool Call → Declare | `mcp.call` y/o `mcp.result` | *Tool*, *Server* (por defecto `n8n:local`), *Arguments* y *Result* (con hash), *Call ID*, *Failed* y *Error Code* |
| Approval → Request | `approval.requested` | *Action*, *Request ID* (por defecto: el identificador de la ejecución), *Approver Identity* (con hash), *Approver Role* |
| Approval → Decide | `approval.decided` | los mismos, y *Decision*: approved, rejected o expired |

Colóquelo después del paso que describe: después de un nodo HTTP Request que paga (*Tool Call → Declare*, *Arguments* = `{{ $('HTTP Request').params }}`, *Result* = `{{ $json }}`), o alrededor de un nodo Wait que envía una solicitud de aprobación (*Approval → Request* antes, *Approval → Decide* después, con el mismo *Request ID*). Los elementos (items) lo atraviesan sin cambios.

El [flujo de ejemplo](https://github.com/undenia/undenia/blob/main/integrations/n8n/examples/workflow-template.json) (un asistente de reembolsos) y un [ejemplo con Docker Compose](https://github.com/undenia/undenia/tree/main/integrations/n8n/examples/compose) reúnen las cuatro partes.

## Qué se registra

| n8n | Undenia | |
| --- | --- | --- |
| Llamada al modelo (credencial de OpenAI a través de la pasarela) | `llm.request` + `llm.response` | observado: modelo, streaming, estado, tokens, hashes de los cuerpos HTTP |
| Llamada del MCP Client Tool a través de la pasarela | `mcp.call` + `mcp.result` | observado: servidor, herramienta, estado (`ok`, `tool_error`), hashes de los argumentos y del resultado |
| Llamadas al modelo y a herramientas de los agentes en las trazas de n8n | `llm.*`, `mcp.*` | declarado: modelo, tokens, herramienta, `server: "n8n:local"`, clase del error, sin contenido |
| Nodo Undenia | `mcp.*`, `approval.*` | declarado: los campos de arriba, `workflow_id`, `execution_id`, nombre del nodo |

## Qué agente se registra

La pasarela atribuye cada evento al agente de su token. El nodo Undenia también registra el flujo como agente declarado (`declared_agent_id` = `n8n-workflow-<identificador del flujo>`, se cambia en *Options → Agent ID*); los eventos de las trazas de n8n declaran el nombre del servicio. Dé a cada instancia de n8n, o a cada equipo, su propio token.

## Fallos

Por defecto, el nodo Undenia envía sus eventos en segundo plano y devuelve el control de inmediato: una pasarela caída o bloqueada nunca hace fallar ni ralentiza el flujo. Los fallos se cuentan y se registran con un motivo breve (estado HTTP, código de error), nunca con contenido.

Con **Options → Strict**, el nodo espera (como mucho *Timeout*, 2 segundos por defecto) y falla si la pasarela no registró los eventos: el flujo no sigue sin su prueba. El ajuste **On Error** del nodo, propio de n8n, decide entonces: detener el flujo, continuar o enviar el fallo a la salida de error.

Las llamadas al modelo y a MCP que pasan por la pasarela fallan cuando está caída, como con un proveedor inaccesible: nada rodea a Undenia. n8n descarta las trazas que no puede enviar; las ejecuciones continúan.

## Qué sale de n8n

Desde el nodo Undenia: la herramienta, el servidor, la acción, el rol, la decisión y el código de error que usted escribió, el identificador del flujo, el de la ejecución y el nombre del nodo, y hashes SHA-256 de los argumentos, del resultado y de la identidad de quien aprueba (sin espacios alrededor y en minúsculas). Nunca un argumento, un resultado ni una dirección de correo. No escriba nombres, direcciones de correo ni mensajes de error en los campos que se envían en claro. El token solo viaja en la cabecera `Authorization`.

Desde las trazas de n8n: nombres de flujos, nodos y modelos, identificadores, horas, recuentos de tokens y clases de error. A través de la pasarela: las propias peticiones HTTP, que la pasarela reduce a hashes (y solo guarda, cifradas, si activa `store_bodies`).

## Red

- La pasarela suele estar en la misma red privada que n8n (una red de Docker) y escucha en HTTP simple; use `https://` con un certificado en el que n8n confíe (`NODE_EXTRA_CA_CERTS`) cuando atraviese una red que no controla. *Ignore SSL Issues* existe, pero debilita la conexión.
- Con la protección SSRF de n8n activada (`N8N_SSRF_PROTECTION_ENABLED=true`), las direcciones privadas quedan bloqueadas: permita la pasarela con `N8N_SSRF_ALLOWED_HOSTNAMES=<host de la pasarela>` o `N8N_SSRF_ALLOWED_IP_RANGES=<su dirección>/32`.

## Configuración más sólida

El nodo Undenia y las trazas de n8n convierten a n8n en un testigo: quien puede editar un flujo puede quitar un nodo o cambiar una credencial. La prueba es el paso por la pasarela: guarde las claves de los proveedores y las credenciales de los servidores MCP solo en la pasarela, y permita que solo el host de la pasarela llegue a los proveedores, para que saltarse Undenia rompa los nodos de IA en lugar de pasar desapercibido. Ejecute también el sensor local en el host de n8n.

## Límites

- n8n Cloud no puede llegar a una pasarela en su red, ni definir variables de entorno (trazas), ni instalar nodos de la comunidad no verificados. El nodo Undenia no está verificado por n8n: el analizador de paquetes de n8n exige la licencia MIT, y el nodo es Apache-2.0.
- Las herramientas de un AI Agent que no son herramientas MCP solo se registran con las trazas de n8n (2.46 o posterior), sin hashes de sus argumentos ni de sus resultados.
- Los hashes de la pasarela son los de los cuerpos HTTP; el nodo Undenia calcula el hash de lo que usted le da. Los hashes de un contenido corto o fácil de adivinar (un sí o un no, un número pequeño) pueden encontrarse probando valores.
