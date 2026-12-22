---
title: Hermes Agent
description: Enregistrer chaque appel de modèle et d'outil d'un agent Hermes Agent (Nous Research), avec un plugin.
---

Le plugin `hermes-undenia` se branche sur [Hermes Agent](https://github.com/NousResearch/hermes-agent). Chaque appel de modèle de l'agent devient un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil (outil intégré, outil d'un plugin ou outil MCP) un événement `mcp.call` et un événement `mcp.result`. Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des prompts, des réponses, des arguments et des résultats d'outils sortent de Hermes.

## Installation

Hermes Agent 0.16 ou plus récent.

Avec Hermes 1.x (script d'installation, Desktop, Docker), Hermes installe lui-même les plugins :

```bash
hermes plugins install undenia/undenia/integrations/hermes/plugin --enable
```

Si vous avez installé Hermes avec pip ou uv (versions 0.16 à 0.19), installez le paquet dans le même environnement et activez le plugin :

```bash
pip install hermes-undenia
hermes plugins enable undenia
```

## Configuration

Indiquez au plugin où envoyer les événements, dans `~/.hermes/.env` :

```bash
UNDENIA_ENDPOINT=https://gateway.example.com   # ou unix:///run/undenia/sdk.sock
UNDENIA_TOKEN=<jeton de la passerelle>
```

Puis redémarrez Hermes (`hermes gateway restart` avec Hermes 1.x).

## Quel agent est enregistré

La passerelle ou le capteur attribue chaque événement au processus Hermes ou à son jeton de passerelle. Le plugin enregistre aussi l'agent dans `declared_agent_id` : le nom du profil Hermes (`hermes -p coder` est enregistré comme `coder`), et `hermes` pour le profil par défaut. Avec `UNDENIA_HERMES_AGENT_ID`, un seul nom vaut pour tous les profils.

Les outils intégrés et ceux des plugins sont déclarés avec `server: "hermes:local"` et leur toolset Hermes. Les outils MCP gardent le nom de leur serveur.

## Ce qui sort de Hermes

Seulement des hash de la requête, de la réponse, des arguments et du résultat des outils, et des libellés : fournisseur, modèle, hôte de l'URL du fournisseur, identifiants de session et de tour Hermes, nombres de tokens, horodatages, statut de l'outil, classe d'erreur et statut HTTP. Jamais le prompt système, les messages, les identifiants de conversation, les noms d'utilisateur, les clés ni les messages d'erreur.

En mode par défaut, une panne d'Undenia ne bloque ni ne ralentit jamais Hermes. Les événements qui n'ont pas pu partir sont comptés, et ce total est chaîné dans les événements suivants (`connector_dropped`).

## Mode strict

Avec `UNDENIA_HERMES_STRICT=true`, le plugin déclare chaque appel d'outil avant son exécution. Si Undenia n'accepte pas la déclaration en `UNDENIA_HERMES_STRICT_TIMEOUT` secondes (2 par défaut), Hermes bloque l'appel d'outil et en donne la raison au modèle. Les hooks de Hermes ne peuvent pas refuser un appel de modèle : le mode strict ne couvre donc que les outils. Pour les appels de modèle, utilisez la configuration ci-dessous.

## Configuration la plus solide

Le plugin fait de Hermes un témoin. Quelqu'un qui contrôle la machine de Hermes pourrait omettre des appels. Hermes fonctionne avec tout point d'accès compatible OpenAI : vous pouvez donc aussi faire passer ses appels de modèle par `undenia-gateway`, qui enregistre ce qui part vraiment chez le fournisseur, signé par construction, et refuse un appel qu'il ne peut pas enregistrer :

```yaml
# ~/.hermes/config.yaml
model:
  provider: custom
  base_url: https://gateway.example.com/openai/v1
  default: gpt-4o
  api_key: <jeton de la passerelle>
```

Gardez aussi le plugin : il ajoute les appels d'outils et le profil Hermes, que la passerelle ne voit pas.

## Limites

- Le mode strict couvre les appels d'outils. Les appels de modèle ne sont refusés qu'avec la passerelle.
- Les appels de modèle auxiliaires (titres de session, compression, vision) sont enregistrés avec Hermes 1.x, qui les signale aux plugins.
- Une commande shell lancée par l'outil terminal compte pour un seul appel d'outil. Ce que fait la commande, c'est au capteur Undenia de l'observer.
