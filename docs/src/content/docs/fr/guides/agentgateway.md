---
title: agentgateway
description: Enregistrer les appels de modèle et d'outils MCP qui passent par agentgateway, à partir de ses spans OpenTelemetry ou en le plaçant devant undenia-gateway.
---

[agentgateway](https://agentgateway.dev) (Linux Foundation) est un proxy pour le trafic MCP, A2A et vers les modèles. Beaucoup d'équipes y appliquent leurs règles aux agents : authentification, autorisation des outils MCP, limites de débit, garde-fous. Undenia y ajoute la preuve : un registre signé et chaîné des appels qui l'ont traversé, dont le contenu est réduit à des empreintes SHA-256. Deux configurations, de quelques lignes chacune :

| | OpenTelemetry (par défaut) | Chaîne |
| --- | --- | --- |
| Principe | agentgateway envoie ses spans de requêtes au récepteur OpenTelemetry d'[`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) | agentgateway transmet le trafic MCP et vers les modèles à `undenia-gateway`, qui le relaie aux fournisseurs et aux serveurs MCP |
| Événements | déclarés, attribués au jeton de passerelle d'agentgateway, avec le nom de l'agent authentifié par agentgateway | observés et signés par la passerelle, attribués au jeton de la route |
| Empreintes du contenu | appels de modèle seulement, avec la variante « contenu » (voir Limites) | tous les corps de requête et de réponse |
| Undenia indisponible | agentgateway continue de servir ; les appels faits entre-temps ne sont pas enregistrés | les appels sont refusés (échec fermé) |
| Politique et approbations Undenia sur les outils MCP | non | oui |

Testé avec agentgateway officiel 1.4.1 (plus ancienne version prise en charge), 1.8.1 et la dernière version, chaque semaine, avec le binaire publié, l'image officielle et l'exemple Docker Compose.

## Configuration OpenTelemetry

Créez un jeton de passerelle pour agentgateway (un par déploiement) :

```bash
undenia-gateway token --config gateway.yaml --agent agentgateway-prod --ttl 86400
```

Ajoutez [`undenia-tracing.yaml`](https://github.com/undenia/undenia/blob/main/integrations/agentgateway/config/undenia-tracing.yaml) à votre configuration agentgateway (agentgateway lit un seul fichier) :

```yaml
frontendPolicies:
  tracing:
    host: $UNDENIA_OTLP_HOST
    protocol: http
    path: /v1/otlp/traces
    randomSampling: true          # une preuve ne s'échantillonne pas
    filter: has(llm.provider) || mcp.methodName == "tools/call"
    attributes:
      gen_ai.agent.id: coalesce(apiKey.agent, jwt.sub, basicAuth.username, source.spiffeId)
    policies:
      backendAuth:
        key: $UNDENIA_TOKEN       # Authorization: Bearer, sur les exports seulement
      # backendTLS: {}            # undenia-gateway derrière https
```

```bash
export UNDENIA_OTLP_HOST=undenia-gateway.internal:8787
export UNDENIA_TOKEN=<jeton de passerelle>
agentgateway -f config.yaml
```

agentgateway remplace les variables au chargement du fichier et refuse de démarrer s'il en manque une. Le filtre n'exporte que les appels de modèle et les appels d'outils MCP, les deux types de requête que le récepteur enregistre. `gen_ai.agent.id` nomme l'agent appelant tel qu'agentgateway l'a authentifié : le champ `agent` des métadonnées de sa clé d'API, le sujet de son JWT, son utilisateur Basic Auth ou son identifiant SPIFFE. Un exemple complet, avec un serveur MCP, un agent A2A, OpenAI et des clés d'API qui nomment les agents, se trouve dans [`examples/otel/config.yaml`](https://github.com/undenia/undenia/blob/main/integrations/agentgateway/examples/otel/config.yaml).

agentgateway n'a qu'un exportateur de traces. Si vous envoyez déjà ses traces vers votre propre outil, envoyez-les plutôt à un [OpenTelemetry Collector](/fr/guides/otel-collector/) et ajoutez-y le pipeline Undenia.

### Empreintes du contenu

Le bloc ci-dessus n'envoie aucun contenu. [`undenia-tracing-content.yaml`](https://github.com/undenia/undenia/blob/main/integrations/agentgateway/config/undenia-tracing-content.yaml) ajoute quatre attributs, évalués par agentgateway à la fin de chaque requête, pour que le récepteur enregistre l'empreinte SHA-256 du prompt et de la réponse des appels de modèle (`body_sha256`) ainsi que des arguments et résultats d'outils (`args_sha256`, `result_sha256`) :

```yaml
      gen_ai.input.messages: toJson(llm.prompt)
      gen_ai.output.messages: toJson(llm.completion)
      gen_ai.tool.call.arguments: toJson(mcp.tool.arguments)
      gen_ai.tool.call.result: toJson(mcp.tool.result)
```

Le contenu circule alors en clair jusqu'à `undenia-gateway`, qui le réduit à son empreinte dès réception et ne le stocke ni ne le journalise jamais. Depuis agentgateway 1.5, les appels d'outils restent enregistrés sans ces empreintes (voir Limites).

## Configuration en chaîne

agentgateway garde le routage, l'authentification et ses propres règles ; `undenia-gateway`, derrière lui, enregistre chaque appel, applique sa politique MCP et ses approbations, et détient les clés des fournisseurs et les identifiants des serveurs MCP. Déclarez les serveurs MCP et les fournisseurs sur la passerelle (`mcp.servers`, `upstreams`), créez un jeton de passerelle par route agentgateway et dirigez les routes vers la passerelle ([`examples/chain/config.yaml`](https://github.com/undenia/undenia/blob/main/integrations/agentgateway/examples/chain/config.yaml)) :

```yaml
binds:
- port: 3000
  listeners:
  - routes:
    - name: billing-mcp
      matches:
      - path:
          pathPrefix: /mcp
      backends:
      - mcp:
          targets:
          - name: billing
            mcp:
              host: $UNDENIA_GATEWAY_URL/mcp/billing   # l'entrée mcp.servers de la passerelle
            policies:
              backendAuth:
                key: $UNDENIA_TOKEN_MCP
    - name: models
      backends:
      - ai:
          name: openai
          provider:
            openAI: {}
          hostOverride: $UNDENIA_GATEWAY_HOST          # hôte:port d'undenia-gateway
          pathPrefix: /openai/v1                       # l'upstream « openai » de la passerelle
          policies:
            backendAuth:
              key: $UNDENIA_TOKEN_MODELS
```

La configuration d'agentgateway ne contient aucune clé de fournisseur ni aucun identifiant MCP. Un outil interdit par la politique de la passerelle n'atteint jamais le serveur MCP, et l'agent reçoit le refus de la passerelle. L'[exemple Docker Compose](https://github.com/undenia/undenia/tree/main/integrations/agentgateway/examples/compose) lance cette configuration avec l'image officielle d'agentgateway. Derrière `https`, utilisez des URL `https://` et ajoutez `backendTLS: {}` aux politiques de chaque backend.

## Ce qui est enregistré

- **OpenTelemetry** : chaque appel de modèle sous forme de `llm.request` + `llm.response` (fournisseur, modèle, identifiant de réponse, raisons de fin, nombre de tokens, échec à partir d'agentgateway 1.6), chaque `tools/call` MCP sous forme de `mcp.call` + `mcp.result` (nom de l'outil, `mcp_method`), avec `trace_id`, `span_id` et `via` = `agentgateway` et sa version. Les requêtes `initialize`, `tools/list` et A2A n'enregistrent rien. Les événements sont attribués au jeton d'agentgateway ; l'agent nommé par `gen_ai.agent.id` est conservé dans `declared_agent_id` (sans politique d'authentification : `agentgateway`).
- **Chaîne** : ce que la passerelle enregistre pour tout client de son proxy (voir le [guide de la passerelle](https://github.com/undenia/undenia/tree/main/gateway#evidence)) : empreintes des corps de requête et de réponse, statut, streaming, tokens, décision de la politique MCP et résultat (`ok`, `tool_error`, `upstream_error`, `blocked`), attribués au jeton de la route.

## Ce qui sort d'agentgateway

- OpenTelemetry : seulement les spans des appels de modèle et d'outils MCP, vers la passerelle, en OTLP/HTTP : identifiants, noms de modèles et d'outils, nombre de tokens et nom de l'agent. Aucun contenu avec le bloc par défaut ; avec la variante « contenu », les prompts, réponses, arguments et résultats d'outils, que la passerelle réduit à leur empreinte dès réception. agentgateway place aussi les messages d'erreur JSON-RPC (`mcp.error.message`) sur les spans MCP : la passerelle écarte tout attribut qu'elle ne reprend pas.
- Chaîne : les appels eux-mêmes, comme pour tout proxy. La passerelle stocke les corps chiffrés, secrets masqués (`recording.store_bodies`), et seules les empreintes vont dans les événements.
- Le jeton de passerelle ne figure que dans l'environnement d'agentgateway et dans l'en-tête `Authorization` : jamais dans une URL, jamais dans les journaux d'agentgateway ni dans son `config_dump` d'administration (testé). Gardez l'écoute d'administration d'agentgateway sur l'interface locale et utilisez `https` vers la passerelle dès qu'elle est sur une autre machine.

## Le modèle de confiance, en clair

Avec OpenTelemetry, agentgateway rapporte ce qu'il a relayé ; la passerelle signe ce qu'elle reçoit, avec l'heure de réception, et l'attribue au jeton d'agentgateway. Le nom de l'agent est une déclaration, aussi fiable que la politique d'authentification d'agentgateway. Quelqu'un qui contrôle agentgateway peut omettre des appels, mais ne peut ni modifier ni supprimer les événements déjà chaînés. Avec la chaîne, la passerelle enregistre elle-même ce qu'elle transmet : les événements sont des preuves par construction, et l'agent est la route dont le jeton a été utilisé.

## Empêcher le contournement

agentgateway ne peut rapporter que les appels qui le traversent, et `undenia-gateway` n'enregistre que ce qui lui parvient. Faites d'agentgateway la seule sortie des agents (règles de trafic sortant, aucune clé de fournisseur ni identifiant MCP sur les machines des agents) et, dans la chaîne, faites de la passerelle la seule sortie d'agentgateway, comme le décrit la section [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la passerelle. Distribuez la configuration d'agentgateway de façon centralisée pour que le bloc de traçage ne puisse pas disparaître sans qu'on le voie : un agentgateway qui cesse d'envoyer apparaît comme un trou dans les événements de son jeton.

## Comportement en cas de panne

- **OpenTelemetry** : les spans sont exportés après la réponse, par lots (toutes les 5 secondes par défaut). Une passerelle arrêtée, muette ou qui refuse le jeton ne ralentit ni ne casse jamais un appel via agentgateway (testé avec le vrai binaire) ; les appels faits pendant ce temps ne sont pas enregistrés. Les spans encore en mémoire à l'arrêt d'agentgateway peuvent être perdus.
- **Chaîne** : la passerelle enregistre avant de répondre et refuse ce qu'elle ne peut pas enregistrer. Quand elle est arrêtée, agentgateway renvoie une erreur pour les appels qui lui sont destinés : rien ne contourne la preuve. C'est le mode strict.

## Limites

- Les appels **A2A** ne sont pas encore enregistrés. Ils deviendront des événements `agent.handoff` quand ce type sera ajouté (design 0013) ; A2A n'a pas de type Undenia propre.
- **Empreintes des outils MCP (OpenTelemetry)** : depuis agentgateway 1.5, le span de l'appel au serveur MCP nomme lui aussi l'outil, et la passerelle enregistre ce span interne, qui n'a pas de contenu : les appels d'outils portent `args_missing` et `result_missing`, même avec la variante « contenu ». agentgateway 1.4 obtient les empreintes. Une évolution du récepteur est prévue. Utilisez la chaîne pour avoir les empreintes des outils.
- **Appels en échec (OpenTelemetry)** : un outil qui échoue (résultat `isError` ou erreur JSON-RPC) est enregistré comme un appel réussi, de même qu'un appel de modèle refusé par le fournisseur avant agentgateway 1.6. La chaîne enregistre les résultats exacts.
- Le `server` des outils vaut `mcp`, et non le nom de la cible agentgateway ; les routes et backends ne sont pas enregistrés.
- agentgateway n'exporte vers qu'un seul outil de traces : combinez-le avec le vôtre à l'aide d'un OpenTelemetry Collector.
- Les jetons de passerelle expirent : redémarrez agentgateway avec une nouvelle valeur avant leur expiration (agentgateway recharge son fichier de configuration, pas son environnement).
