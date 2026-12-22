---
title: OpenClaw
description: Enregistrer chaque appel de modèle et chaque appel d'outil de vos agents OpenClaw, avec l'option de bloquer les appels d'outils qui ne peuvent pas être enregistrés.
---

Le plugin `@undenia/openclaw` se branche sur le système de plugins d'[OpenClaw](https://github.com/openclaw/openclaw). Chaque tentative d'appel de modèle devient un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil (shell, fichiers, serveurs MCP, outils de plugins) un événement `mcp.call` et un événement `mcp.result`. Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des prompts, des réponses, des arguments et des résultats d'outils sortent d'OpenClaw.

## Installation

```bash
openclaw plugins install @undenia/openclaw
openclaw plugins enable undenia
```

OpenClaw 2026.11.1 ou plus récent, Node.js 24.16 ou plus récent. Pendant l'installation, OpenClaw vous demande d'approuver l'accès en lecture aux conversations : les hooks de modèle en ont besoin, et le plugin ne fait que hacher ce qu'il lit.

## Configuration

```json
{
  "plugins": {
    "entries": {
      "undenia": {
        "enabled": true,
        "config": { "endpoint": "https://gateway.example.com" }
      }
    }
  }
}
```

```bash
export UNDENIA_TOKEN=<jeton de la gateway>   # dans l'environnement de la Gateway OpenClaw
```

Avec le capteur local, aucun réglage n'est nécessaire : le plugin utilise par défaut le socket du capteur. Si vous chargez le plugin depuis un dossier (`plugins.load.paths`) au lieu de l'installer, ajoutez `"hooks": { "allowConversationAccess": true }` à l'entrée ; sans cela, les appels d'outils sont enregistrés, mais pas les appels de modèle.

| Réglage | Par défaut |
| --- | --- |
| `endpoint` (`unix://`, `pipe://` ou `https://`) | `UNDENIA_ENDPOINT`, sinon le capteur local |
| `token` | `UNDENIA_TOKEN` |
| `strict` | `false` (`UNDENIA_OPENCLAW_STRICT`) |
| `strictTimeoutMs` | `2000` |
| `agentId` | l'identifiant de l'agent OpenClaw, sinon celui de la session |
| `recordModelCalls`, `recordToolCalls` | `true` |

## Quel agent est enregistré

La gateway ou le capteur attribue chaque événement au processus OpenClaw ou à son jeton de gateway. Le plugin enregistre aussi l'agent OpenClaw qui a agi (`main` par défaut) dans `declared_agent_id`. Réglez `agentId` pour déclarer un nom fixe à la place.

## Ce qui sort d'OpenClaw

Des hash du prompt système, du prompt et de l'historique de chaque tentative, de la réponse, des arguments, des résultats et des messages d'erreur des outils. En clair : le fournisseur, le modèle, le nombre de tokens, la raison de fin, le nom de l'outil, le nom du serveur MCP (`openclaw:local` pour les outils intégrés), les identifiants d'exécution, de session et d'appel d'outil d'OpenClaw, les durées, et le type et le code d'une erreur. Jamais la clé de session, l'expéditeur, le canal ni un chemin du workspace.

## Mode strict

Avec `"strict": true`, le plugin déclare chaque appel d'outil avant son exécution et attend que le capteur ou la gateway accepte la déclaration. Si cela échoue ou prend plus de `strictTimeoutMs`, OpenClaw bloque l'appel d'outil et en donne la raison au modèle. Le plugin passe après les politiques d'outils des autres plugins : il est donc le dernier contrôle avant l'appel. En mode par défaut, une panne d'Undenia ne bloque ni ne ralentit jamais OpenClaw : les événements qui n'ont pas pu partir sont comptés, et ce nombre est chaîné dans les événements suivants (`connector_dropped`).

Le mode strict couvre les appels d'outils. Les appels de modèle sont enregistrés mais jamais bloqués par le plugin : pour refuser les appels de modèle qui ne peuvent pas être enregistrés, faites-les passer par `undenia-gateway`.

## Configuration la plus solide

Le plugin fait d'OpenClaw un témoin. Quelqu'un qui contrôle la machine d'OpenClaw pourrait omettre des appels. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur de modèle, signé par construction, faites pointer le fournisseur de modèle d'OpenClaw vers `undenia-gateway` (URL de la gateway en `baseUrl`, jeton de la gateway comme clé d'API). L'[exemple Docker Compose](https://github.com/undenia/undenia/tree/main/integrations/openclaw/examples/compose) fait exactement cela.

## Limites

- Une paire d'événements par tentative d'appel de modèle, pas par requête HTTP : une tentative qui appelle des outils fait plusieurs requêtes au fournisseur (`provider_calls`).
- OpenClaw émet ces hooks pour les runtimes qu'il gère (le runtime intégré, `openclaw agent exec`, les backends CLI comme `claude-cli`). Là où un runtime ne les émet pas, rien n'est enregistré : les anciennes versions d'OpenClaw n'exécutaient pas les hooks de plugins pour le runtime délégué Claude CLI, les descendants imbriqués d'un backend CLI ne remontent pas les résultats de leurs outils, et les sessions incognito n'ont pas de hooks de modèle. Placez `undenia-gateway` sur le chemin des modèles pour couvrir ces cas.
- Un `mcp.call` sans `mcp.result` signifie que l'appel a été déclaré mais ne s'est pas exécuté ou n'a pas été remonté (bloqué plus tard, approbation refusée, arrêt).
