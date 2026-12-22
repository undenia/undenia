---
title: CrewAI
description: Enregistrer chaque appel de modèle et chaque utilisation d'outil de chaque agent d'une équipe CrewAI.
---

Le connecteur `crewai-undenia` écoute le bus d'événements de [CrewAI](https://github.com/crewAIInc/crewAI). Chaque appel de modèle d'un agent devient un événement `llm.request` et un événement `llm.response`, et chaque utilisation d'outil (outil local ou outil MCP) un événement `mcp.call` et un événement `mcp.result`. Les événements sont déclarés au nom de l'agent `<nom de l'équipe>/<rôle de l'agent>` et partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des messages, des réponses, des arguments et des résultats d'outils sortent du processus CrewAI.

## Installation

```bash
pip install crewai-undenia
```

Python 3.11 à 3.13, CrewAI 1.10 ou plus récent.

## Activation

Ajoutez un import avant de lancer vos équipes :

```python
import crewai_undenia.listener  # noqa: F401

from crewai import Agent, Crew, Task

crew = Crew(name="facturation", agents=[...], tasks=[...])
crew.kickoff()
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # ou unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<jeton de la passerelle>
python mon_equipe.py
```

Pour le configurer dans le code, créez un seul écouteur : `from crewai_undenia import UndeniaListener`, puis `listener = UndeniaListener(default_agent_id="mon-app")`. Un seul par processus : chaque écouteur enregistre tous les appels.

## Quel agent est enregistré

La passerelle ou le capteur attribue chaque événement au processus CrewAI ou à son jeton de passerelle. Le connecteur enregistre en plus l'agent de l'équipe dans `declared_agent_id` : `facturation/Researcher` pour l'agent dont le rôle est `Researcher` dans l'équipe nommée `facturation`. Donnez un `name` à vos équipes : par défaut, CrewAI les appelle `crew`. Un agent lancé hors d'une équipe est enregistré comme `crewai/<rôle>` (`UNDENIA_CREWAI_DEFAULT_AGENT` change le préfixe). La tâche est enregistrée par son `name` uniquement, jamais par sa description.

## Ce qui sort du processus

Uniquement des hash des messages, des réponses, des définitions d'outils, des arguments et résultats d'outils et des messages d'erreur. En clair : le fournisseur, le modèle, l'identifiant d'appel de CrewAI, le nombre de jetons, le nom de l'outil, le serveur MCP (hôte de son URL, ou la commande et son premier argument), la classe d'erreur et le statut HTTP, l'hôte de l'API du modèle, les heures de début et de fin, et les noms de l'équipe, du rôle et de la tâche.

Une panne d'Undenia ne bloque ni ne ralentit jamais une équipe. Les événements passent par une file bornée, envoyée par un fil d'exécution en arrière-plan. Les événements qui n'ont pas pu partir sont comptés, et ce total est chaîné dans les événements suivants (`connector_dropped`).

## Avec undenia-litellm

CrewAI fait passer certains appels de modèle par LiteLLM. Si le logger `undenia-litellm` est actif dans le même processus, ces appels seraient enregistrés deux fois. Par défaut (`UNDENIA_CREWAI_LLM_EVENTS=auto`), le connecteur les laisse à `undenia-litellm` et enregistre quand même les utilisations d'outils. Mettez `always` pour enregistrer chaque appel de modèle avec l'agent de l'équipe, ou `never` pour n'enregistrer que les outils. CrewAI remplace `litellm.callbacks` avant chaque appel : inscrivez le logger LiteLLM dans `litellm.success_callback` et `litellm.failure_callback` si vous voulez qu'il reste.

## Mode strict

Par défaut, une panne d'Undenia ne bloque ni ne ralentit jamais vos équipes. Avec `UNDENIA_CREWAI_STRICT=true`, un appel de modèle ou une utilisation d'outil qu'Undenia ne peut pas enregistrer est refusé au lieu de s'exécuter sans preuve. Avant chaque appel, le connecteur déclare la requête à Undenia et attend qu'elle soit acceptée, au plus `UNDENIA_CREWAI_STRICT_TIMEOUT` secondes (2 par défaut). Si Undenia ne l'accepte pas, un appel de modèle échoue avec l'erreur `LLMCallBlockedError` de CrewAI et n'atteint jamais le fournisseur, et un outil n'est pas exécuté (l'agent est informé qu'il a été bloqué). Chaque appel reste enregistré une seule fois : la requête avant l'appel, la réponse à la fin. Le mode strict ne s'applique pas aux appels de modèle laissés à `undenia-litellm`.

## Configuration la plus solide

Le connecteur fait de CrewAI un témoin. Quelqu'un qui contrôle la machine CrewAI pourrait omettre des appels. Pour enregistrer aussi ce qui est vraiment parti chez le fournisseur, signé par construction, faites pointer les modèles des équipes vers `undenia-gateway` (`LLM(base_url="https://gateway.example.com/openai/v1", api_key=<jeton de la passerelle>)`). La passerelle enregistre le trafic vers les modèles, et le connecteur ajoute quel agent de l'équipe l'a demandé, ainsi que les utilisations d'outils, que la passerelle ne voit jamais.

## Limites

- Le mode strict ne contrôle pas les appels de modèle laissés à `undenia-litellm` ; créez le listener avant que l'équipe ne démarre.
- Les deux événements d'un appel partent à la fin de l'appel ; un appel encore en cours quand le processus est tué n'est pas enregistré.
- Le connecteur ne connaît que ce que rapportent les événements de CrewAI. Un outil exécuté hors de la mécanique d'outils de CrewAI n'est pas enregistré.
