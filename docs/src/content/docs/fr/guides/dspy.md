---
title: DSPy
description: Enregistrer chaque appel de modèle de langage et chaque appel d'outil des programmes DSPy, avec une ligne au démarrage.
---

Le connecteur DSPy (`dspy-undenia`) est un callback pour [DSPy](https://dspy.ai), le framework qui écrit les prompts à partir de modules et de signatures. Activé une fois au démarrage de votre application, il voit chaque appel à un modèle de langage et chaque appel d'outil de chaque programme. Chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil un `mcp.call` et un `mcp.result`. Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des prompts, des réponses, des arguments et des résultats d'outils sortent de votre application.

## Installation

```bash
pip install dspy-undenia      # Python 3.11+, dspy 3.0+
```

## Configuration

```python
import dspy
import dspy_undenia

dspy_undenia.enable()
dspy.configure(lm=dspy.LM("openai/gpt-5-mini"))
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # ou unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<jeton du gateway>
```

Dans un script court, appelez `dspy_undenia.disable()` à la fin : il envoie les événements encore dans la file.

`enable()` conserve vos autres callbacks. Avec DSPy 3.4 et antérieur, appelez-le après tout `dspy.configure(callbacks=[...])`, qui remplace la liste.

Si le connecteur LiteLLM est actif dans le même processus, utilisez `enable(models=False)` : DSPy 3.4 et antérieur passe par LiteLLM, et chaque appel de modèle serait enregistré deux fois.

## Ce qui est enregistré

| Dans DSPy | Dans Undenia |
| --- | --- |
| Un appel à un modèle de langage | `llm.request` + `llm.response` : modèle, fournisseur, nombre de tokens, raison de fin, hash de la requête et de la réponse |
| Une réponse prise dans le cache de DSPy | la même chose, avec `cached: true` et aucun token |
| Un appel de modèle en échec | `llm.response` avec `status: error` et la classe de l'exception, jamais le message |
| Un appel d'outil, par `dspy.ReAct`, par votre code ou depuis un interpréteur DSPy | `mcp.call` + `mcp.result` sur le serveur `dspy:local`, avec les hash des arguments et du résultat |
| Un appel d'outil en échec | `mcp.result` avec `status: error` |

## Quel agent est enregistré

Le gateway ou le capteur attribue chaque événement à votre application ou à son jeton de gateway. Le connecteur ajoute un nom dans `declared_agent_id` : la classe du module le plus externe (`TravelDesk`, `ReAct`), sinon `dspy`. `UNDENIA_DSPY_AGENT_ID` fixe un seul nom pour tous les programmes.

## Pannes d'Undenia

Une panne d'Undenia ne bloque jamais un programme. Les événements passent par une file bornée et sont envoyés en arrière-plan. Les événements qui n'ont pas pu être envoyés sont comptés, et ce nombre est chaîné dans les événements suivants (`connector_dropped`).

## Limites

- Il n'y a pas de mode strict : DSPy ignore les erreurs d'un callback, le connecteur ne peut donc pas arrêter un appel. Quand un appel de modèle ne doit pas avoir lieu sans preuve, faites-le passer par `undenia-gateway` avec `api_base`.
- Avec `disable_history=True`, le nombre de tokens et le modèle exact peuvent manquer.
- DSPy ne garde pas l'adresse des outils d'un serveur MCP : ils sont enregistrés sur le serveur `mcp:unknown`.
- Les composants de recherche et d'embedding ne sont pas enregistrés.
