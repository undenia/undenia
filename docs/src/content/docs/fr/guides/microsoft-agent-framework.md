---
title: Microsoft Agent Framework
description: Enregistrer chaque appel de modèle et chaque appel d'outil de vos agents Microsoft Agent Framework, en Python et en .NET, à partir des spans OpenTelemetry du framework.
---

[Microsoft Agent Framework](https://github.com/microsoft/agent-framework) décrit déjà chaque appel de modèle et chaque appel d'outil avec des spans OpenTelemetry qui suivent les conventions GenAI, en Python comme en .NET. Envoyez ces spans au [récepteur OpenTelemetry](/fr/guides/otel/) de `undenia-gateway` : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, chaque appel d'outil un `mcp.call` et un `mcp.result`, chaînés et signés par la passerelle. Les prompts, les réponses, les arguments et les résultats des outils sont réduits à des empreintes SHA-256 dès leur arrivée à la passerelle.

Rien à installer côté Undenia en dehors de la passerelle. Le paquet Python facultatif `undenia-agent-framework` configure tout en un appel et nomme l'agent sur chaque span de modèle et d'outil, ce qu'Agent Framework ne fait que sur le span de l'agent.

Testé avec Agent Framework pour Python 1.0.0 et 1.29.0 (versions prises en charge : 1.0 et suivantes, avant 2), OpenTelemetry Python 1.39 et suivantes, et Agent Framework pour .NET (`Microsoft.Agents.AI`) 1.29.0 avec OpenTelemetry .NET 1.22.

## Python, option 1 : la configuration d'Agent Framework

Émettez un jeton de passerelle pour l'application (`undenia-gateway token --agent <id>`), puis :

```bash
pip install agent-framework-core agent-framework-openai opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer <jeton de passerelle>"
export ENABLE_SENSITIVE_DATA=true
export OTEL_SERVICE_NAME=invoice-app
```

```python
from agent_framework import Agent
from agent_framework.observability import configure_otel_providers

configure_otel_providers()

agent = Agent(client=client, name="invoice_agent", id="invoice-agent-1", tools=[...])
```

Trois détails comptent :

- **Écrivez l'en-tête avec une espace simple**, `Bearer <jeton>`, et non `Bearer%20<jeton>`. `configure_otel_providers()` lit lui-même `OTEL_EXPORTER_OTLP_*_HEADERS` et ne décode pas `%20` : la passerelle reçoit alors `Bearer%20…` et refuse le jeton (le SDK OpenTelemetry standard accepte les deux formes).
- **Utilisez la variable propre aux traces, `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`**, et `http/protobuf` : le protocole par défaut d'Agent Framework est gRPC, et une adresse de base `OTEL_EXPORTER_OTLP_ENDPOINT` enverrait vers `/v1/traces`, qui n'est pas la route de la passerelle. Les métriques et les logs ne sont pas nécessaires.
- **`ENABLE_SENSITIVE_DATA=true`** est ce qui place les prompts, les réponses, les arguments et les résultats des outils sur les spans (voir [capture du contenu](#capture-du-contenu)). Il est désactivé par défaut.

Donnez à chaque agent un `id` et un `name` : ils deviennent `declared_agent_id` et `declared_agent_name`. Si vous gardez votre propre configuration OpenTelemetry au lieu de `configure_otel_providers()` (Azure Monitor, un exportateur OTLP que vous construisez), appelez ensuite `enable_instrumentation(enable_sensitive_data=True)` depuis `agent_framework.observability`.

## Python, option 2 : le paquet d'aide

```bash
pip install undenia-agent-framework
export UNDENIA_ENDPOINT=https://gateway.example.com
export UNDENIA_TOKEN=<jeton de passerelle>
```

```python
import undenia_agent_framework

undenia_agent_framework.instrument(service_name="invoice-app", service_version="1.4.0")
```

`instrument()` exporte vers `<UNDENIA_ENDPOINT>/v1/otlp/traces` avec le jeton dans l'en-tête `Authorization`, par lots compressés en gzip depuis un fil d'exécution en arrière-plan, avec une file bornée et un délai d'attente borné. Agent Framework écrit dans le fournisseur de traces global : s'il est déjà défini (par `configure_otel_providers()`, `configure_azure_monitor()` ou votre propre code), le paquet y ajoute ses processeurs et vos autres exportateurs continuent de fonctionner ; sinon il en crée un (échantillonnage systématique) et le définit. Il active ensuite l'instrumentation d'Agent Framework avec les données sensibles, et conserve les dernières conventions GenAI même lorsque `OTEL_SEMCONV_STABILITY_OPT_IN` est défini pour d'autres bibliothèques (seul le réglage d'Agent Framework change, pas l'environnement). Il copie aussi l'identifiant et le nom de l'agent sur chaque span de modèle et d'outil, si bien que les appels gardent leur agent même lorsqu'ils sont exportés avant le span de l'agent. `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` et `UNDENIA_CLIENT_KEY` sont lues comme dans le SDK Python. Il refuse un jeton dans l'URL et le `http` en clair vers autre chose qu'une adresse de bouclage (passez `allow_insecure_http=True` sur un réseau privé). `instrument().stats()` renvoie le nombre de spans exportés et perdus.

Pour garder entièrement votre propre configuration OpenTelemetry, ajoutez seulement le processeur de spans :

```python
from undenia_agent_framework import AgentIdentityProcessor, enable_agent_framework

provider.add_span_processor(AgentIdentityProcessor())
enable_agent_framework()  # instrumentation et données sensibles activées, dernières conventions
```

## .NET

Agent Framework pour .NET émet les mêmes spans grâce à `UseOpenTelemetry` sur le client de chat et sur l'agent. Ajoutez le SDK OpenTelemetry et son exportateur OTLP (`OpenTelemetry`, `OpenTelemetry.Exporter.OpenTelemetryProtocol`) et donnez à l'exportateur, dans le code, l'URL complète des traces de la passerelle et le jeton :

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

Configurez l'exportateur dans le code : l'exportateur OTLP .NET configuré ainsi ne lit ni `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` ni `OTEL_EXPORTER_OTLP_TRACES_HEADERS`, et ajoute `/v1/traces` à `OTEL_EXPORTER_OTLP_ENDPOINT`, ce qui n'est pas la route de la passerelle. Instrumentez le client de chat (appels de modèle, et appels d'outils par le client qui invoque les fonctions) et l'agent (span de l'agent avec son identifiant et son nom). Le même `sourceName` doit être passé à `AddSource`. Une application complète se trouve dans [`integrations/microsoft-agent-framework/dotnet/`](https://github.com/undenia/undenia/tree/main/integrations/microsoft-agent-framework/dotnet) ; la CI l'exécute à travers une vraie passerelle. Il n'existe pas de paquet d'aide .NET : les spans de modèle et d'outil .NET sont des enfants du span de l'agent et partent avec lui dans les exécutions courtes, mais dans une exécution plus longue qu'un lot d'export (5 secondes par défaut), leur agent déclaré retombe sur `service.name`, comme en Python sans le paquet d'aide.

## Capture du contenu

Agent Framework ne place pas le contenu sur ses spans par défaut, en Python (`enable_sensitive_data`, `ENABLE_SENSITIVE_DATA`) comme en .NET (`EnableSensitiveData`). Activez-le pour les spans envoyés à Undenia : la passerelle calcule l'empreinte du contenu et abandonne le texte en clair dès la réception, si bien que `body_sha256`, `args_sha256` et `result_sha256` permettent de prouver plus tard quel contenu exact a été échangé. La documentation d'Agent Framework déconseille les données sensibles en production parce que la plupart des backends les conservent ; la passerelle Undenia, non. Sans elles, les événements enregistrent toujours qui a appelé quel modèle ou quel outil, quand, avec combien de jetons et avec quel résultat, et portent `body_missing` / `args_missing` / `result_missing`. Si le contenu ne doit jamais atteindre la passerelle, réglez `otlp.content: reject` sur la passerelle et laissez les données sensibles désactivées.

**Gardez les dernières conventions GenAI** (Python 1.15 et suivantes). Agent Framework les utilise par défaut, mais dès que `OTEL_SEMCONV_STABILITY_OPT_IN` est défini sans `gen_ai_latest_experimental` (par exemple `http` pour une autre instrumentation), il revient à la base v1.36 : les messages partent en événements de logs OTLP au lieu d'attributs de span, et les arguments et résultats des outils ne sont plus émis du tout. Chaque événement porte alors `*_missing`. Ajoutez `gen_ai_latest_experimental` à la variable, ou utilisez le paquet d'aide, qui le fait pour Agent Framework.

Le contenu voyage en clair jusqu'à la passerelle, dans TLS : utilisez `https` et ne confiez le jeton de passerelle qu'à cette application. L'empreinte porte sur la sérialisation du contenu par Agent Framework (le JSON de `gen_ai.input.messages`, les arguments de l'outil tels qu'Agent Framework les a écrits), qui diffère entre Python et .NET et peut changer d'une version à l'autre. Pour vérifier une empreinte, gardez le span (ou reconstruisez exactement l'attribut) et calculez-la comme le [documente le récepteur](/fr/guides/otel/#capture-du-contenu) :

```python
from undenia.client import content_sha256

content_sha256({"attributes": {"gen_ai.tool.call.arguments": arguments_json}, "events": []})
```

## Ce qui est enregistré

| Span d'Agent Framework | Événements Undenia | Notes |
| --- | --- | --- |
| `chat <modèle>` | `llm.request` + `llm.response` | `provider`, `model`, `tokens_in`, `tokens_out`, `response_id`, `finish_reasons`, `conversation_id` (l'identifiant de la réponse précédente d'une exécution sur l'API Responses) ; `body_sha256` de `gen_ai.input.messages`, `gen_ai.system_instructions` et `gen_ai.tool.definitions` (requête) et de `gen_ai.output.messages` (réponse). Les appels en streaming, les clients Responses et Chat Completions sont enregistrés de la même façon. |
| `execute_tool <outil>` | `mcp.call` + `mcp.result` | `tool`, `call_id` (l'identifiant d'appel d'outil du modèle), `server` = `<service.name>:local` ; `args_sha256` de `gen_ai.tool.call.arguments`, `result_sha256` de `gen_ai.tool.call.result` |
| `invoke_agent <agent>` | aucun | nomme l'agent de ses appels (`gen_ai.agent.id`, `gen_ai.agent.name`) ; ses totaux de jetons ne sont pas comptés deux fois |
| appel de modèle ou d'outil en échec | `error` | le type de l'exception (`ChatClientException`, `RuntimeError`, `System.ClientModel.ClientResultException`…), et `error_message_sha256` lorsque le span a un message de statut. Le message lui-même n'est pas enregistré. |

La conversation complète de l'agent, les définitions d'outils du span de l'agent, les paramètres de requête, les traces de pile, `server.address` et tous les autres attributs sont abandonnés.

## Quel agent est enregistré

Les événements sont attribués au jeton de passerelle, jamais à quoi que ce soit dans les spans. L'agent nommé par Agent Framework (`gen_ai.agent.id`, sinon `gen_ai.agent.name`) est conservé comme `declared_agent_id`. Agent Framework ne le place que sur le span `invoke_agent`, qui se termine en dernier. Le récepteur le trouve sur l'ancêtre quand les deux arrivent dans la même requête OTLP ; les appels exportés avant le span de leur agent (exécutions plus longues qu'un lot d'export) prennent le nom de `service.name`. Le processeur `AgentIdentityProcessor` du paquet d'aide copie l'identité sur chaque span dès son démarrage, ce qui règle le problème quel que soit l'ordre d'export.

## Configuration la plus robuste

Les spans sont ce que l'application déclare. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur, signé par la passerelle, faites passer également les appels de modèle par le proxy LLM de la passerelle (`base_url=https://gateway.example.com/openai/v1` sur le client OpenAI, le jeton de passerelle comme clé d'API). Gardez les clés des fournisseurs hors de la machine de l'application et bloquez la sortie directe vers les fournisseurs, comme l'explique la section [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass) de la passerelle : une application qui contourne l'exportateur, ou qui appelle directement un fournisseur, reste alors visible.

## Comportement en cas de panne

Les spans partent depuis un fil d'exécution en arrière-plan. Une passerelle arrêtée, lente ou qui refuse le jeton ne casse ni ne bloque jamais l'agent : le processeur par lots abandonne des spans quand sa file est pleine et l'exportateur renonce après son délai d'attente. Le test de bout en bout exécute l'agent (Python avec chaque configuration, et .NET) avec la passerelle arrêtée, avec un jeton refusé et avec un en-tête `Bearer%20`, et vérifie qu'il se termine sans retard.

## Limites

- Les spans arrivent quand ils se terminent ; l'application peut en omettre. L'échantillonnage donne des preuves incomplètes : gardez l'échantillonneur par défaut, qui garde tout.
- **Exécutions en streaming d'Agent Framework pour Python 1.0.0 à 1.2.1** : les spans d'une exécution en streaming n'ont pas de parent, donc rien ne relie leurs appels à l'agent (`declared_agent_id` retombe sur `service.name`, même avec le paquet d'aide). Corrigé en 1.2.2.
- Agent Framework pour Python 1.0 à 1.5 a l'instrumentation désactivée par défaut : `configure_otel_providers()`, `enable_instrumentation()` ou le paquet d'aide l'active.
- En .NET, un appel d'outil en échec porte le résultat `"null"` : son `mcp.result` contient l'empreinte de `"null"` au lieu de `result_missing` (son `error` est renseigné).
- Avec les conventions de base v1.36, le récepteur peut rattacher les messages des événements de logs d'Agent Framework (exportez aussi les logs vers `/v1/otlp/logs`) une fois que le jeton a déjà envoyé des logs, mais les arguments et résultats des outils ne sont jamais émis : gardez les dernières conventions.
- Les totaux de jetons qu'Agent Framework place sur les spans `invoke_agent` ne sont pas enregistrés ; chaque appel de modèle porte les siens.
