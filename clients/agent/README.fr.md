# Agent fournisseur DYNAMIS

[English](README.md) · [Русский](README.ru.md) · [Español](README.es.md) · **Français** · [简体中文](README.zh.md)

L’agent partage avec le relais DYNAMIS un moteur de modèles de cet ordinateur (Ollama ou LM Studio). C’est un seul programme Go sans dépendance hors de la bibliothèque standard, compilé pour Windows, macOS et Linux.

## Installation

Utilisez l’installateur de votre système depuis le [guide du fournisseur](https://dynamis.modelmarket.dev/share). Il trouve le GPU, propose d’installer Ollama, propose des modèles qui tiennent, demande une adresse de paiement sur Base, démarre l’agent à l’ouverture de session et propose d’ouvrir le panneau.

```mermaid
flowchart LR
    A["Trouver le GPU<br/>et sa mémoire"] --> B{"Moteur de modèles<br/>lancé ?"}
    B -- non --> C["Proposer Ollama<br/>(signature vérifiée)"]
    B -- oui --> D
    C --> D["Proposer des modèles<br/>qui tiennent"]
    D --> E["Vérifier l’agent<br/>(manifeste SHA-256 signé)"]
    E --> F["Adresse de paiement<br/>sur Base (facultatif)"]
    F --> G["Démarrage à l’ouverture de session"]
    G --> H["Ouvrir le panneau"]
```

## Commandes

| Commande | Effet |
|---|---|
| `dynamis-agent` | Fonctionne : garde le tunnel vers le relais et sert les requêtes. L’installateur le lance à l’ouverture de session. |
| `-status` | Affiche l’agent en cours : statut, lien public, GPU, charge, adresse de paiement, modèles. |
| `-pause` / `-resume` | Refuse les acheteurs, ou les sert à nouveau. Conservé après redémarrage ; le relais l’apprend aussitôt. |
| `-panel` | Ouvre le panneau web local. Sans écran, indique comment l’atteindre par SSH. |
| `-set -wallet 0x…` | Enregistre l’adresse de paiement (USDC sur Base) ; `-wallet clear` la supprime. Seule l’adresse est gardée. |
| `-id` | Affiche l’ID public de ce fournisseur. |
| `-version` | Affiche la version. |

Sur un ordinateur sans écran, depuis votre propre ordinateur :

```sh
ssh -N -L 7841:127.0.0.1:7841 user@provider-host
# puis, sur la machine du fournisseur : dynamis-agent -panel   et ouvrez le lien affiché
```

Un agent isolé (installé avec `--isolated` ou `-Isolated`) a son propre dossier et son panneau sur 127.0.0.1:7842 ;
`-panel` a donc besoin des deux variables, et le tunnel utilise 7842. Les commandes exactes pour chaque système sont dans
le [guide du fournisseur isolé](../../docs/isolated-provider.fr.md#commandes) ; les installateurs les affichent aussi.

## Ce qu’il accepte

```mermaid
flowchart TB
    In["Requête du relais"] --> P{"models, chat,<br/>completions ou embeddings ?"}
    P -- non --> X1["404"]
    P -- oui --> G["Corps reconstruit depuis une liste blanche (allowlist)"]
    G --> M{"Modèle du bon type,<br/>chargé par le propriétaire ?"}
    M -- non --> X2["503 model_not_loaded"]
    M -- oui --> S{"Emplacement libre ? Un reste<br/>aux requêtes légères"}
    S -- non --> X3["429 busy, freeInSec"]
    S -- oui --> E["Moteur sur 127.0.0.1"]
```

- Texte seulement : images, grammaires, formats de réponse et biais de logits sont écartés. Les définitions de fonctions passent sous leur forme simple ; l’agent n’exécute rien et l’acheteur exécute de son côté tout appel demandé par le modèle.
- Tailles et nombres bornés, `max_tokens` imposé, délai de 5 minutes et réponse plafonnée à 16 Mio.
- Une requête de plus d’environ 20 secondes peut occuper au plus tous les emplacements sauf un.
- Le panneau et l’API locaux n’écoutent que sur 127.0.0.1:7841, exigent le jeton du répertoire Dynamis et refusent les requêtes dont le Host n’est pas local.

## Compiler et tester

```sh
go vet ./... && GOOS=windows go vet ./... && go test -race ./...
sh build.sh   # les quatre plateformes et le manifeste SHA256SUMS dans dist/
```

Sous [licence Apache 2.0](../../LICENSE).
