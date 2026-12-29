---
title: ContextForge
description: Enregistrer chaque appel d'outil qui passe par la passerelle MCP ContextForge, avec un seul plugin dans sa configuration.
---

Le connecteur ContextForge est un plugin pour [ContextForge](https://github.com/IBM/mcp-context-forge), la passerelle MCP open source d'IBM (`contextforge-undenia`). Ajouté une fois à la configuration de la passerelle, il voit chaque appel d'outil de chaque agent : les outils des serveurs MCP fédérés, et les services REST, gRPC et A2A exposés comme outils. Chaque appel devient un événement `mcp.call` et un événement `mcp.result`. Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des arguments et des résultats sortent de ContextForge.

## Installation

Dans l'environnement Python qui exécute ContextForge :

```bash
pip install contextforge-undenia      # Python 3.12 ou 3.13, ContextForge 1.0.7+ (1.x)
```

## Configuration

Ajoutez le plugin à `plugins/config.yaml` :

```yaml
plugins:
  - name: Undenia
    kind: contextforge_undenia.UndeniaPlugin
    hooks: [tool_pre_invoke, tool_post_invoke]
    mode: sequential
    priority: 1000
```

```bash
export PLUGINS_ENABLED=true
export PLUGINS_CONFIG_FILE=plugins/config.yaml
export UNDENIA_ENDPOINT=https://gateway.example.com   # ou unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<jeton du gateway>
```

Donnez au plugin le numéro de `priority` le plus élevé, pour qu'il s'exécute en dernier. Ce qui est enregistré est alors ce qui est réellement envoyé à l'outil, après les modifications des autres plugins. Un appel qu'un autre plugin refuse avant lui n'a pas lieu et n'est pas enregistré.

## Ce qui est enregistré

| Dans ContextForge | Dans Undenia |
| --- | --- |
| Un outil d'un serveur MCP fédéré | `mcp.call` + `mcp.result` sur le serveur `mcp:<hôte>` : le nom d'origine de l'outil, son nom dans ContextForge, les hash des arguments et du résultat, la durée |
| Un outil REST, gRPC ou A2A | la même chose, sur le serveur `contextforge:local` |
| Un appel en échec, un délai dépassé | `mcp.result` avec `status: error` et le code HTTP s'il y en a un, jamais le message |

Chaque événement porte aussi le SHA-256 de l'utilisateur et de l'identifiant de corrélation. Les valeurs elles-mêmes ne sortent jamais : ContextForge identifie les utilisateurs par leur adresse e-mail.

## Quel agent est enregistré

Le gateway ou le capteur attribue chaque événement au processus ContextForge ou à son jeton de gateway. Le connecteur enregistre un seul identifiant d'agent pour toute la passerelle dans `declared_agent_id` : `contextforge`, ou la valeur de `UNDENIA_CONTEXTFORGE_AGENT_ID`. Le hash de l'utilisateur distingue les appelants.

## Pannes d'Undenia

Une panne d'Undenia ne bloque ni ne ralentit jamais un appel d'outil. Les événements passent par une file bornée et sont envoyés en arrière-plan. Les événements qui n'ont pas pu être envoyés sont comptés, et ce nombre est chaîné dans les événements suivants (`connector_dropped`).

## Mode strict

Quand un appel ne doit pas avoir lieu sans preuve, activez le mode strict dans l'entrée du plugin, et demandez à ContextForge de s'arrêter si le plugin ne peut pas être chargé :

```yaml
    config:
      strict: true
      strict_timeout: 2   # secondes
```

```bash
export PLUGINS_FAIL_ON_PLUGIN_ERROR=true
```

Chaque appel est alors déclaré avant de s'exécuter. Si Undenia n'accepte pas la déclaration à temps, ContextForge refuse l'appel avec le code `UNDENIA_NOT_RECORDED` et l'outil n'est jamais atteint. Sans `PLUGINS_FAIL_ON_PLUGIN_ERROR`, ContextForge démarre sans un plugin qu'il ne peut pas charger, et les appels passent sans être enregistrés.

## Limites

- Les prompts et les ressources lus à travers ContextForge ne sont pas enregistrés, seulement les appels d'outils.
- Les appels qui atteignent un serveur sans passer par ContextForge ne sont pas vus.
- Ne donnez pas l'étiquette `preview_safe` au plugin : les essais à blanc seraient enregistrés comme des appels.
