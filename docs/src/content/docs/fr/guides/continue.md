---
title: Continue
description: Enregistrer chaque appel de modèle et chaque appel d'outil MCP de Continue en les faisant passer par undenia-gateway, avec un fichier de configuration.
---

[Continue](https://continue.dev) est un assistant de programmation pour VS Code, JetBrains et le terminal. Faites passer ses appels de modèle et ses serveurs MCP par [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, chaque appel d'outil MCP un événement `mcp.call` et un événement `mcp.result`, observés, chaînés et signés par le gateway. Seuls les hash des contenus sont conservés.

:::caution
Les auteurs de Continue ne le maintiennent plus : son dépôt est en lecture seule et personne ne corrige ses problèmes de sécurité. Cette configuration fonctionne avec les dernières versions. Pour un nouveau projet, choisissez un autre assistant.
:::

Il n'y a rien à installer dans Continue. Testé avec sa ligne de commande (`cn`) 1.5.40 et 1.5.47. Les extensions lisent le même fichier de configuration, mais ne font pas partie de nos tests.

## Configuration

Le gateway a besoin d'un upstream nommé `openai`, qui détient la clé de votre fournisseur, et de vos serveurs MCP sous `mcp.servers`. Créez un jeton par personne ou par machine :

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent continue-alice --name "Continue (alice)"
```

Copiez [`config.yaml`](https://github.com/undenia/undenia/blob/main/integrations/continue/config/config.yaml) vers `~/.continue/config.yaml`, puis indiquez l'adresse de votre gateway et les noms de vos modèles et serveurs :

```yaml
models:
  - name: GPT-4.1 (recorded)
    provider: openai
    model: gpt-4.1
    apiBase: https://gateway.example.com/openai/v1
    apiKey: ${{ secrets.UNDENIA_GATEWAY_TOKEN }}
    roles: [chat, edit, apply]

mcpServers:
  - name: records
    type: streamable-http
    url: https://gateway.example.com/mcp/records
    requestOptions:
      headers:
        Authorization: Bearer ${{ secrets.UNDENIA_GATEWAY_TOKEN }}
```

Placez le jeton du gateway dans l'environnement, ou dans `~/.continue/.env` :

```bash
export UNDENIA_GATEWAY_TOKEN=<jeton du gateway>
cn
```

Donnez son propre `apiBase` à **chaque** modèle : sans lui, Continue appelle directement le fournisseur. Pour un serveur MCP local (stdio), `undenia-gateway mcp-config --client continue` affiche l'entrée à ajouter : voir [Clients MCP](/fr/guides/mcp-clients/).

## Ce qui est enregistré

| Action de Continue | Événements Undenia |
| --- | --- |
| un appel de modèle | `llm.request` + `llm.response` : modèle, statut, nombre de tokens, hash de la requête et de la réponse |
| un appel refusé par le fournisseur | la même chose, avec son statut HTTP |
| un appel d'outil MCP | `mcp.call` + `mcp.result` : serveur, outil, issue, hash des arguments et du résultat |
| un outil intégré (fichiers, terminal) | rien côté gateway : le [capteur Undenia](/fr/getting-started/installation/) enregistre les processus et les fichiers sur la machine |

Les événements sont attribués à l'agent du jeton de gateway.

## Pannes du gateway

Si le gateway est arrêté ou refuse le jeton, Continue affiche une erreur : aucun appel ne peut avoir lieu sans être enregistré.

## Empêcher le contournement

La personne qui utilise Continue peut changer sa configuration. Gardez les clés des fournisseurs sur le gateway uniquement et bloquez l'accès direct aux fournisseurs, comme décrit dans [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).

## Limites

- Continue conserve ses sessions en clair dans `~/.continue/sessions`. Undenia n'y change rien.
