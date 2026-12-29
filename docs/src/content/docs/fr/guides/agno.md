---
title: Agno
description: Enregistrer chaque appel de modèle et chaque appel d'outil des agents Agno en envoyant leurs spans OpenTelemetry à undenia-gateway.
---

L'instrumentation OpenInference de [Agno](https://docs.agno.com) décrit chaque appel de modèle et chaque appel d'outil d'un agent avec des spans OpenTelemetry. Envoyez ces spans au [récepteur OpenTelemetry](/fr/guides/otel/) d'`undenia-gateway` : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, chaque appel d'outil un `mcp.call` et un `mcp.result`, chaînés et signés par le gateway. Les prompts, les réponses, les arguments et les résultats d'outils sont réduits à des hash SHA-256 à leur arrivée au gateway.

Il n'y a aucun paquet Undenia à installer : quelques lignes de configuration suffisent. Testé avec Agno 2.7.2 et 3.3.6.

## Configuration

Créez un jeton de gateway pour l'application (`undenia-gateway token --agent <id>`), puis :

```bash
pip install agno openai openinference-instrumentation-agno \
  opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<jeton du gateway>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5
export OTEL_SERVICE_NAME=invoice-agent   # nomme l'application
```

```python
from openinference.instrumentation.agno import AgnoInstrumentor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
AgnoInstrumentor().instrument(tracer_provider=provider)
```

Exécutez ce code une fois, avant de créer vos agents, et appelez `provider.shutdown()` avant la fin du processus : il envoie les spans encore dans la file. Un exemple complet se trouve dans [`examples/invoice_agent.py`](https://github.com/undenia/undenia/blob/main/integrations/agno/examples/invoice_agent.py).

## Ce qui est enregistré

| Span Agno | Événements Undenia |
| --- | --- |
| appel de modèle, en streaming ou non | `llm.request` + `llm.response` : modèle, fournisseur, nombre de tokens, hash de la requête et de la réponse |
| appel d'outil | `mcp.call` + `mcp.result` sur le serveur `<nom du service>:local` : outil, hash des arguments et du résultat |
| appel de modèle ou d'outil en échec | la même chose, avec le type de l'exception dans `error`, jamais son message en clair |
| exécution d'un agent, d'une équipe ou d'un workflow | aucun : contexte |

## Quel agent est enregistré

Le gateway attribue chaque événement à son jeton. Il garde aussi le nom de l'agent (`Agent(name=...)`) dans `declared_agent_id`. Sans nom, c'est celui du service.

## Contenu

Les spans transportent les prompts et les réponses en clair, sous TLS, jusqu'au gateway, qui les réduit à des hash et supprime le texte. Utilisez `https`, et placez le jeton dans l'en-tête, jamais dans l'URL. Si le contenu ne doit pas sortir du processus, définissez `OPENINFERENCE_HIDE_INPUTS=true` et `OPENINFERENCE_HIDE_OUTPUTS=true` : les appels restent enregistrés, mais leurs hash ne couvrent plus le contenu réel.

## Pannes d'Undenia

Les spans partent d'un fil d'arrière-plan. Un gateway lent, arrêté ou qui refuse le jeton ne ralentit pas l'agent et ne l'interrompt pas : des spans sont abandonnés quand la file est pleine.

## Limites

- L'application déclare ses propres appels et pourrait en omettre. Pour enregistrer ce qui est vraiment parti vers le fournisseur, faites aussi passer les appels de modèle par le gateway (`base_url` = `https://gateway.example.com/openai/v1`) et [empêchez le contournement](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Les versions de l'instrumentation antérieures à 1.0.14 enregistrent un appel de modèle en échec comme s'il avait réussi, sans réponse. Utilisez la version 1.0.14 ou plus récente.
- L'identifiant d'appel donné par le modèle n'est pas sur le span de l'outil : `call_id` est l'identifiant du span.
