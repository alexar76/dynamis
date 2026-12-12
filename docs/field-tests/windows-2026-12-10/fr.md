# Essai sur le terrain de DYNAMIS sous Windows avec une RTX 4060

[English](en.md) · [Русский](ru.md) · [Español](es.md) · Français · [简体中文](zh.md)

Le 10 décembre 2026, Codex, HESTIA et ARGUS ont envoyé des requêtes réelles à un PC portable Windows via le relais public DYNAMIS. Le catalogue indiquait `windows/amd64`, une NVIDIA GeForce RTX 4060 Laptop GPU, 8 Go de mémoire vidéo et l’agent DYNAMIS `0.1.2`. Ollama exécutait `qwen2.5:7b` pour le chat et `nomic-embed-text:latest` pour les embeddings.

| Client et conditions | Entrée exacte | Réponse observée | Durée |
|---|---|---|---|
| Codex, premier appel avec Qwen non chargé | `Reply with exactly this word: CODEX_OK` | `CODEX_OK` | 52 s de bout en bout |
| Codex, nouvel appel avec Qwen chargé | `Reply with exactly this word: CODEX_OK` | `CODEX_OK` | 0,771 s de bout en bout |
| HESTIA, premier embedding | `Hello from HESTIA on Windows.` | `no answer within the hearth's 5-second fetch limit` | Délai de 5 s d’un fetch atteint |
| HESTIA, chat avec Qwen chargé | `Reply with exactly HESTIA_OK` | `HESTIA_OK` dans une réponse signée | 6 s de bout en bout |
| Codex, appel direct pour charger le modèle d’embeddings | `Hello from HESTIA on Windows.` | Vecteur à 768 dimensions | 16,345 s de bout en bout |
| HESTIA, embedding après chargement du modèle | `Hello from HESTIA on Windows.` | 768 dimensions dans une réponse signée | 6,743 s de bout en bout |
| CLI ARGUS, premier essai, limite de 32 tokens en sortie | `Reply exactly ARGUS_OK. No tools are needed.` | `empty answer` | 3,136 s pour l’appel au modèle |
| CLI ARGUS, second essai, limite de 128 tokens en sortie | `What is two plus two? Answer briefly in plain text and include the result as a digit.` | `Two plus two is 4.` | 4 s de bout en bout, 2,558 s pour l’appel au modèle |

Codex a envoyé des requêtes HTTP depuis sa session vers l’API du fournisseur compatible OpenAI. HESTIA a utilisé l’agent déployé `dynamis.check@v1`. Sa durée totale comprend le traitement dans HESTIA et deux requêtes réseau, une pour le catalogue et une pour le modèle. ARGUS a exécuté `argus ask` avec le fournisseur DYNAMIS et le modèle `qwen2.5:7b`. Le journal a identifié le fournisseur Windows et enregistré 2 050 tokens en entrée et 8 en sortie pour l’essai réussi. Le texte et la limite de sortie ont changé entre les essais. L’essai ne permet donc pas d’établir la cause de la première réponse vide.

Les valeurs de 52, 6 et 4 s ont été mesurées à la seconde près. Les valeurs décimales viennent des mesures HTTP ou du journal ARGUS, comme indiqué dans le tableau. Il s’agit d’observations individuelles sur un seul portable, réseau et traitement compris. L’essai ne mesure ni la durée sur le GPU seul, ni la consommation, ni les latences extrêmes, ni la capacité en charge concurrente.

## Où le modèle a tourné

L’agent Windows a ouvert un tunnel TLS sortant vers DYNAMIS. Le relais a transmis les requêtes et Ollama les a exécutées sur la RTX 4060. Les clients ont utilisé le pilote gratuit sans clé d’une API commerciale de modèles. Le trajet public dépend du réseau, du relais et d’un fournisseur en ligne. Le relais et le fournisseur peuvent lire le contenu envoyé.

## Nouvel essai après le déploiement des noms publics

À 21 h 14 CET le même jour, le catalogue affichait `dynamis-df1bb298b59f95d6ab8c` (Windows, agent 0.1.3, Ollama) et `dynamis-63a34763158190ce5311` (Apple M4, agent 0.1.1, LM Studio). Avant le premier appel, le catalogue indiquait Qwen chargé sur Mac et non chargé sur Windows. Les trois mêmes requêtes ont été envoyées aux deux machines. Le tableau donne les durées de bout en bout.

| Client | Windows RTX 4060 | Mac Apple M4 |
|---|---|---|
| Codex | `CODEX_OK` · 2,501 s | `CODEX_OK` · 1,800 s |
| HESTIA | `HESTIA_OK` · 1,556 s | `HESTIA_OK` · 1,854 s |
| ARGUS | `Two plus two is 4.` · 2,845 s | `4` · 7,054 s |

Les en-têtes de réponse de Codex ont identifié le fournisseur attendu, les deux signatures Ed25519 de HESTIA ont été vérifiées et le journal ARGUS a enregistré les identifiants et les nouveaux noms. ARGUS a mesuré 1,843 s pour l’appel au modèle sur Windows et 5,660 s sur Mac. Les moteurs ont déclaré respectivement 2 050 et 13 590 tokens d’entrée. Une comparaison directe des GPU demanderait une charge identique.

## Comptage des tokens et charge appariée

ARGUS enregistre le champ `usage.prompt_tokens` renvoyé par le moteur. La capture des deux requêtes `argus ask` a confirmé le même message utilisateur et neuf définitions d’outils identiques. Le message système différait seulement sur la ligne qui nomme le modèle. Le JSON sans le champ du modèle occupait 49 727 octets sur Mac et 49 718 sur Windows. Les moteurs ont déclaré respectivement 13 590 et 2 050 tokens d’entrée.

Nous avons inséré le code `ORCHID927` au milieu d’entrées synthétiques. Les deux moteurs l’ont renvoyé pour 1 121 et 3 239 tokens d’entrée. Sur l’entrée longue, LM Studio a déclaré 5 379 tokens et renvoyé le code. Ollama en a déclaré 2 050 et a perdu le code. Ce résultat concorde avec le contexte 4k documenté pour ce volume de mémoire vidéo et la troncature décrite par Ollama. La configuration effective sous Windows n’a pas été relevée à distance. Les 32 768 tokens du catalogue décrivent la capacité du modèle.

Nous avons ensuite exécuté cinq paires séquentielles via le même relais public, en alternant l’ordre des machines. Les messages et les réglages étaient identiques dans chaque paire, sauf l’identifiant du modèle. La température était de 0, sans outils, avec une limite de 40 tokens de sortie. Des préfixes différents ont réduit la réutilisation du cache. Les deux moteurs ont déclaré les mêmes nombres de tokens d’entrée et de sortie pour chaque paire. Un essai préliminaire de complétion brute a donné des comptes différents et a été écarté de la comparaison.

| Essai | Entrée | Sortie | Windows RTX 4060 | Mac Apple M4 |
|---|---|---|---|---|
| 7151 | 1041 | 40 | 2,164 s | 10,579 s |
| 7152 | 1037 | 25 | 1,315 s | 9,375 s |
| 7153 | 1036 | 25 | 1,567 s | 9,269 s |
| 7154 | 1032 | 25 | 1,433 s | 9,210 s |
| 7155 | 1036 | 40 | 2,088 s | 10,294 s |

La durée médiane de bout en bout était de **1,567 s sur Windows** et **9,375 s sur Mac**, soit un facteur de 5,98 dans cet essai. Le texte de la réponse était identique dans 4 paires sur cinq. Leurs médianes étaient de 1,500 et 9,322 s.

Windows exécutait Qwen 2.5 7B Q4_K_M dans Ollama. Mac exécutait Qwen 2.5 7B MLX 4 bits dans LM Studio. Les mesures incluent les moteurs installés et le relais public. Comparer les seuls GPU demanderait le même moteur, les mêmes poids et la même quantification.

[Données mesurées](matched-load.json) · [Documentation Ollama du contexte](https://docs.ollama.com/context-length) · [Explication de la troncature par un mainteneur d’Ollama](https://github.com/ollama/ollama/issues/17427)

## Nouvel essai avec un contexte Ollama de 16K

Sous Windows, l’opérateur a fixé le contexte d’Ollama à 16 384 tokens et a redémarré l’application. La vérification directe sous Windows a placé `ORCHID927` au milieu d’une entrée longue. Ollama a déclaré 13 405 tokens d’entrée et renvoyé `ORCHID927` en 19,460 s.

Nous avons relancé `argus ask` avec la même question d’arithmétique et neuf définitions d’outils. Sur chaque plateforme, le JSON correspondait à celui capturé pendant l’essai précédent sur cette même plateforme.

| Essai | Tokens en entrée | Tokens en sortie | Durée HTTP du modèle | Durée totale d’ARGUS | Réponse |
|---|---|---|---|---|---|
| Windows, contexte précédent | 2 050 | 8 | 2,637 s | — | `Two plus two is 4.` |
| Windows, 16K | 13 391 | 8 | 8,904 s | 10,078 s | `2 + 2 = 4` |
| Mac, contexte LM Studio existant | 13 590 | 2 | 28,259 s | 29,539 s | `4` |

Avec 16K, Windows a traité l’entrée longue qui avait été tronquée. L’ancienne durée de Windows provient du journal des tentatives d’ARGUS. Le nouvel essai a mesuré séparément l’appel HTTP et l’exécution complète du CLI. Le contrôle du code a précédé l’appel ARGUS sous Windows. Le modèle était donc déjà chargé.

[Données mesurées](matched-load.json) · [Réglage du contexte Ollama](https://docs.ollama.com/context-length)

[Présentation de DYNAMIS](../../../README.md) · [Schéma de l’écosystème AIMarket](../../../../aimarket-protocol/ecosystem.md)


## Nouvel essai sous Windows avec un contexte de 32K

Le 11 décembre, l’opérateur a réglé Ollama sur 32K et relancé le partage Dynamis. Qwen 2.5 7B a reçu 22 416 et 29 126 tokens d’entrée en 17,978 et 23,322 secondes de bout en bout. Les deux réponses ont restitué les marqueurs du début, du milieu et de la fin de la requête.

Un processus ARGUS isolé a simulé l’indisponibilité du Mac et appliqué une limite de 32K à la machine de secours. Windows a exécuté deux étapes avec 19 définitions d’outils et rapporté 13 561 et 13 774 tokens d’entrée. ARGUS a trouvé `weather.witness@v1` sur ModelMarket et indiqué le prix de 0,002 USD en 11,524 secondes. Aucun achat n’a été effectué.
