---
title: OpenLLMetry (Traceloop)
description: Enregistrer les appels de modèle et les appels d'outil qu'OpenLLMetry trace déjà (OpenAI, Anthropic, LangChain, MCP et d'autres) en envoyant ses spans à undenia-gateway.
---

[OpenLLMetry](https://github.com/traceloop/openllmetry) (le SDK Traceloop et ses instrumentations) décrit déjà les appels de modèle de dizaines de bibliothèques par des spans OpenTelemetry. Envoyez ces spans au [récepteur OpenTelemetry](/fr/guides/otel/) d'`undenia-gateway` : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, chaque appel d'outil un `mcp.call` et un `mcp.result`, chaînés et signés par la passerelle. Les prompts, les réponses, les arguments et les résultats des outils sont réduits à des empreintes SHA-256 dès leur arrivée à la passerelle.

Rien à installer côté Undenia en dehors de la passerelle : aucun paquet, quelques lignes de configuration.

Testé avec le SDK Traceloop 0.56.1 et 0.64.2 (versions prises en charge : 0.56.1 et suivantes, avant 1) et OpenTelemetry Python 1.45 et 1.46. Les instrumentations OpenAI, Anthropic, LangChain / LangGraph et MCP sont capturées lors d'exécutions réelles et rejouées par les tests du récepteur.

## Mise en place

Émettez un jeton de passerelle pour l'application (`undenia-gateway token --agent <id>`), puis :

```bash
pip install traceloop-sdk
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<jeton de passerelle>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5   # secondes
```

```python
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from traceloop.sdk import Traceloop
from traceloop.sdk.decorators import agent, tool

Traceloop.init(
    app_name="invoice-service",       # devient service.name
    exporter=OTLPSpanExporter(),      # adresse et jeton lus dans les variables ci-dessus
)

@tool(name="lookup_invoice")
def lookup_invoice(customer: str) -> str:
    ...

@agent(name="invoice_agent")
def answer(question: str) -> str:
    ...  # appels OpenAI, Anthropic, LangChain..., tracés par OpenLLMetry
```

Passez `exporter=` plutôt que `api_endpoint=`. Traceloop ajoute `/v1/traces` à `api_endpoint`, ce qui ne correspond pas au chemin du récepteur (`/v1/otlp/traces`), et avec un exportateur explicite Traceloop laisse ses exportateurs de métriques et de journaux désactivés : le récepteur ne prend que les traces. `Traceloop.init()` exporte depuis un processeur par lots en arrière-plan (gardez `disable_batch=False`, la valeur par défaut) et envoie ce qui reste en file à la sortie du processus.

Un exemple complet se trouve dans [`integrations/openllmetry/examples/invoice_agent.py`](https://github.com/undenia/undenia/blob/main/integrations/openllmetry/examples/invoice_agent.py).

### Anthropic

La bibliothèque Python d'Anthropic, à partir de la version 1.14, trace elle-même ses appels dès qu'OpenTelemetry est configuré, sans contenu, à côté des spans d'OpenLLMetry : chaque appel serait enregistré deux fois. Désactivez les spans de la bibliothèque :

```bash
export ANTHROPIC_OPEN_TELEMETRY=false
```

ou `anthropic.Anthropic(open_telemetry=False)`.

## Nommer l'agent

`@agent(name="invoice_agent")` copie `gen_ai.agent.name` sur chaque span créé dans la fonction décorée, appels de modèle et d'outil compris. Le récepteur le conserve comme `declared_agent_id` et `declared_agent_name`. Sans lui, les appels portent le nom de `service.name` (`app_name`).

Les agents LangGraph sont nommés par l'instrumentation LangChain d'OpenLLMetry (le `name` du graphe), mais le `gen_ai.agent.id` qu'elle écrit est l'identifiant de l'exécution, différent à chaque fois : `declared_agent_name` est stable, `declared_agent_id` ne l'est pas. Les événements sont de toute façon attribués au jeton de passerelle.

## Capture du contenu

Par défaut, OpenLLMetry place les prompts, les réponses, les arguments et les résultats des outils sur ses spans. La passerelle calcule l'empreinte du contenu et abandonne le texte en clair dès réception : `body_sha256`, `args_sha256` et `result_sha256` permettent de prouver plus tard quel contenu exact a été échangé.

Si le contenu ne doit pas quitter le processus, même chiffré par TLS, réglez `TRACELOOP_TRACE_CONTENT=false` (ou `Traceloop.init(trace_content=False)`) : les appels restent enregistrés, avec `body_missing` / `args_missing` à la place des empreintes. Utilisez le proxy LLM de la passerelle (voir plus bas) pour enregistrer ce qui est réellement parti vers le fournisseur.

Gardez `use_attributes=True`, la valeur par défaut. Avec `use_attributes=False`, OpenLLMetry envoie le contenu sous forme d'événements de journal OpenTelemetry par un journal d'événements que `Traceloop.init()` ne configure pas : rien ne serait haché.

Le contenu voyage en clair jusqu'à la passerelle, à l'intérieur de TLS : utilisez `https`, placez le jeton dans l'en-tête (jamais dans l'URL) et ne confiez le jeton de passerelle qu'à cette application. L'empreinte porte sur la sérialisation du contenu par OpenLLMetry (`gen_ai.input.messages`, `gen_ai.output.messages`...), qui peut changer d'une version à l'autre. Pour vérifier une empreinte, conservez le span et calculez-la comme le [documente le récepteur](/fr/guides/otel/#content-capture).

## Ce qui est enregistré

| Span OpenLLMetry | Événements Undenia | Notes |
| --- | --- | --- |
| appel de modèle (`openai.chat`, `anthropic.chat`, `ChatOpenAI.chat`...) | `llm.request` + `llm.response` | `provider`, `model`, `response_id`, `tokens_in`, `tokens_out`, `finish_reasons` ; `body_sha256` des messages de la requête, du prompt système et des définitions d'outils (requête) et de la réponse (réponse). Les appels en streaming sont enregistrés de la même façon. Les versions antérieures à 0.55 (attributs aplatis `gen_ai.prompt.N.*`) sont lues aussi. |
| span `@tool` (`<nom>.tool`) | `mcp.call` + `mcp.result` | `tool`, `call_id` (l'identifiant du span), `server` = `<service.name>:local` ; voir les limites pour les empreintes |
| outil LangChain / LangGraph (`execute_tool <outil>`) | `mcp.call` + `mcp.result` | comme ci-dessus, avec `args_sha256` et `result_sha256` |
| `@agent`, `@workflow`, `@task`, nœuds LangGraph | aucun | contexte ; ils nomment l'agent des appels situés en dessous |
| appel de modèle ou d'outil en échec | `error` | le type d'exception (`BadRequestError`, `RuntimeError`...) et `error_message_sha256`. Le message lui-même n'est pas enregistré. |

Tous les autres attributs (adresses des requêtes, métadonnées LangGraph, propriétés d'association) sont abandonnés.

## Configuration la plus robuste

Les spans sont ce que l'application déclare. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur, signé par la passerelle, faites passer les appels de modèle par le proxy LLM de la passerelle (`base_url` = `https://gateway.example.com/openai/v1`, le jeton de passerelle comme clé d'API). Gardez les clés des fournisseurs hors de la machine de l'application et bloquez l'accès direct aux fournisseurs, comme le décrit la section [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass) de la passerelle : une application qui contourne l'exportateur, ou qui appelle directement un fournisseur, reste alors visible.

## Comportement en cas de panne

Les spans partent du processeur par lots de Traceloop, dans un fil d'arrière-plan. Une passerelle arrêtée, lente ou qui refuse le jeton ne casse ni ne bloque jamais l'application : le processeur abandonne des spans quand sa file est pleine et l'exportateur renonce après son délai. Les tests chronomètrent l'application face à une passerelle lente, en erreur, qui refuse le jeton ou injoignable, ainsi qu'avec une file pleine, et vérifient qu'elle n'est pas ralentie.

## Limites

- **Les arguments et les résultats des spans `@tool` ne sont pas encore hachés.** OpenLLMetry les range dans `traceloop.entity.input` / `traceloop.entity.output`, que le récepteur ne lit pas aujourd'hui : l'appel d'outil est enregistré (nom, issue, durée, agent) avec `args_missing` et `result_missing`. Les appels d'outil LangChain sont hachés.
- **Les appels d'outil MCP ne sont pas enregistrés à partir des spans d'OpenLLMetry.** Son instrumentation MCP ne nomme pas l'outil sous une forme que le récepteur reconnaît, et elle ne démarre pas avec `mcp` 2.x. Les appels de modèle qui les entourent sont enregistrés. Faites passer les serveurs MCP par le proxy MCP de la passerelle pour enregistrer leurs appels.
- Aucun span d'outil ne porte l'identifiant d'appel d'outil du modèle : `call_id` est l'identifiant du span.
- Les versions du SDK Traceloop antérieures à 0.56.1 ne nomment pas l'outil sur les spans `@tool` (ces appels ne sont pas enregistrés), et celles antérieures à 0.64.1 demandent `opentelemetry-sdk` inférieur à 1.46.
- L'instrumentation Anthropic d'OpenLLMetry compte un jeton de sortie de trop sur les appels en streaming.
- Les spans arrivent quand ils se terminent ; l'application peut en omettre. L'échantillonnage donne une preuve incomplète : gardez l'échantillonneur par défaut, qui garde tout.
- Un appel de modèle en échec n'a pas de réponse : `body_missing: true` sur son `llm.response`.
- Testé en Python. OpenLLMetry pour JavaScript (`@traceloop/node-server-sdk`) émet les mêmes conventions mais n'est pas encore couvert par ces tests.
