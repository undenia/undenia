---
title: n8n
description: Enregistrer les appels de modèle, les appels d'outils et les validations de vos workflows IA n8n.
---

[n8n](https://n8n.io) est un outil d'automatisation ; c'est avec son nœud **AI Agent** que beaucoup d'équipes construisent leurs agents. Undenia enregistre ce que font ces workflows de quatre façons, que vous pouvez combiner :

1. **Les appels de modèle via `undenia-gateway`** : l'identifiant OpenAI pointe vers la passerelle, qui enregistre chaque appel de modèle qu'elle relaie, signé avec sa propre clé.
2. **Les outils MCP via la passerelle** : le nœud MCP Client Tool pointe vers la passerelle, qui enregistre chaque appel d'outil et applique sa politique.
3. **Les traces de n8n** (n8n auto-hébergé, 2.46 ou plus récent) : n8n envoie ses traces OpenTelemetry à la passerelle, qui enregistre les autres outils des agents (Code tool, HTTP Request tool, sous-workflows).
4. **Le nœud Undenia** (`n8n-nodes-undenia`) : déclare les appels d'outils et les validations faits en dehors des nœuds IA.

Seules des empreintes SHA-256 du contenu sortent de n8n. n8n est « fair-code » (Sustainable Use License), pas open source ; le nœud Undenia est sous Apache-2.0 et ne contient aucun code de n8n. Testé avec n8n 1.123 et 2.50.

## Appels de modèle via la passerelle

Créez un jeton de passerelle pour l'instance n8n (`undenia-gateway token --agent n8n-prod --name "n8n production" --ttl 2592000`), puis, dans n8n, un identifiant (credential) **OpenAI** :

| Champ | Valeur |
| --- | --- |
| API Key | le jeton de passerelle |
| Base URL | `http://<passerelle>:8787/openai/v1` |

Utilisez-le dans l'**OpenAI Chat Model** de vos AI Agents. Les deux modes du nœud fonctionnent (« Use Responses API » activé ou non), de même que les réponses en flux (*Options → Enable Streaming* de l'AI Agent avec un déclencheur qui diffuse en flux). La clé du fournisseur reste dans la passerelle. Gardez l'URL dans l'identifiant plutôt que dans *Options → Base URL* du nœud : n8n compare cette option à l'identifiant.

Les identifiants Anthropic et Gemini de n8n n'ont pas de champ Base URL : faites passer ces modèles par un fournisseur compatible OpenAI derrière la passerelle, ou enregistrez-les par les traces de n8n (plus bas).

## Outils MCP via la passerelle

Déclarez le serveur MCP dans la configuration de la passerelle (`mcp.servers`, voir [Clients MCP](/fr/guides/mcp-clients/)), puis, dans le nœud **MCP Client Tool** :

| Champ | Valeur |
| --- | --- |
| Endpoint | `http://<passerelle>:8787/mcp/<serveur>` |
| Server Transport | HTTP Streamable |
| Authentication | Bearer Auth, avec un identifiant Bearer qui contient le jeton de passerelle |

Ajoutez le nom d'hôte de la passerelle à `mcp.allowed_hosts`. La passerelle enregistre le nom de l'outil MCP (`search_notes`), alors que n8n présente au modèle un nom préfixé par celui du nœud (`notes_search_notes`).

## Les traces de n8n

n8n auto-hébergé, en version 2.46 ou plus récente, envoie des traces OpenTelemetry avec des attributs IA. Dirigez-les vers le [récepteur OTLP](/fr/guides/otel/) de la passerelle :

```bash
N8N_OTEL_ENABLED=true
N8N_OTEL_EXPORTER_OTLP_ENDPOINT=http://<passerelle>:8787
N8N_OTEL_EXPORTER_OTLP_TRACING_PATH=/v1/otlp/traces
N8N_OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer <jeton de passerelle>"
N8N_OTEL_EXPORTER_SERVICE_NAME=n8n-prod   # enregistré comme agent déclaré
```

Chaque appel de modèle d'un agent devient `llm.request` + `llm.response`, et chaque appel d'outil (quel que soit l'outil) `mcp.call` + `mcp.result` avec `server: "n8n:local"` et, en cas d'échec, `error` (la classe de l'erreur). Les traces de n8n ne contiennent aucun contenu : ces événements portent des noms, des horodatages, des nombres de jetons et des erreurs, pas d'empreintes. Les exécutions lancées à la main depuis l'éditeur ne sont pas tracées (`N8N_OTEL_TRACES_PRODUCTION_ONLY`).

## Le nœud Undenia

Installez-le depuis **Settings → Community nodes → Install**, paquet `n8n-nodes-undenia` (n8n auto-hébergé), ou avec `npm install n8n-nodes-undenia` dans `~/.n8n/nodes` puis un redémarrage. Créez un identifiant **Undenia Gateway API** avec l'URL de la passerelle et un jeton de passerelle ; son test vérifie le jeton.

| Opération | Événements | Champs |
| --- | --- | --- |
| Tool Call → Declare | `mcp.call` et/ou `mcp.result` | *Tool*, *Server* (par défaut `n8n:local`), *Arguments* et *Result* (hachés), *Call ID*, *Failed* et *Error Code* |
| Approval → Request | `approval.requested` | *Action*, *Request ID* (par défaut : l'identifiant de l'exécution), *Approver Identity* (hachée), *Approver Role* |
| Approval → Decide | `approval.decided` | les mêmes, plus *Decision* : approved, rejected ou expired |

Placez-le après l'étape qu'il décrit : après un nœud HTTP Request qui paie (*Tool Call → Declare*, *Arguments* = `{{ $('HTTP Request').params }}`, *Result* = `{{ $json }}`), ou autour d'un nœud Wait qui envoie une demande de validation (*Approval → Request* avant, *Approval → Decide* après, avec le même *Request ID*). Les éléments (items) le traversent sans changement.

Le [workflow modèle](https://github.com/undenia/undenia/blob/main/integrations/n8n/examples/workflow-template.json) (un assistant de remboursement) et un [exemple Docker Compose](https://github.com/undenia/undenia/tree/main/integrations/n8n/examples/compose) réunissent les quatre parties.

## Ce qui est enregistré

| n8n | Undenia | |
| --- | --- | --- |
| Appel de modèle (identifiant OpenAI via la passerelle) | `llm.request` + `llm.response` | observé : modèle, flux, statut, jetons, empreintes des corps HTTP |
| Appel du MCP Client Tool via la passerelle | `mcp.call` + `mcp.result` | observé : serveur, outil, statut (`ok`, `tool_error`), empreintes des arguments et du résultat |
| Appels de modèle et d'outils des agents dans les traces de n8n | `llm.*`, `mcp.*` | déclaré : modèle, jetons, outil, `server: "n8n:local"`, classe d'erreur, aucun contenu |
| Nœud Undenia | `mcp.*`, `approval.*` | déclaré : les champs ci-dessus, `workflow_id`, `execution_id`, nom du nœud |

## Quel agent est enregistré

La passerelle attribue chaque événement à l'agent de son jeton. Le nœud Undenia enregistre aussi le workflow comme agent déclaré (`declared_agent_id` = `n8n-workflow-<identifiant du workflow>`, modifiable dans *Options → Agent ID*) ; les événements issus des traces de n8n déclarent le nom du service. Donnez à chaque instance n8n, ou à chaque équipe, son propre jeton.

## Pannes

Par défaut, le nœud Undenia envoie ses événements en arrière-plan et rend la main aussitôt : une passerelle arrêtée ou bloquée ne fait jamais échouer ni ralentir le workflow. Les échecs sont comptés et journalisés avec une raison courte (statut HTTP, code d'erreur), jamais de contenu.

Avec **Options → Strict**, le nœud attend (au plus *Timeout*, 2 secondes par défaut) et échoue si la passerelle n'a pas enregistré les événements : le workflow ne continue pas sans sa preuve. Le réglage **On Error** du nœud, propre à n8n, décide alors : arrêter le workflow, continuer, ou envoyer l'échec vers la sortie d'erreur.

Les appels de modèle et MCP passant par la passerelle échouent quand elle est arrêtée, comme avec un fournisseur injoignable : rien ne contourne Undenia. n8n abandonne les traces qu'il ne peut pas envoyer ; les exécutions continuent.

## Ce qui sort de n8n

Depuis le nœud Undenia : l'outil, le serveur, l'action, le rôle, la décision et le code d'erreur que vous avez saisis, l'identifiant du workflow, celui de l'exécution et le nom du nœud, et des empreintes SHA-256 des arguments, du résultat et de l'identité de la personne qui valide (sans espaces autour, en minuscules). Jamais un argument, un résultat ou une adresse e-mail. Ne saisissez ni nom, ni adresse e-mail, ni message d'erreur dans les champs envoyés en clair. Le jeton ne circule que dans l'en-tête `Authorization`.

Depuis les traces de n8n : noms des workflows, des nœuds et des modèles, identifiants, horodatages, nombres de jetons et classes d'erreur. Via la passerelle : les requêtes HTTP elles-mêmes, que la passerelle réduit à des empreintes (et ne stocke, chiffrées, que si vous activez `store_bodies`).

## Réseau

- La passerelle est en général sur le même réseau privé que n8n (un réseau Docker) et écoute en HTTP simple ; utilisez `https://` avec un certificat auquel n8n fait confiance (`NODE_EXTRA_CA_CERTS`) dès qu'elle traverse un réseau que vous ne maîtrisez pas. *Ignore SSL Issues* existe, mais affaiblit la connexion.
- Avec la protection SSRF de n8n activée (`N8N_SSRF_PROTECTION_ENABLED=true`), les adresses privées sont bloquées : autorisez la passerelle avec `N8N_SSRF_ALLOWED_HOSTNAMES=<hôte de la passerelle>` ou `N8N_SSRF_ALLOWED_IP_RANGES=<son adresse>/32`.

## Configuration la plus robuste

Le nœud Undenia et les traces de n8n font de n8n un témoin : quelqu'un qui peut modifier un workflow peut retirer un nœud ou changer un identifiant. La preuve, c'est le passage par la passerelle : gardez les clés des fournisseurs et les identifiants des serveurs MCP uniquement dans la passerelle, et n'autorisez que l'hôte de la passerelle à joindre les fournisseurs, pour que contourner Undenia casse les nœuds IA au lieu de passer inaperçu. Faites aussi tourner le capteur local sur l'hôte de n8n.

## Limites

- n8n Cloud ne peut ni joindre une passerelle sur votre réseau, ni définir de variables d'environnement (traces), ni installer de nœuds communautaires non vérifiés. Le nœud Undenia n'est pas vérifié par n8n : l'outil d'analyse des paquets de n8n exige la licence MIT, et le nœud est sous Apache-2.0.
- Les outils d'un AI Agent qui ne sont pas des outils MCP ne sont enregistrés que par les traces de n8n (2.46 ou plus récent), sans empreintes de leurs arguments ni de leurs résultats.
- Les empreintes de la passerelle sont celles des corps HTTP ; le nœud Undenia hache ce que vous lui donnez. Les empreintes d'un contenu court ou facile à deviner (un oui ou un non, un petit nombre) peuvent être retrouvées en essayant des valeurs.
