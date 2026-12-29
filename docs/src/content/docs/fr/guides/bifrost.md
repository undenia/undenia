---
title: Bifrost
description: Enregistrer chaque appel de modèle et chaque appel d'outil MCP qui passe par Bifrost, sous la clé virtuelle qui l'a fait, en envoyant ses spans OpenTelemetry à undenia-gateway.
---

[Bifrost](https://github.com/maximhq/bifrost) est une passerelle placée devant les fournisseurs de modèles et les serveurs MCP. Son plugin OpenTelemetry décrit chaque appel qu'il fait. Envoyez ces spans au [récepteur OpenTelemetry](/fr/guides/otel/) d'`undenia-gateway` : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, chaque appel d'outil MCP un événement `mcp.call` et un événement `mcp.result`, chaînés et signés par le gateway. Les prompts, les réponses, les arguments et les résultats d'outils sont réduits à des hash SHA-256 à leur arrivée au gateway.

Il n'y a rien à installer, et vos agents ne changent pas. Testé avec l'image officielle de Bifrost 2.0.0 et 2.10.0, et avec la dernière version chaque semaine. Il faut une version d'`undenia-gateway` postérieure à la 0.1.1.

## Configuration

Créez un jeton de gateway pour Bifrost (`undenia-gateway token --agent bifrost-prod`), et donnez deux variables à Bifrost :

```bash
export UNDENIA_OTLP_URL=https://gateway.example.com/v1/otlp/traces
export UNDENIA_AUTHORIZATION="Bearer <jeton du gateway>"
```

Ajoutez ensuite le plugin au `config.json` de Bifrost :

```json
{
  "plugins": [
    {
      "name": "otel",
      "enabled": true,
      "config": {
        "service_name": "bifrost",
        "collector_url": "env.UNDENIA_OTLP_URL",
        "trace_type": "genai_extension",
        "protocol": "http",
        "headers": { "Authorization": "env.UNDENIA_AUTHORIZATION" },
        "insecure": false,
        "plugin_span_filter": { "mode": "include", "plugins": [] }
      }
    }
  ]
}
```

Gardez `"insecure": false` : sans ce réglage, Bifrost ne vérifie pas le certificat du gateway. `plugin_span_filter` écarte les spans des plugins internes de Bifrost, qu'Undenia ne lit pas.

Deux autres réglages, sous `client` :

- `"enable_logging": true`. Sans les journaux de Bifrost, le texte des réponses en streaming manque dans ses spans, et ces réponses sont enregistrées sans hash. Ajoutez `"disable_content_logging": true` pour que le contenu n'entre pas dans la base de journaux de Bifrost.
- `"enforce_auth_on_inference": true`, avec une clé virtuelle par agent. C'est la clé qui distingue vos agents dans les preuves.

Une configuration complète se trouve dans [`examples/config.json`](https://github.com/undenia/undenia/blob/main/integrations/bifrost/examples/config.json).

## Ce qui est enregistré

| Action de Bifrost | Événements Undenia |
| --- | --- |
| un appel de modèle, en streaming ou non | `llm.request` + `llm.response` : fournisseur, modèle, nombre de tokens, hash de la requête et de la réponse |
| un appel de modèle en échec | la même chose, avec le type de l'erreur dans `error`, jamais son message en clair |
| un appel d'outil MCP | `mcp.call` + `mcp.result` : outil, serveur MCP, hash des arguments et du résultat |
| un outil qui échoue | la même chose, avec `error: tool_failed` |

Le gateway attribue chaque événement au jeton de Bifrost. L'identifiant et le nom de la clé virtuelle sont conservés dans `declared_agent_id` et `declared_agent_name`, jamais sa valeur. Un appel fait sans clé virtuelle porte le nom `bifrost`.

## Pannes d'Undenia

Les spans partent après la réponse. Un gateway arrêté ou qui refuse le jeton ne ralentit pas et ne casse pas les appels, mais les spans sont perdus.

## Limites

- Bifrost déclare ses propres appels. Pour enregistrer ce qui est réellement parti chez le fournisseur, réglez aussi le `network_config.base_url` du fournisseur sur `https://gateway.example.com/openai`, avec le jeton du gateway comme clé, et [empêchez le contournement](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Une requête refusée par Bifrost, par exemple avec une clé virtuelle inconnue, n'enregistre rien : aucun modèle n'a été appelé.
- Avant Bifrost 2.2, le nom du serveur MCP et l'échec d'un outil ne sont pas enregistrés.
