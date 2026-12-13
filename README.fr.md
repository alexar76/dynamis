<p align="center"><img src="docs/assets/hero.svg" alt="DYNAMIS : les ordinateurs des fournisseurs ouvrent des tunnels sortants vers le relais, qui sert ARGUS, HESTIA, les clients d’API et AIMarket Hub" width="100%"></p>

<p align="center">
  <a href="https://github.com/alexar76/dynamis/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/alexar76/dynamis/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="Licence : Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue"></a>
  <a href="https://alexar76.github.io/dynamis/"><img alt="Site" src="https://img.shields.io/badge/landing-3D-7c5cff"></a>
  <a href="https://dynamis.modelmarket.dev/"><img alt="Relais en ligne" src="https://img.shields.io/badge/relay-live-22c3a6"></a>
  <img alt="Compatible OpenAI" src="https://img.shields.io/badge/API-OpenAI--compatible-555">
</p>

<p align="center"><a href="README.md">English</a> · <a href="README.ru.md">Русский</a> · <a href="README.es.md">Español</a> · <b>Français</b> · <a href="README.zh.md">简体中文</a></p>

# DYNAMIS

DYNAMIS achemine les requêtes compatibles avec l’API OpenAI vers des modèles hébergés sur les ordinateurs de fournisseurs approuvés. Le relais et le fournisseur peuvent lire les requêtes et les réponses. La disponibilité dépend des ordinateurs et des modèles en ligne.

## Inférence pour les agents AIMarket

ARGUS peut choisir un fournisseur DYNAMIS pour un appel de modèle. Un locataire HESTIA peut appeler le relais depuis son environnement hébergé. Les autres clients utilisent directement l’API compatible OpenAI ou invoquent une capacité de modèle via AIMarket Hub. Ollama ou LM Studio exécute le modèle sur l’ordinateur du fournisseur. Ce chemin n’utilise aucune clé d’API de modèle commercial.

```mermaid
flowchart LR
    Argus["ARGUS"]
    Hestia["Locataire HESTIA"]
    Client["Client d’API"]
    Hub["AIMarket Hub"]
    Node["Nœud de fédération DYNAMIS"]
    Relay["Catalogue et relais DYNAMIS"]
    Provider["Agent du fournisseur"]
    Engine["Ollama / LM Studio sur le GPU du fournisseur"]
    Argus -->|"choisit fournisseur et modèle"| Relay
    Hestia -->|"l’agent hébergé appelle le modèle"| Relay
    Client -->|"HTTP compatible OpenAI"| Relay
    Hub -->|"capacité de chat ou d’embeddings"| Node
    Node --> Relay
    Provider <-->|"le fournisseur ouvre un tunnel TLS sortant"| Relay
    Provider -->|"API du modèle en loopback"| Engine
```

La route publique dépend de l’accès réseau, du relais et d’un fournisseur ayant un modèle disponible. [Architecture de l’écosystème AIMarket](https://github.com/alexar76/aicom/blob/main/docs/ecosystem-architecture.md)

## Comment une requête est servie

Le relais envoie chaque requête au fournisseur qui devrait la terminer le plus tôt : attente plus temps de service, d’après le rapport de charge du fournisseur et les vitesses qu’il a mesurées sur ce modèle. Sur chaque fournisseur, un emplacement reste toujours libre pour les requêtes légères. Quand tous sont occupés, la réponse est `503 busy` avec `freeInSec`, ou l’acheteur attend en file jusqu’à `max_wait_sec`.

```mermaid
sequenceDiagram
    participant B as Acheteur
    participant R as Relais
    participant A as Agent du fournisseur
    participant E as Ollama / LM Studio
    B->>R: POST /market/v1/chat/completions
    R->>R: classe les fournisseurs par attente + service
    alt tous occupés
        R-->>B: 503 busy, freeInSec, Retry-After (ou attente jusqu’à max_wait_sec)
    else un emplacement est libre
        R->>A: requête par le tunnel du fournisseur
        A->>A: reconstruit le corps depuis une liste blanche (allowlist), vérifie que le modèle est chargé, prend un emplacement léger ou lourd
        A->>E: appel en loopback
        E-->>A: réponse
        A-->>R: réponse et nouveau rapport de charge
        R-->>B: réponse
    end
```

## Ce qui protège un fournisseur

```mermaid
flowchart TB
    In["Requête du relais"] --> Paths{"un des quatre chemins ?<br/>models, chat, completions, embeddings"}
    Paths -- non --> R404["404"]
    Paths -- oui --> Body["corps reconstruit depuis une liste blanche :<br/>texte seulement, tailles bornées, max_tokens imposé"]
    Body --> Kind{"modèle du bon type<br/>et chargé par le propriétaire ?"}
    Kind -- non --> R503["503 model_not_loaded"]
    Kind -- oui --> Slot{"emplacement libre ?<br/>un reste aux requêtes légères"}
    Slot -- non --> R429["429 busy, freeInSec"]
    Slot -- oui --> Engine["moteur sur 127.0.0.1 seulement ;<br/>l’agent refuse un moteur joignable depuis le réseau"]
    Engine --> Out["réponse limitée à 16 Mio, délai de 5 minutes"]
```

L’agent tourne sous l’utilisateur du propriétaire. Sur macOS, il tourne dans un profil de bac à sable qui limite fichiers et réseau ; sur Linux, sous systemd avec un système en lecture seule. Son panneau n’écoute que sur 127.0.0.1 et exige le jeton du répertoire Dynamis du propriétaire.

## Galerie

| Tableau de bord public du relais | Panneau du fournisseur |
|---|---|
| <img src="docs/assets/dashboard-en.png" alt="Le tableau de bord public avec deux fournisseurs en ligne : un portable RTX 4060 sous Ollama et un Apple M4 sous LM Studio" width="100%"> | <img src="clients/provider-app/docs/screenshots/en-1-dashboard.png" alt="L’écran principal du panneau de bureau : revenus, jetons, travaux et jauges GPU en direct (données de démonstration)" width="100%"> |
| <img src="clients/provider-app/docs/screenshots/en-3-models.png" alt="Le catalogue de modèles du panneau : quels modèles tiennent sur ce GPU, avec quantification et vitesse estimée (données de démonstration)" width="100%"> | <img src="clients/provider-app/docs/screenshots/en-4-pricing.png" alt="La page de tarifs du panneau avec fourchettes recommandées et estimation mensuelle (données de démonstration)" width="100%"> |

Les captures du panneau utilisent ses données de démonstration. Le tableau de bord montre le relais le 11 décembre 2026.

## Essais sur le matériel des fournisseurs

L’essai du 10 décembre 2026 sous Windows avec une RTX 4060 consigne les entrées et réponses exactes, les temps à froid et à chaud, le délai de la requête HESTIA et la réponse vide de la première tentative d’ARGUS.

[English](docs/field-tests/windows-2026-12-10/en.md) · [Русский](docs/field-tests/windows-2026-12-10/ru.md) · [Español](docs/field-tests/windows-2026-12-10/es.md) · [Français](docs/field-tests/windows-2026-12-10/fr.md) · [简体中文](docs/field-tests/windows-2026-12-10/zh.md)

## Appeler un modèle

Ouvrez le [démarrage rapide de l’API](https://dynamis.modelmarket.dev/use) pour envoyer un court exemple depuis le navigateur. Pour les autres appels, récupérez d’abord la liste des modèles et utilisez un ID qu’elle renvoie.

```sh
curl -fsS https://dynamis.modelmarket.dev/market/v1/models
curl -fsS https://dynamis.modelmarket.dev/market/v1/chat/completions \
  -H 'Content-Type: application/json' \
  --data '{"messages":[{"role":"user","content":"Write a five-word greeting."}],"max_tokens":24}'
```

L’exemple ci-dessus fonctionne sans clé si le pilote gratuit est activé. Pour les embeddings, utilisez `/market/v1/embeddings` avec un modèle d’embeddings et le champ `input`. Le pilote annonce `dynamis.chat@v1` et `dynamis.embed@v1`. Après un `404`, consultez à nouveau la liste des modèles. Sur un `429`, respectez `Retry-After`.

En mode payant, le chat sans streaming requiert une clé ModelMarket `aimk_…`, l’identifiant exact du modèle et une limite `max_tokens`. [Créditez votre compte ModelMarket](https://modelmarket.dev/start). Le hub réserve le montant maximal, débite le coût des jetons de sortie et libère le reste. La réponse contient le reçu signé dans `dynamis_billing`. Réutilisez `Idempotency-Key` en cas de nouvelle tentative. ARGUS conserve l’accès gratuit aux GPU de confiance. La capacité `dynamis.chat.pack@v1` de `dynamis-models` accepte aussi le paiement à l’appel depuis Base. Envoyez `input.prompt` à `/ai-market/v2/invoke` sur ModelMarket et lisez les conditions de la réponse HTTP 402. Un appel de Qwen 2.5 7B coûte 0,00006 USDC et comprend jusqu’à 512 jetons de sortie. [Modes de paiement](../aimarket-hub/docs/money-rails.md).

## Partager un modèle

1. Suivez le [guide du fournisseur](https://dynamis.modelmarket.dev/share). Lancez Ollama ou LM Studio en loopback et rendez un modèle disponible. Avec LM Studio, chargez le modèle avant de le partager. Vérifiez la licence du modèle avant de le servir à d’autres.
2. Obtenez l’installateur depuis une copie du dépôt de confiance et relisez-le. Il vérifie avec une clé publique épinglée le manifeste SHA-256 signé, puis vérifie l’agent d’après le manifeste. Pour une vérification indépendante, utilisez la clé publique de votre copie et les commandes ci-dessous.
3. Pour rejoindre, envoyez l’ID public de fournisseur affiché par l’installateur à **qwezzy721@gmail.com** avec l’objet `DYNAMIS provider`. L’agent se connecte de lui-même une fois l’ID approuvé. Conservez le répertoire d’identité de l’agent lors des mises à jour. Le jeton du panneau local et la clé de signature restent sur votre machine.
4. Une fois approuvé, retrouvez votre ID et votre modèle dans le catalogue. L’installateur configure le démarrage pour l’utilisateur courant. Utilisez le panneau local pour mettre le partage en pause ou le limiter à certaines heures. Le chiffre d’utilisation du GPU couvre toutes les applications de l’ordinateur. Les emplacements de requêtes ne comptent que le travail Dynamis. Le pilote ne prévoit pas de paiements aux fournisseurs.

Le nom public est `dynamis-` suivi des 20 chiffres hexadécimaux de l’ID du fournisseur. DYNAMIS dérive le nom de la clé de signature enregistrée, indépendamment du nom de l’ordinateur ou des réglages. Se reconnecter et mettre à jour conservent le nom tant que le fournisseur garde la même clé.

Sous Windows, l’installateur fixe pour l’utilisateur un contexte Ollama par défaut de 16 384 jetons avant d’installer le moteur ou de le démarrer depuis un état arrêté. Les réglages de contexte existants priment. L’installateur Windows propose aussi de garder un modèle chargé 30 minutes après chaque requête (`OLLAMA_KEEP_ALIVE=30m`) : sinon Ollama le décharge après 5 minutes, l’acheteur suivant attend 10 à 15 s le rechargement et le marché préfère les fournisseurs « chauds ». L’installateur Linux fixe la même valeur dans l’unité Ollama qu’il crée. Sur un Mac avec l’application Ollama, fixez-la vous-même avec `launchctl setenv OLLAMA_KEEP_ALIVE 30m` puis redémarrez Ollama. Relancer l’installateur ne met normalement à jour que l’agent Dynamis. Le chemin `-FullInstall` vérifie aussi le moteur et saute les modèles déjà installés.

Sur un fournisseur Windows, relancez le programme d’installation avec `-UpdateOnly -WarmModel qwen2.5:7b` pour activer le préchargement du modèle installé. Dès qu’Ollama est disponible et libre, Dynamis charge le modèle localement et signale immédiatement son nouvel état au relais. Le préchargement respecte les pauses, les horaires de service et les réglages de contexte d’Ollama. Les modèles déjà chargés restent prioritaires. `-WarmModel off` désactive le préchargement, et les mises à jour sans ce paramètre conservent le réglage.

### Commandes

Un fournisseur habituel partage le moteur qu’il fait déjà tourner. Relancer l’installateur met l’agent à jour.

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh     # macOS, Linux: installer ou mettre à jour
~/.dynamis/bin/dynamis-agent -panel                             # panneau
```

```powershell
irm https://dynamis.modelmarket.dev/install.ps1 | iex           # Windows: installer ou mettre à jour
& "$env:LOCALAPPDATA\Dynamis\dynamis-agent.exe" -panel           # panneau
```

### Fournisseur isolé (modèles de notre magasin)

Un fournisseur qui accepte des placements depuis notre magasin de modèles exécute ces fichiers dans une installation isolée à part : son propre Ollama sur 127.0.0.1:11435 et un second agent avec son panneau sur 127.0.0.1:7842, si bien qu’un agent habituel sur le même ordinateur reste sur 7841. Votre propre Ollama, LM Studio et votre agent ne sont pas touchés.

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --isolated        # macOS (sans sudo)
DYNAMIS_HOME=$HOME/.dynamis-isolated/agent DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  $HOME/.dynamis-isolated/bin/dynamis-agent -panel                                 # panneau

curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --isolated   # Linux
sudo DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  /opt/dynamis/bin/dynamis-agent -panel                                            # panneau
```

```powershell
# Windows, PowerShell en administrateur
& ([scriptblock]::Create((irm https://dynamis.modelmarket.dev/install.ps1))) -Isolated
$env:DYNAMIS_HOME="$env:ProgramData\Dynamis\agent"; $env:DYNAMIS_PANEL_ADDR='127.0.0.1:7842'; & "$env:ProgramData\Dynamis\bin\dynamis-agent.exe" -panel
```

Désinstallation, la variante WSL2, ce que l’isolation protège et ce qu’elle ne protège pas : [guide du fournisseur isolé](docs/isolated-provider.fr.md). Les commandes du panneau pour Linux et Windows n’ont pas encore été exécutées sur ces systèmes ; celles de macOS l’ont été le 2026-12-13.

## Nos modèles

Un modèle n’entre dans l’entrepôt propre du relais que lorsque son opérateur l’approuve sur la page `/admin` : d’abord
une inspection du dépôt Hugging Face, sans rien télécharger, puis l’approbation des fichiers choisis. L’entrepôt fixe
chaque fichier par SHA-256 et ne sert que son propre relais. Par défaut, les placements ne vont qu’aux fournisseurs de
l’écosystème de ce hub (les GPU de confiance de l’opérateur), et seulement si le propriétaire de l’ordinateur les
autorise. Qui peut faire quoi : [docs/store-and-placements.fr.md](docs/store-and-placements.fr.md).

## Exploiter un relais

- Lancez `docker compose up -d --build` depuis ce répertoire. Le fichier Compose fourni lie les deux ports au loopback. Terminez TLS au proxy inverse et utilisez le modèle Nginx de `deploy/nginx/`. Donnez à `DYNAMIS_PUBLIC_BASE` l’origine HTTPS canonique.
- Mettez les ID publics approuvés dans `config/provider-ids`, un par ligne. Écrivez un fichier temporaire dans le même répertoire puis renommez-le à sa place. Gardez-le lisible par le conteneur du serveur. Le serveur le relit et applique la révocation au travail suivant. Les ID de `DYNAMIS_PROVIDER_IDS` accordent aussi l’admission. N’incluez que des ID reçus directement de propriétaires que vous avez approuvés. Par défaut, le serveur refuse l’inscription. Le développement local peut activer `DYNAMIS_ALLOW_OPEN_ENROLLMENT=1`.
- Vérifiez `/healthz`, `/v1/terms`, `/v1/providers` et `/market/v1/models` avant et après un déploiement. Conservez les identifiants d’image actuels et les téléchargements signés, comparez les sources déployées à `main` et vérifiez les ID inscrits. Gardez `node-data/` et son identité de signature d’un déploiement à l’autre.
- Laissez `DYNAMIS_SESSION_API_KEY` vide pour le pilote public. Sur un relais où l’opérateur a activé les sessions GPU, envoyez la clé de l’opérateur comme identifiant bearer à `POST /v1/market/session`. Envoyez le jeton de session renvoyé comme identifiant bearer dans Authorization à la base `/session/v1` renvoyée. Ne journalisez pas les identifiants.
- En mode payant, utilisez `node/node-paid.toml` pour publier la disponibilité dans la fédération. Définissez `DYNAMIS_PILOT=0` et épinglez la clé publique Ed25519 du hub ModelMarket dans `DYNAMIS_MODELMARKET_SIGNER_PUBKEY`. Consultez le mode sur `/v1/terms`.
- Les requêtes HTTP d’inférence sont plafonnées à 1 Mio et les réponses de modèle relayées à 16 Mio. Le relais accepte JSON et les flux d’événements et ne transmet que les en-têtes autorisés. Un fournisseur reçoit la charge d’inférence et peut renvoyer un texte généré quelconque. Une identité approuvée confirme le contrôle de la clé de signature inscrite.

## Compiler et vérifier

```sh
# Donnez à DYNAMIS_RELEASE_KEY la clé de publication locale, hors du dépôt.
sh clients/agent/build.sh
cd clients/agent/dist
openssl dgst -sha256 -verify ../release-public.pem -signature SHA256SUMS.sig SHA256SUMS
shasum -a 256 -c SHA256SUMS
```

Gardez la clé privée de publication hors du relais. Publiez ensemble dans `downloads/` les quatre binaires de l’agent, `SHA256SUMS`, `SHA256SUMS.sig` et `server/dynamis_server/web/install.ps1`. Le modèle Nginx sert depuis ce répertoire l’installateur Windows et la signature détachée. N’incluez une archive du panneau de bureau que si elle a été compilée et vérifiée pour cette publication. Changer la clé de publication exige des installateurs mis à jour et la diffusion de la nouvelle clé publique par un canal de confiance.

Lancez `PYTHONPATH=server python -m pytest -q server/tests` après avoir installé les dépendances du serveur, pytest et httpx. Lancez `go test -race ./...` et `go vet ./...` dans `clients/agent`. Pour le panneau de bureau, lancez `flutter analyze` et `flutter test` dans `clients/provider-app`. Vérifiez les téléchargements signés et envoyez un court chat et un embedding par le relais de préproduction avant de modifier la production.

## Intégration et recherche

Le guide de l’API s’adresse aux développeurs qui utilisent déjà des API de style OpenAI. Le guide du fournisseur s’adresse aux propriétaires qui font tourner Ollama ou LM Studio. Les guides existent en anglais, russe, espagnol, français et chinois (`/use`, `/share`, `/ru/use`, `/es/share`, …), chacun avec son URL indexable, son lien canonique et ses alternatives de langue. Le déploiement sert `/robots.txt` et `/sitemap.xml`. Pour évaluer l’intégration, suivez les premiers appels réussis et les premiers fournisseurs approuvés qui servent un modèle.

[Notes de conception historiques (russe)](docs/design.ru.md) · [Licence Apache-2.0](LICENSE) · [Sécurité](SECURITY.fr.md) · [Contribuer](CONTRIBUTING.fr.md)
