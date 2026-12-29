---
title: Flowise
description: Enregistrer chaque appel de modèle et chaque appel d'outil MCP de vos chatflows et agentflows Flowise en les faisant passer par undenia-gateway.
---

[Flowise](https://github.com/FlowiseAI/Flowise) est un outil visuel de création d'agents que vous hébergez vous-même. Faites passer ses appels de modèle et ses serveurs MCP par [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, chaque appel d'outil MCP un événement `mcp.call` et un événement `mcp.result`, observés, chaînés et signés par le gateway. Seuls des hash du contenu sont conservés.

Il n'y a rien à installer dans Flowise. Testé avec l'image officielle 3.1.0 et 3.1.4, et avec la dernière version chaque semaine.

:::note
L'image officielle 3.1.4 s'arrête au démarrage avec sa base SQLite par défaut (`this.db.exec is not a function`). Nos tests utilisent PostgreSQL (`DATABASE_TYPE=postgres`), qui fonctionne.
:::

## Environnement

Le gateway a besoin de vos fournisseurs comme upstreams (`openai`, `anthropic`) et de vos serveurs MCP sous `mcp.servers`. Créez un jeton pour l'installation Flowise :

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent flowise-prod --name "Flowise"
```

Ajoutez ces variables à Flowise ([`flowise.env`](https://github.com/undenia/undenia/blob/main/integrations/flowise/config/flowise.env)) et redémarrez-le :

```bash
UNDENIA_GATEWAY_TOKEN=<jeton du gateway>
OPENAI_BASE_URL=https://gateway.example.com/openai/v1
ANTHROPIC_BASE_URL=https://gateway.example.com/anthropic
```

Les modèles OpenAI et Anthropic passent alors par le gateway, dans tous les flows.

## Modèles

1. Dans **Credentials**, créez un identifiant OpenAI ou Anthropic dont la clé est le **jeton du gateway**. Vos clés de fournisseur restent sur le gateway.
2. Utilisez cet identifiant dans le nœud du modèle de vos flows.
3. Si un nœud OpenAI a un **Base Path**, réglez-le sur `https://gateway.example.com/openai/v1` : il l'emporte sur la variable. Pour un autre fournisseur compatible OpenAI, utilisez l'adresse de son upstream.

## Outils MCP

1. Dans **Variables**, créez `UNDENIA_GATEWAY_TOKEN` avec le type **Runtime** : Flowise la lit dans son environnement.
2. Dans un nœud **Custom MCP**, utilisez cette configuration ([`mcp.json`](https://github.com/undenia/undenia/blob/main/integrations/flowise/config/mcp.json)), avec le nom de votre serveur :

```json
{
  "url": "https://gateway.example.com/mcp/records",
  "headers": { "Authorization": "Bearer {{$vars.UNDENIA_GATEWAY_TOKEN}}" }
}
```

3. Actualisez les actions disponibles et choisissez vos outils.

Flowise refuse les serveurs MCP sur des adresses privées. Si votre gateway en a une, désactivez ce contrôle et listez les plages qui doivent rester refusées. Pour un gateway dans `10.0.0.0/8` :

```bash
HTTP_SECURITY_CHECK=false
HTTP_DENY_LIST=127.0.0.0/8,169.254.0.0/16,172.16.0.0/12,192.168.0.0/16,::1,fc00::/7,fe80::/10,localhost
```

## Ce qui est enregistré

| Flowise fait | Événements Undenia |
| --- | --- |
| un appel de modèle | `llm.request` + `llm.response` : modèle, statut, nombre de tokens, hash de la requête et de la réponse |
| un appel que le fournisseur refuse | la même chose, avec son statut HTTP, à chaque nouvel essai de Flowise |
| un appel d'outil MCP | `mcp.call` + `mcp.result` : serveur, outil, issue, hash des arguments et du résultat |

Les événements sont attribués à l'agent du jeton. Pour distinguer deux flows, donnez à chacun son propre identifiant, avec son propre jeton.

## Pannes du gateway

Si le gateway est arrêté ou refuse le jeton, le flow ne répond pas : aucun appel ne peut avoir lieu sans être enregistré.

## Limites

- Flowise se reconnecte au serveur MCP à chaque appel d'outil, ce qui demande plusieurs requêtes. Si le gateway répond 429, augmentez `limits.requests_per_minute` et `limits.burst` dans sa configuration.
- Les outils propres à Flowise, comme sa calculatrice, ses fonctions personnalisées et son nœud HTTP, ne passent pas par le gateway et ne sont pas enregistrés.
- La personne qui modifie les flows peut utiliser un autre identifiant ou une autre adresse. Gardez les clés de fournisseur uniquement sur le gateway et bloquez l'accès direct aux fournisseurs, comme décrit dans [Empêcher le contournement](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Flowise conserve les conversations en clair dans sa propre base de données. Undenia n'y change rien.
