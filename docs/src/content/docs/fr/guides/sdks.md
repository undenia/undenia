---
title: SDK
description: Déclarer ce que fait votre agent et vérifier des journaux de preuves depuis Python ou TypeScript.
sidebar:
  order: 2
---

Les SDK Python et TypeScript ont deux usages.

## Déclarer ce que fait l'agent

Le capteur voit les processus, les fichiers et les connexions réseau. Les SDK permettent au code de l'agent d'ajouter ce que lui seul sait : quel modèle il a appelé, quel outil MCP il a utilisé, quel humain a approuvé une action. Ces événements *déclarés* partent vers le capteur local (socket Unix ou named pipe) ou vers la passerelle (HTTPS), qui les chaînent et les signent. Ils sont toujours confrontés à ce que le capteur a observé, jamais crus sur parole.

Les prompts, les corps de requête et de réponse, les arguments et les résultats d'outils ne quittent jamais le processus : seul leur SHA-256 est envoyé, comme l'exige le format de preuve.

```python
from undenia import Client, trace_tool

client = Client(agent_id="support-bot")

@trace_tool(client, server="filesystem")
def read_file(path: str) -> str:
    ...
```

```ts
import { createClient, traceTool } from "@undenia/sdk/node";

const client = createClient({ agentId: "support-bot" });
const readFile = traceTool(client, { server: "filesystem" }, (args: { path: string }) => fs.readFileSync(args.path, "utf8"));
```

## Modes stricts : attendre la preuve

`emit()` (Python et TypeScript) n'attend jamais : les événements sont mis en file et envoyés en arrière-plan, l'agent n'est donc jamais ralenti. Certains connecteurs proposent à la place un mode strict, où un appel d'outil (ou de modèle) ne s'exécute qu'une fois sa preuve acceptée. Ils utilisent `send_now()` en Python et `sendNow()` en TypeScript, qui suivent le même contrat :

- la même enveloppe et le même hachage qu'`emit()`, envoyés tout de suite, hors de la file ;
- une seule tentative, sans nouvel essai silencieux ;
- un succès seulement si le capteur a accepté l'événement sur son socket ou son pipe, ou si la passerelle a répondu 2xx ;
- sinon un échec dans le délai imparti (2 secondes par défaut en TypeScript ; le délai du transport en Python), et l'appelant n'exécute pas l'action.

```python
if not client.send_now("mcp.call", {"server": "billing:local", "tool": "refund", "call_id": call_id, "args": args}):
    raise RuntimeError("bloqué : la preuve n'a pas pu être enregistrée")
```

```ts
// Rejette avec une TransportError si l'événement n'est pas accepté en 2 s.
await client.sendNow("mcp.call", { server: "billing:local", tool: "refund", call_id: callId, args }, { timeoutMs: 2000 });
```

Python renvoie `False` en cas d'échec ; TypeScript rejette la promesse. Le mode strict fait d'Undenia une dépendance des actions de l'agent : il est donc désactivé par défaut dans tous les connecteurs.

## Vérifier un export sans notre vérificateur

Les deux SDK contiennent un vérificateur complet, écrit indépendamment de celui en Rust, qui donne la même réponse sur le même export : `intact` (code de sortie 0), `incomplete` (1), `tampered` (2) ou erreur d'entrée (3). Un auditeur peut ainsi recouper une implémentation avec une autre.

```bash
pip install undenia
undenia-verify-py export.jsonl --keys keys.json

npx @undenia/sdk export.jsonl --keys keys.json   # undenia-verify-js
```

Le vérificateur TypeScript fonctionne aussi dans le navigateur : l'export est vérifié localement et n'est jamais envoyé.

Voir les README du [SDK Python](https://github.com/undenia/undenia/tree/main/sdks/python) et du [SDK TypeScript](https://github.com/undenia/undenia/tree/main/sdks/typescript) pour l'API complète.
