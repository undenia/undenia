---
title: Pydantic AI
description: Enregistrer chaque appel de modèle et chaque appel d'outil de vos agents Pydantic AI à partir des spans OpenTelemetry du framework.
---

[Pydantic AI](https://github.com/pydantic/pydantic-ai) décrit déjà chaque appel de modèle et chaque appel d'outil avec des spans OpenTelemetry qui suivent les conventions GenAI. Envoyez ces spans au [récepteur OpenTelemetry](/fr/guides/otel/) de `undenia-gateway` : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, chaque appel d'outil un `mcp.call` et un `mcp.result`, chaînés et signés par la passerelle. Les prompts, les réponses, les arguments et les résultats des outils sont réduits à des empreintes SHA-256 dès leur arrivée à la passerelle.

Rien à installer côté Undenia en dehors de la passerelle. Le paquet facultatif `undenia-pydantic-ai` configure l'exportateur en un appel et nomme l'agent sur chaque span, ce que Pydantic AI 1.0 à 1.73 ne fait pas.

Testé avec Pydantic AI 1.0.0, 1.107.12 et 2.83.0 (versions prises en charge : 1.0 et suivantes, avant 3) et OpenTelemetry Python 1.35 et suivantes.

## Option 1 : OpenTelemetry seul

Émettez un jeton de passerelle pour l'application (`undenia-gateway token --agent <id>`), puis :

```bash
pip install "pydantic-ai-slim[openai]" opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<jeton de passerelle>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_SERVICE_NAME=invoice-app
```

```python
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from pydantic_ai import Agent

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=5)))
trace.set_tracer_provider(provider)
Agent.instrument_all()

agent = Agent("openai:gpt-5", name="invoice_agent")
```

Donnez un `name` à chaque agent : il devient `declared_agent_id`. Utilisez OpenTelemetry 1.35 ou plus récent : les exportateurs OTLP plus anciens réessaient jusqu'à 64 secondes quel que soit le délai configuré, ce qui peut retenir votre application à sa sortie quand la passerelle est arrêtée.

## Option 2 : le paquet d'aide

```bash
pip install undenia-pydantic-ai
export UNDENIA_ENDPOINT=https://gateway.example.com
export UNDENIA_TOKEN=<jeton de passerelle>
```

```python
import undenia_pydantic_ai

undenia_pydantic_ai.instrument(service_name="invoice-app", service_version="1.4.0")
```

`instrument()` crée son propre fournisseur de traces (échantillonnage toujours actif, sans le déclarer comme fournisseur global), exporte vers `<UNDENIA_ENDPOINT>/v1/otlp/traces` avec le jeton dans l'en-tête `Authorization`, par lots compressés en gzip depuis un fil d'exécution en arrière-plan, avec une file bornée et un délai borné, et appelle `Agent.instrument_all()` avec la capture du contenu activée. Il recopie aussi le nom de l'agent de chaque exécution sur tous les spans démarrés à l'intérieur, si bien que les appels gardent leur agent même lorsqu'ils sont exportés avant le span de l'exécution. `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` et `UNDENIA_CLIENT_KEY` sont lus comme dans le SDK Python. Il refuse un jeton placé dans l'URL et le `http` en clair vers autre chose qu'une adresse de bouclage (passez `allow_insecure_http=True` sur un réseau privé). `instrument().stats()` renvoie le nombre de spans exportés et perdus.

Pour garder votre propre configuration OpenTelemetry, ajoutez seulement le processeur de spans, avant votre exportateur :

```python
from undenia_pydantic_ai import AgentNameProcessor

provider.add_span_processor(AgentNameProcessor())
```

## Avec Logfire

[Logfire](https://logfire.pydantic.dev) configure OpenTelemetry pour Pydantic AI. Avec les variables d'exportation de l'option 1, il exporte aussi vers la passerelle :

```python
import logfire
from undenia_pydantic_ai import AgentNameProcessor

logfire.configure(
    send_to_logfire=False,  # ou True pour envoyer aussi à Logfire
    service_name="invoice-app",
    scrubbing=False,
    additional_span_processors=[AgentNameProcessor()],  # facultatif, voir plus haut
)
logfire.instrument_pydantic_ai()
```

Logfire masque avant l'export les valeurs qui semblent sensibles (un résultat d'outil contenant `password` devient `[Scrubbed due to 'password']`) : la passerelle calcule alors l'empreinte du texte masqué, qui ne prouve plus le contenu d'origine. Désactivez le masquage pour les spans envoyés à Undenia : la passerelle ne garde de toute façon que l'empreinte. Par défaut, Logfire renseigne aussi `service.version` avec le commit Git courant ; il devient la version de `via`.

## Capture du contenu

Contrairement à la plupart des instrumentations OpenTelemetry, Pydantic AI place par défaut les prompts, les réponses, les arguments et les résultats des outils sur ses spans (`include_content=True`). Gardez ce réglage : la passerelle calcule l'empreinte du contenu et jette le texte en clair dès réception, si bien que `body_sha256`, `args_sha256` et `result_sha256` permettent de prouver plus tard quel contenu exact a été échangé. Avec `include_content=False`, les événements enregistrent toujours qui a appelé quel modèle ou quel outil, quand, avec combien de jetons et avec quel résultat, et portent `body_missing` / `args_missing` / `result_missing`. Si le contenu ne doit jamais atteindre la passerelle, réglez `otlp.content: reject` sur la passerelle et `include_content=False` dans Pydantic AI.

Le contenu voyage en clair jusqu'à la passerelle, sous TLS : utilisez `https` et ne confiez le jeton de passerelle qu'à cette application. L'empreinte porte sur la sérialisation du contenu par Pydantic AI (le JSON de `gen_ai.input.messages`, les arguments de l'outil tels que Pydantic AI les a écrits), qui change d'une version à l'autre. Pour vérifier une empreinte, conservez le span (ou reconstruisez l'attribut à l'identique) et calculez-la comme le [documente le récepteur](/fr/guides/otel/#capture-du-contenu) :

```python
from undenia.client import content_sha256

content_sha256({"attributes": {"gen_ai.tool.call.arguments": arguments_json}, "events": []})
```

Le paquet d'aide laisse de côté le contenu binaire (images, documents) (`include_binary_content=False`) pour garder des requêtes légères.

## Ce qui est enregistré

| Span Pydantic AI | Événements Undenia | Remarques |
| --- | --- | --- |
| `chat <modèle>` | `llm.request` + `llm.response` | `provider`, `model`, `tokens_in`, `tokens_out`, `response_id`, `finish_reasons`, `conversation_id` (depuis `gen_ai.conversation.id`) ; `body_sha256` de `gen_ai.input.messages`, `gen_ai.system_instructions` et `gen_ai.tool.definitions` (requête) et de `gen_ai.output.messages` (réponse). Les appels en streaming sont enregistrés de la même façon. |
| `execute_tool <outil>` (2.x, ou `running tool` en 1.x) | `mcp.call` + `mcp.result` | `tool`, `call_id`, `server` = `<service.name>:local` ; `args_sha256` de `gen_ai.tool.call.arguments` (ou `tool_arguments`), `result_sha256` de `gen_ai.tool.call.result` (ou `tool_response`) |
| `invoke_agent <agent>` / `agent run` | aucun | nomme l'agent de ses appels |
| appel de modèle ou d'outil en échec | `error` | le type de l'exception (`RuntimeError`, `pydantic_ai.exceptions.ModelHTTPError`...), et `error_message_sha256` quand le span porte un message de statut. Le message lui-même n'est pas enregistré. |

Le résultat final, tout l'historique des messages de l'exécution (`pydantic_ai.all_messages`), les paramètres des requêtes au modèle, les traces de pile et tous les autres attributs sont écartés.

## Quel agent est enregistré

Les événements sont attribués au jeton de passerelle, jamais à ce que disent les spans. L'agent nommé par Pydantic AI (`Agent(name=...)`, `gen_ai.agent.name`) est conservé dans `declared_agent_id`. À partir de la version 1.74, Pydantic AI met le nom de l'agent sur chaque span. Avant, seul le span de l'exécution le porte, et les appels exportés avant ce span (exécutions plus longues qu'un lot d'export, 5 secondes par défaut) prennent le nom de `service.name` ; Pydantic AI 1.0 ne nomme son span d'exécution qu'avec `agent_name`, que le récepteur lit sur les spans du scope `pydantic-ai`, pour les appels exportés avec leur span d'exécution. Le `AgentNameProcessor` du paquet d'aide corrige ces deux cas quel que soit l'ordre d'export.

## Configuration la plus robuste

Les spans sont ce que l'application déclare. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur, signé par la passerelle, faites passer également les appels de modèle par le proxy LLM de la passerelle (`OPENAI_BASE_URL=https://gateway.example.com/openai/v1`, le jeton de passerelle comme clé d'API). Gardez les clés des fournisseurs hors de la machine de l'application et bloquez la sortie directe vers les fournisseurs, comme l'explique la section [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass) de la passerelle : une application qui contourne l'exportateur, ou qui appelle directement un fournisseur, reste alors visible.

## Comportement en cas de panne

Les spans partent depuis un fil d'exécution en arrière-plan. Une passerelle arrêtée, lente ou qui refuse le jeton ne casse ni ne bloque jamais l'agent : le processeur de lots jette des spans quand sa file est pleine et l'exportateur abandonne après son délai. Le test de bout en bout lance l'agent avec la passerelle arrêtée et avec un jeton refusé, et vérifie qu'il se termine sans retard.

## Limites

- Les spans arrivent quand ils se terminent ; l'application peut en omettre. L'échantillonnage donne une preuve incomplète : gardez l'échantillonneur par défaut, toujours actif.
- **`FallbackModel` dans Pydantic AI 2.x** : chaque tentative en échec est un span enfant `model request attempt` du span `chat` qui a répondu. Le récepteur l'enregistre comme un appel de modèle en échec à part entière (il a été facturé), et enregistre aussi l'appel qui a répondu. Pydantic AI 1.x n'enregistre que l'appel qui a répondu.
- Un appel de modèle en échec ne porte pas les messages d'entrée dans Pydantic AI : son `llm.request` a `body_missing: true`.
- L'ancien format de données de Pydantic AI (`InstrumentationSettings(version=1)`, 1.x seulement) place les messages dans un attribut `events`, et `event_mode="logs"` dans des enregistrements de journal : le récepteur ne lit ni l'un ni l'autre, donc les messages ne sont pas couverts par `body_sha256` (les arguments et résultats des outils le restent). Gardez le format par défaut.
- `instrument()` crée son propre fournisseur de traces : les spans des autres instrumentations (clients HTTP, bases de données) ne vont pas à la passerelle, sauf si vous passez `tracer_provider=`.
