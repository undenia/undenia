---
title: Haystack
description: Enregistrer chaque appel de modèle et chaque appel d'outil des pipelines et agents Haystack, avec une ligne au démarrage.
---

Le connecteur Haystack (`undenia-haystack`) se branche sur le traçage de [Haystack](https://haystack.deepset.ai), le framework de deepset pour les pipelines de recherche documentaire et les agents. Activé une fois au démarrage de votre application, il voit chaque exécution de générateur et chaque appel d'outil de chaque pipeline et de chaque agent. Chaque exécution de générateur devient un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil un `mcp.call` et un `mcp.result`. Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des messages, des réponses, des arguments et des résultats d'outils sortent de votre application.

## Installation

```bash
pip install undenia-haystack      # Python 3.11+, haystack-ai 2.30+ (2.x et 3.x)
```

## Configuration

```python
import undenia_haystack
from haystack import Pipeline

tracer = undenia_haystack.enable()

pipeline = Pipeline(metadata={"name": "travel-desk"})
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # ou unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<jeton du gateway>
```

Dans un script court, appelez `tracer.close()` à la fin : il envoie les événements encore dans la file.

Haystack n'a qu'un traceur à la fois. Si vous en utilisez déjà un (OpenTelemetry, Datadog, Langfuse), configurez-le d'abord, puis appelez `enable()` : le connecteur le conserve et lui transmet chaque span.

## Ce qui est enregistré

| Dans Haystack | Dans Undenia |
| --- | --- |
| Une exécution de générateur, dans un pipeline ou un agent | `llm.request` + `llm.response` : modèle, fournisseur quand il est connu, nombre de tokens, raison de fin, hash de la requête et de la réponse |
| Un appel de modèle en échec | `llm.response` avec `status: error` et la classe de l'exception, jamais le message |
| Un appel d'outil d'un agent ou d'un `ToolInvoker` | `mcp.call` + `mcp.result` sur le serveur `haystack:local`, avec les hash des arguments et du résultat |
| Un outil d'un serveur MCP (`mcp-haystack`) | la même chose, sur le serveur `mcp:<hôte>` ou `mcp:stdio:<commande>` |
| Un appel d'outil en échec | `mcp.result` avec `status: error` |
| La confirmation d'un appel d'outil par une personne (Haystack 3.1+) | `approval.decided` : approuvé ou refusé, et si la personne a modifié les arguments |

`HAYSTACK_CONTENT_TRACING_ENABLED` n'est pas nécessaire. Laissez cette variable désactivée : elle envoie le contenu en clair aux autres traceurs.

## Quel agent est enregistré

Le gateway ou le capteur attribue chaque événement à votre application ou à son jeton de gateway. Le connecteur ajoute un nom dans `declared_agent_id` : celui des métadonnées du pipeline (`Pipeline(metadata={"name": "travel-desk"})`), sinon le nom du composant qui a fait l'appel, sinon `haystack`. `UNDENIA_HAYSTACK_DEFAULT_AGENT` change cette dernière valeur.

## Pannes d'Undenia

Une panne d'Undenia ne bloque jamais un pipeline. Les événements passent par une file bornée et sont envoyés en arrière-plan. Les événements qui n'ont pas pu être envoyés sont comptés, et ce nombre est chaîné dans les événements suivants (`connector_dropped`).

## Mode strict

Quand un appel ne doit pas avoir lieu sans preuve, activez le mode strict :

```python
undenia_haystack.enable(strict=True)      # ou UNDENIA_HAYSTACK_STRICT=true
```

Chaque appel de modèle et chaque appel d'outil est alors déclaré avant de s'exécuter. Si Undenia n'accepte pas la déclaration, `UndeniaStrictModeError` est levée et l'appel n'a pas lieu. La déclaration attend au plus deux secondes (`timeout`) ; une application asynchrone attend avec elle.

## Limites

- Seul ce que Haystack trace est vu. Un générateur ou un outil que votre propre code appelle directement n'est pas enregistré, ni les composants de recherche et d'embedding.
- Le nom du modèle arrive avec la réponse : un appel en échec est enregistré avec `model: unknown`. Dans un agent de Haystack 3.x, le fournisseur est inconnu aussi.
- Une stratégie de confirmation qui ne demande jamais rien (`NeverAskPolicy`) approuve aussi : l'événement nomme la stratégie, et Haystack ne dit pas si une personne a été interrogée.
