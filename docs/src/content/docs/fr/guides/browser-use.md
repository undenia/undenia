---
title: browser-use
description: Enregistrer chaque appel de modèle d'un agent browser-use, et chaque morceau de code qu'il exécute dans le navigateur, en envoyant ses spans OpenTelemetry à undenia-gateway.
---

[browser-use](https://github.com/browser-use/browser-use) laisse un modèle piloter un navigateur web en écrivant du Python. Il s'appuie sur Pydantic AI, qui décrit chaque appel de modèle et chaque appel d'outil par des spans OpenTelemetry. Envoyez ces spans au [récepteur OpenTelemetry](/fr/guides/otel/) d'`undenia-gateway` : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, chaque morceau de code exécuté dans le navigateur un événement `mcp.call` et un événement `mcp.result`, chaînés et signés par le gateway. Les tâches, le code, le texte des pages et les réponses sont réduits à des hash SHA-256 à leur arrivée au gateway.

Il n'y a aucun paquet Undenia à installer : quelques lignes de configuration suffisent. Testé dans un vrai navigateur avec browser-use 1.0.0 et 1.0.12, et avec la dernière version chaque semaine. Les versions 0.x ne sont pas couvertes.

## Configuration

Créez un jeton de gateway pour l'application (`undenia-gateway token --agent <id>`), puis :

```bash
pip install browser-use opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<jeton du gateway>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5
export OTEL_SERVICE_NAME=invoice-browser   # nomme l'application
```

```python
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from pydantic_ai import Agent as PydanticAgent
from pydantic_ai.models.instrumented import InstrumentationSettings

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
PydanticAgent.instrument_all(
    InstrumentationSettings(tracer_provider=provider, include_binary_content=False)
)
```

Exécutez ce code une fois, avant votre premier agent, et appelez `provider.shutdown()` avant la fin du processus : il envoie les spans encore en file. `include_binary_content=False` laisse les captures d'écran hors des spans. Un exemple complet se trouve dans [`examples/check_invoice.py`](https://github.com/undenia/undenia/blob/main/integrations/browser-use/examples/check_invoice.py).

## Ce qui est enregistré

| Action de browser-use | Événements Undenia |
| --- | --- |
| un appel de modèle | `llm.request` + `llm.response` : modèle, fournisseur, nombre de tokens, hash de la requête et de la réponse |
| un morceau de code exécuté dans le navigateur | `mcp.call` + `mcp.result`, outil `python` : hash du code et de sa sortie |
| un outil de votre application, ou `finish` | la même chose, avec le nom de l'outil |
| le juge qui relit chaque exécution | ses appels de modèle, comme les autres |
| un appel de modèle en échec | la même chose, avec le type de l'exception dans `error`, jamais son message en clair |

Le gateway attribue chaque événement à son jeton. `declared_agent_id` vaut `agent` pour l'agent du navigateur et `judge` pour le juge, ou le nom de l'application quand browser-use ne le précise pas. Donnez à chaque application son propre nom de service et son propre jeton.

## Pannes d'Undenia

Les spans partent d'un thread en arrière-plan. Un gateway lent, arrêté ou qui refuse le jeton ne ralentit pas et ne casse pas l'agent, mais les spans sont perdus.

## Limites

- L'application déclare ses propres appels et pourrait en omettre. Pour enregistrer ce qui est réellement parti chez le fournisseur, faites aussi passer les appels de modèle par le gateway (`ChatOpenAI(..., base_url="https://gateway.example.com/openai/v1")`) et [empêchez le contournement](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Les clics et les chargements de page ne sont pas enregistrés un par un : la preuve est le hash du code qui les a produits.
- Un outil qui échoue n'est pas marqué en échec : browser-use transmet l'erreur au modèle comme un résultat ordinaire.
- browser-use envoie des statistiques d'utilisation à ses auteurs. Définissez `ANONYMIZED_TELEMETRY=false` pour les désactiver.
