---
title: OpenCode
description: Enregistrer chaque appel d'outil de l'agent de code OpenCode, et ses appels de modèle via undenia-gateway.
---

Le plugin `opencode-undenia` se branche sur [OpenCode](https://github.com/anomalyco/opencode). Chaque appel d'outil (commande shell, lecture ou modification de fichier, outil MCP, sous-agent) devient un événement `mcp.call` avant de s'exécuter, puis un événement `mcp.result` après. Chaque demande d'autorisation devient un événement `approval.requested` et un événement `approval.decided`. Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des arguments et des sorties d'outils sortent d'OpenCode.

## Installation

```jsonc
// opencode.json
{
  "$schema": "https://opencode.ai/config.json",
  "plugin": ["opencode-undenia"]
}
```

OpenCode installe le plugin depuis npm au démarrage. OpenCode 1.15 ou plus récent.

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # ou unix:///run/undenia/sdk.sock (par défaut)
export UNDENIA_TOKEN=<jeton de la passerelle>
opencode
```

Le jeton est lu uniquement dans l'environnement : le plugin le refuse dans `opencode.json`, un fichier souvent versionné.

## Appels de modèle

Le plugin voit les appels d'outils, pas ce qu'OpenCode envoie au fournisseur du modèle. Pour enregistrer aussi les appels de modèle, faites pointer le fournisseur d'OpenCode vers `undenia-gateway`, avec le jeton de la passerelle comme clé d'API. La passerelle enregistre chaque appel, signé avec sa propre clé, et la clé du fournisseur n'arrive jamais sur le poste.

```json
{
  "provider": {
    "openai": {
      "options": {
        "baseURL": "https://gateway.example.com/openai/v1",
        "apiKey": "{env:UNDENIA_TOKEN}"
      }
    }
  },
  "plugin": ["opencode-undenia"]
}
```

## Quel agent est enregistré

La passerelle ou le capteur attribue chaque événement au processus OpenCode ou à son jeton de passerelle. Le plugin enregistre aussi l'agent OpenCode à l'origine de l'appel (`build`, `plan`, ou un sous-agent comme `general`) dans `declared_agent_id` (`opencode/build`), avec l'identifiant de session, et la session parente pour les sous-agents. `agentId` (ou `UNDENIA_OPENCODE_AGENT`) change le préfixe `opencode`.

## Mode strict

Avec `"strict": true` (ou `UNDENIA_OPENCODE_STRICT=true`), le plugin envoie chaque `mcp.call` avant que l'outil s'exécute et attend qu'Undenia l'accepte. Si Undenia ne l'accepte pas dans les `strictTimeout` secondes (2 par défaut), OpenCode signale l'appel d'outil comme échoué et l'outil ne s'exécute pas. En mode par défaut, une panne d'Undenia ne bloque ni ne ralentit jamais OpenCode. Les événements qui n'ont pas pu partir sont comptés, et ce compte est chaîné dans les événements suivants (`connector_dropped`).

```json
{ "plugin": [["opencode-undenia", { "strict": true, "strictTimeout": 2 }]] }
```

## Ce qui sort d'OpenCode

Le nom de l'outil, le nom du serveur MCP, l'identifiant de l'appel, l'identifiant de session, le nom de l'agent, le code de sortie du shell, et des hash SHA-256 des arguments et de la sortie. Jamais la commande, le contenu des fichiers, la sortie, un message d'erreur, un prompt ou une réponse.

## Installation la plus solide

Le plugin fait d'OpenCode un témoin : quelqu'un qui contrôle la machine pourrait le désactiver. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur du modèle, signé par construction, faites passer le fournisseur d'OpenCode par `undenia-gateway` comme ci-dessus, et faites tourner le capteur local, qui observe lui-même les processus et les fichiers.

## Limites

- Les appels de modèle ne sont enregistrés que par la passerelle. Le plugin ne déclare pas d'événements `llm.*` : les hooks d'OpenCode n'exposent ni la requête ni la réponse.
- Le mode strict bloque les appels d'outils, pas les appels de modèle.
- Avec `opencode run` (mode non interactif), OpenCode refuse lui-même les demandes d'autorisation. La décision est enregistrée avec l'`approver` configuré (`local-user` par défaut).
