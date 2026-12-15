# Notre entrepôt de modèles et les placements : qui peut faire quoi

[English](store-and-placements.md) · [Русский](store-and-placements.ru.md) · [Español](store-and-placements.es.md) · [中文](store-and-placements.zh.md)

Un relais DYNAMIS peut conserver des modèles dans son propre entrepôt et les placer sur les GPU des fournisseurs. Par
défaut, l’un et l’autre fonctionnent à l’intérieur de l’écosystème d’un hub et sont fermés à tous les autres.

## Par défaut

- **Les placements ne vont qu’aux fournisseurs de l’écosystème de ce hub.** Ce sont les fournisseurs que l’opérateur
  du relais a marqués comme fiables sur la page `/admin` du relais. Les autres fournisseurs, y compris les nouveaux en
  période d’essai, ne reçoivent aucun placement.
- **L’opérateur peut ouvrir les placements à tout fournisseur** avec `DYNAMIS_PLACEMENT_SCOPE=open`. C’est un choix
  délibéré, pas le réglage par défaut.
- **La décision reste au propriétaire de l’ordinateur.** Un placement n’atteint un ordinateur que si son agent tourne
  avec `-accept-placements on` et déclare son isolement avec `-isolation machine`, `vm` ou `user` (agent 0.2.1 ou plus
  récent). Les installateurs isolés le configurent ; voir [isolated-provider.md](isolated-provider.md) (en anglais).

## Qui voit l’entrepôt

- **Seulement son propre relais, et l’opérateur via `/admin`.** Lister les modèles et lire leurs manifestes exige le
  jeton d’administration de l’entrepôt. Le relais détient ce jeton ; il n’est jamais publié.
- **Les fichiers de modèle exigent un jeton de placement.** Le relais en émet un pour un modèle et un fournisseur,
  valable 6 heures au plus. Les versions précédentes pouvaient marquer un modèle comme public ; cette option n’existe
  plus.
- **Public :** seulement la clé publique de signature de l’entrepôt (`/store/v1/key`), avec laquelle les fournisseurs
  vérifient les manifestes, et une réponse d’état d’une ligne.

## Comment un modèle entre dans l’entrepôt

Un modèle n’entre dans l’entrepôt qu’avec l’approbation de l’opérateur sur `/admin`. La page est protégée par le mot
de passe de l’opérateur.

1. **Inspecter.** L’opérateur saisit un dépôt Hugging Face, par exemple `Qwen/Qwen2.5-0.5B-Instruct-GGUF`. L’entrepôt
   lit la fiche du modèle et la liste des fichiers : le commit, la licence, si le modèle est à accès restreint, ainsi
   que la taille et le type de chaque fichier. **Aucun fichier de modèle n’est téléchargé** ; le texte de la licence est lu pour sa vérification (ci-dessous). Pour chaque fichier de poids, la page indique
   la mémoire GPU nécessaire et le nombre de GPU de l’écosystème où il tient.
2. **Approuver.** L’opérateur choisit un fichier de poids et les fichiers supplémentaires voulus, nomme le modèle et
   confirme la licence.
3. **Télécharger.** L’entrepôt télécharge exactement ces fichiers au commit inspecté. Il vérifie chaque fichier contre
   l’enregistrement de Hugging Face lui-même (le SHA-256 LFS, ou le hachage git blob pour les petits fichiers), fixe
   chaque fichier par SHA-256 et signe le manifeste avec sa clé. Le manifeste indique qui l’a approuvé et quand.

Ce que l’entrepôt refuse :
- **Les formats pickle** (`.bin`, `.pt`, `.pth`, `.ckpt`, `.pkl` et similaires) : ils exécutent du code au chargement.
- **Les modèles à accès restreint sans accès :** ils ne se téléchargent que si le compte Hugging Face de l’entrepôt a
  accepté les conditions et que son jeton est configuré.

**Rien d’autre ne peut ajouter un modèle.** Ni un fournisseur, ni un acheteur, ni le relais de lui-même. L’ancien
appel de téléchargement direct répond `410`.

## Ce que les fournisseurs peuvent et ne peuvent pas faire

**Les fournisseurs peuvent :**
- autoriser ou refuser les placements, choisir leur isolement et limiter le disque réservé aux modèles ;
- recevoir des modèles de cet entrepôt uniquement. L’agent vérifie la signature de l’entrepôt et le SHA-256 de chaque
  fichier avant que son moteur ne voie le fichier ;
- retirer un modèle placé.

**Les fournisseurs ne peuvent pas :**
- ajouter des modèles à l’entrepôt, ni lancer via DYNAMIS un téléchargement depuis Hugging Face ;
- lister l’entrepôt ;
- obtenir un modèle qui ne leur a pas été placé.

Le moteur d’un fournisseur peut toujours exécuter des modèles que son propriétaire y a installés hors de DYNAMIS. Ce
sont les modèles du propriétaire, pas des placements. Avec `-placed-only on`, l’agent ne sert que les modèles placés.

## Les réponses se vendent dans la fédération, les modèles restent à l’intérieur

- **Réponses.** Les capacités d’inférence LLM restent visibles et appelables dans toute la fédération, comme avant,
  selon le réglage de référencement dans la fédération déjà en place.
- **Modèles.** Les fichiers de modèle ne quittent jamais le périmètre de ce hub.
- **Modèles placés.** Un modèle placé ne sert des acheteurs extérieurs que si l’opérateur a autorisé la vente de ses
  réponses au vu de sa licence (ci-dessous). Sinon, il ne sert que ce hub.

## La vérification de licence avant approbation

Quand l’opérateur inspecte un modèle, deux vérifications lisent sa licence.

1. **Règles.** Les règles lisent l’identifiant de la licence. Les licences permissives (`apache-2.0`, `mit` et autres)
   autorisent la vente. Les licences communautaires (Llama, Gemma, Qwen) l’autorisent à leurs propres conditions. Les
   identifiants ou noms indiquant un usage non commercial ou de recherche (`*-nc`, « research licence ») l’interdisent.
   Le reste est « incertain ».
2. **Analyseur.** L’analyseur lit le texte de la licence et répond autorisé, non autorisé ou incertain, avec ses
   raisons et les clauses sur lesquelles il s’appuie.
   - C’est n’importe quel service compatible OpenAI défini sur `/admin` : URL de base, modèle et clé d’API. DeepSeek
     par défaut.
   - La clé reste sur le relais et n’est montrée que masquée.
   - On peut le désactiver, et « Appel d’essai » vérifie un autre fournisseur sans l’enregistrer.
   - Seul le texte public de la licence lui est envoyé.

Si l’une des deux répond non autorisé, le verdict est non autorisé : un analyseur qui n’a pas vu le texte de la licence ne peut pas lever un identifiant marquant un usage non commercial. Les deux vérifications sont des conseils. L’opérateur décide, modèle par modèle :

| Décision | Effet |
|---|---|
| **vendre** | Le modèle est placé et ses réponses sont vendues sur le marché ouvert. |
| **interne** | Le modèle est placé pour ce hub seulement et jamais proposé à la vente à l’extérieur. |
| **bloqué** | Le modèle n’est pas placé. |

Par défaut, la décision suit le verdict : **vendre** si la vente est autorisée, **bloqué** sinon. L’opérateur peut la
changer à tout moment. Chaque décision est journalisée avec l’heure et l’adresse.

## La vérification de structure

L’entrepôt vérifie chaque fichier GGUF avant de signer le manifeste. Un fichier qui échoue n’est pas conservé. La
vérification lit l’en-tête en bornant chaque compteur, longueur de chaîne et décalage de tenseur, et repère donc les
fichiers malformés du genre qui faisait planter les analyseurs GGUF. Elle refuse aussi un modèle de chat intégré qui
cherche à atteindre du code, par exemple `__globals__` ou `popen` : c’est le schéma d’évasion du bac à sable Jinja de
CVE-2024-34359.

La vérification ne charge pas le modèle dans un moteur. Un chargement d’essai dans un bac à sable est prévu.

## Accès à l’administration et journal

- **Adresses autorisées.** `/admin` et tous les appels d’opérateur peuvent être limités à une liste d’adresses ou de
  réseaux définie sur `/admin`. Une liste vide signifie n’importe quelle adresse. La liste garde toujours l’adresse de
  la personne qui l’enregistre.
- **Journal.** Les approbations, décisions de vente, réglages, placements et suppressions sont journalisés avec
  l’heure et l’adresse, et le journal est affiché sur `/admin`.

## Ce qui protège un fournisseur qui accepte des placements (agent 0.2.3)

- **Seulement l’entrepôt de ce hub.** L’agent n’accepte un placement que s’il est signé par la clé d’entrepôt fixée
  dans sa compilation, et seulement depuis l’hôte même de ce relais. Les clés et adresses d’entrepôt que le
  propriétaire liste dans les réglages de l’agent ne comptent plus. Les agents jusqu’à la 0.2.2 les acceptaient
  encore.
- **Notre modèle de chat.** L’entrepôt détecte la famille de modèle de chat (ChatML, Llama 3, Mistral, Gemma) et la
  signe dans le manifeste. L’agent crée le modèle avec son propre modèle de chat vérifié, si bien que celui intégré au
  fichier n’est jamais utilisé. Une famille inconnue est refusée. Un Ollama récent peut encore choisir le modèle de chat
  intégré au GGUF plutôt que celui du modèle (constaté sur 0.40.22). Les installateurs isolés démarrent donc le moteur
  avec `OLLAMA_GO_TEMPLATE=1`, et depuis la 0.2.5 l’agent demande au moteur quel modèle de chat il a choisi
  (`/api/show`, `template_source`). Si ce n’est pas le nôtre, il retire le modèle.
- **Qwen3 et Qwen3.5** (agent 0.2.10 ou plus récent). Un modèle de chat ChatML capable de raisonner dans un bloc
  `<think>` forme sa propre famille, `qwen3`. Le modèle de l’agent ouvre la réponse par un bloc `<think>` vide, la
  manière de Qwen lui-même de couper le raisonnement : sans lui, Qwen3.5-9B a passé 200 jetons à raisonner avant une
  réponse d’un mot. Les agents plus anciens refusent cette famille.
- **Appels d’outils sur Qwen3.5** (agent 0.2.14 ou plus récent). Le modèle de chat `qwen3` propose les outils sous la
  forme qu’utilise le modèle de chat propre à Qwen3.5 (`<tool_call><function=…><parameter=…>`), et le modèle est créé
  avec l’analyseur intégré `qwen3.5` d’Ollama, qui renvoie les appels sous forme de `tool_calls` OpenAI. Cet analyseur
  est du code d’Ollama ; rien ne vient du fichier. Le moteur indique alors `template_source: parser`, et l’agent ne
  l’accepte qu’avec exactement cet analyseur et sans moteur de rendu. Chaque requête de chat vers ce modèle part avec
  `reasoning_effort: "none"`. Sans cela, l’analyseur classe la réponse comme raisonnement et le contenu revient vide.
  Pour la même raison, le modèle ne répond que sur `/v1/chat/completions`. Avant de l’annoncer, l’agent lui propose un
  outil et attend l’appel. Les modèles placés par 0.2.10–0.2.13 sont recréés avec le nouveau modèle de chat au
  démarrage de 0.2.14, à partir des poids que le moteur détient déjà ; rien n’est téléchargé. Avant 0.2.14, le modèle de
  chat n’avait pas de section d’outils, le moteur ne déclarait pas la prise en charge des outils et les étapes des
  agents ne trouvaient aucune offre. Un modèle de chat ChatML avec raisonnement sans la forme XML des outils est nommé
  `qwen3-plain` par le magasin et garde l’ancien modèle de chat, sans outils.
- **Un modèle de chat placé reste chargé** (agent 0.2.11 ou plus récent). Avec Ollama, l’agent charge le modèle de
  chat placé le plus récent quand aucun n’est chargé et, en attendant des acheteurs, le redemande une fois par minute,
  pour qu’Ollama relance son propre minuteur keep-alive au lieu de le décharger. Qwen3.5-9B à froid a mis 50 s à se
  charger sur un M4, plus que n’attendent certains clients. Fournisseur en pause ou hors de ses heures, l’agent cesse de
  le demander et Ollama libère la mémoire comme avant. Le `-warm-model` du propriétaire a la priorité. Depuis 0.2.12, un
  modèle d’embeddings placé en mémoire n’empêche plus de recharger le modèle de chat : sur un petit GPU, une requête
  d’embedding peut évincer le modèle de chat, et l’agent le recharge.
- **Les modèles d’embeddings placés restent eux aussi chargés** (agent 0.2.14 ou plus récent). Une fois le modèle de
  chat en mémoire, l’agent charge à côté chaque modèle d’embeddings placé et le redemande une fois par minute au repos.
  Chaque chargement à froid sur le M4 du propriétaire compilait les shaders Metal pendant 36 à 68 s. La vérification de
  HESTIA abandonne après 12 s, et Ollama abandonne alors le chargement : un modèle d’embeddings déchargé après inactivité
  ne revenait jamais de lui-même. Si son chargement évince le modèle de chat (un GPU qui n’en tient qu’un des deux),
  l’agent cesse de le charger à l’avance pendant une heure.
- **Contexte des modèles de chat placés** (agent 0.2.15 ou plus récent). Quand rien ne le fixe, Ollama choisit le
  contexte d’un modèle d’après la mémoire totale du GPU : 4096 jetons sous 23 Gio, si bien que le M4 du propriétaire et
  le portable RTX 4060 servaient Qwen3.5-9B avec 4096, trop peu pour une boucle d’outils. L’agent écrit désormais
  `num_ctx` dans chaque modèle de chat placé, au placement et à son démarrage : le plus grand de 32768, 16384 et 8192
  pour lequel le modèle a été entraîné et dont le cache K/V tient dans la mémoire du GPU avec les poids de tous les
  modèles placés et 0,75 Gio pour le moteur (toute la mémoire d’une carte dédiée ; sur un Mac, les 75 % de la mémoire
  unifiée que le GPU peut réserver). La taille du cache vient du `model_info` du moteur : Qwen3.5 ne le garde que dans
  une couche sur quatre, donc 32K coûte 1 Gio et tient sur le portable de 8 Go à côté de nomic. Si rien ne tient, le
  choix du moteur reste.
- **Les chargements sont attendus** (agent 0.2.15 ou plus récent). L’agent attend jusqu’à 30 minutes un chargement
  qu’il a demandé. Avec une limite de 5 minutes, un Mac très chargé abandonnait pendant la compilation des shaders
  Metal, Ollama laissait tourner le chargement abandonné, et l’essai suivant en lançait un autre.
- **Téléchargements sur quatre connexions** (agent 0.2.13 ou plus récent ; 0.2.12 échouait sur HTTP/2). Un fichier de 64 Mo ou plus arrive par quatre
  connexions HTTP/1.1 à la fois, chacune avec sa propre plage d’octets. Un fichier d’état à côté du `.part` note où en
  est chaque plage : après une coupure ou un redémarrage, chaque plage reprend là où elle s’était arrêtée et réessaie
  d’elle-même. À la fin, le SHA-256 du fichier entier est comparé au manifeste signé. Un seul flux vers une connexion
  domestique allait bien en dessous de la ligne : Qwen3.5-9B est arrivé à 0,81 Mo/s sur un Mac et à 0,45 Mo/s sur un
  portable Windows. Un fichier `.part` laissé par un agent plus ancien est conservé.
- **Modèles d’embeddings** (agent 0.2.9 ou plus récent). Le dépôt signe le type sous lequel le modèle a été approuvé.
  Un modèle d’embeddings ne converse pas : il n’a pas de modèle de conversation et son manifeste ne peut pas en nommer un.
  Avant de l’annoncer, l’agent demande au moteur un embedding au lieu d’un jeton et l’annonce comme modèle d’embeddings.
  Les agents antérieurs à 0.2.12 ne lisaient que 4 Ko de cette réponse. nomic-embed-text-v1.5 répond par 768 nombres,
  environ 15 Ko : ces agents retiraient donc le modèle. Placez les modèles d’embeddings sur 0.2.12 ou plus récent.
- **Version minimale du moteur.** Les placements ne tournent que sur Ollama 0.17.1 ou plus récent : la CVE-2026-7482,
  une lecture hors limites du tas lors de l’analyse des tenseurs GGUF, y est corrigée, et la 0.1.46 a corrigé la
  CVE-2024-39720. Aucun placement sur LM Studio. L’agent ne peut pas vérifier son runtime llama.cpp, et les CVE
  récentes de l’analyseur GGUF de llama.cpp (CVE-2026-131828, CVE-2026-131830) n’indiquent aucune version corrigée. La
  vérification de structure de l’entrepôt arrête d’abord cette classe de défauts.
- **Fichiers.** Aucun chemin absolu ni avec `..`. Chaque fichier doit atterrir dans le dossier de son modèle. Il y a
  des plafonds de 64 Go par fichier et de 128 Go par modèle.
- **Plantages.** L’agent demande un jeton avant d’annoncer un modèle placé. Un modèle que le moteur ne peut pas
  exécuter est retiré aussitôt. Un plantage pendant le service d’un modèle placé retire le placement et le signale au
  relais.
- **Installations isolées, chacune en une commande.**

  | Système | Ce qui tourne et où | Niveau |
  |---|---|---|
  | Linux | services systemd sous des comptes créés par systemd (`user`) | un compte séparé plus un bac à sable de fichiers et de périphériques |
  | macOS | moteur et agent dans un bac à sable dans votre compte (`sandbox`) | à peu près un compte séparé, plus faible qu’une VM |
  | Windows | un service sous son propre compte virtuel, avec un SID à écriture restreinte et une règle de pare-feu (`user`) | un compte séparé |

  Aucune ne touche à votre propre Ollama, LM Studio, WSL ou Docker. Voir [isolated-provider.md](isolated-provider.md)
  (en anglais).

## Qui signe un modèle placé (agent 0.2.4)

Deux signatures, depuis deux endroits :

1. **L’entrepôt** vérifie les fichiers auprès de Hugging Face, contrôle la structure GGUF et signe le manifeste avec sa
   propre clé. Cette clé est sur le serveur. Après l’approbation d’un administrateur et ces contrôles, le modèle est
   **en attente de signature**. Le relais ne place rien qui soit en attente de signature.
2. **Le propriétaire** signe sur son propre Mac, avec une clé de signature des modèles qui n’existe que là et dans une
   copie de sauvegarde sur le disque du propriétaire. La commande `dynamis-store sign`
   ([clients/store-sign](../clients/store-sign/README.md)) :
   - liste les modèles en attente (dépôt, commit, taille, SHA-256 de chaque fichier, licence, famille de modèle de chat,
     contrôle de structure) ;
   - déduit tout des octets signés par l’entrepôt, et non de ce que dit le serveur ;
   - vérifie chaque fichier auprès de Hugging Face directement depuis le Mac, au commit du manifeste : elle compare le
     SHA-256 et la taille LFS, et télécharge et hache les petits fichiers. Le moindre écart, un fichier absent, une
     autre licence sur la fiche du modèle, l’absence de famille de modèle de chat ou de contrôle de structure empêche la
     signature ;
   - demande o/n pour chaque modèle et envoie la signature par le point d’administration authentifié du relais.

L’agent 0.2.4 ne place un modèle qu’avec les deux signatures. La clé publique du propriétaire est fixée dans la
compilation de l’agent, et la version elle-même est signée avec la clé de version hors ligne du propriétaire. La
signature de l’entrepôt seule ne suffit plus.

**Ce qu’un serveur compromis peut encore faire :**
- refuser, retarder ou retirer des placements, et voir quel fournisseur sert quel modèle ;
- lire les requêtes du niveau provider-visible pendant qu’il les achemine, comme avant. Les requêtes scellées restent
  scellées ;
- placer sur les agents 0.2.3 et antérieurs tout ce que sa propre clé signe, car ces agents ne vérifient que la clé de
  l’entrepôt. Les fournisseurs doivent passer à 0.2.4 ;
- cacher la liste de révocation du propriétaire aux agents qui ne l’ont jamais reçue. Les agents 0.2.12 et plus récents
  gardent chaque entrée reçue : un serveur ne peut pas leur reprendre une révocation.

**Ce qu’il ne peut pas faire avec l’agent 0.2.4 :**
- faire exécuter à un fournisseur un modèle, un fichier ou une liste de fichiers que le propriétaire n’a pas signés :
  le SHA-256 de chaque fichier est dans le manifeste signé et l’agent vérifie chacun ;
- changer la famille de modèle de chat, le commit source ou la licence d’un modèle signé ;
- contrefaire la signature du propriétaire : la clé n’est sur aucun serveur ;
- remplacer l’agent : les versions sont signées avec la clé de version hors ligne.

## Reprendre une signature (agent 0.2.12)

Le propriétaire révoque avec la même clé hors ligne :
- `dynamis-store revoke -model ID -reason TEXTE` révoque la version actuelle du modèle ;
- `-model ID -digest sha256:…` révoque une version donnée ;
- `-key owner-…` révoque tous les modèles signés par cette clé (une clé perdue, par exemple).

La commande lit la liste actuelle du relais et la vérifie avec les clés épinglées du propriétaire. Elle ajoute ensuite
l’entrée sous un numéro de série plus élevé, demande o/n, signe toute la liste sur le Mac et la remet au point d’accès
d’administration du relais. Le message signé est `dynamis-owner-revocation/1\n` suivi des octets exacts de la liste.

**Ce qui se passe ensuite :**
- **Le relais** (`POST /v1/operator/revocations`) n’accepte une liste que si la signature est valide, que son numéro de
  série est plus élevé et qu’elle reprend toutes les entrées précédentes. Une révocation ne se reprend pas.
- Le relais refuse les nouveaux placements que la liste couvre et retire ceux déjà faits. Il envoie la liste à chaque
  agent connecté, et à chaque agent qui se connecte.
- Tout le monde peut lire la liste, à côté des clés épinglées, sur `GET /v1/owner/revocations`.
- **Les agents 0.2.12 et plus récents** vérifient la signature avec les clés du propriétaire épinglées dans leur build
  et gardent chaque entrée dans `revocations.json`. Ils refusent un placement couvert par la liste, avant le
  téléchargement et à nouveau avant de l’annoncer.
- Ils suppriment du moteur et du disque les modèles placés que la liste couvre. Un modèle placé avant 0.2.12 n’a pas de
  clé enregistrée : une révocation de clé le supprime aussi.
- **Les agents plus anciens** ignorent la liste. Le retrait du relais enlève quand même leurs modèles, mais ils
  accepteraient à nouveau la même version d’un serveur qui ignore la liste.

## Niveaux de confidentialité

Inchangés ; voir [private-models.md](private-models.md) (en anglais).
- **provider-visible :** le fournisseur peut lire les requêtes qu’il traite.
- **Scellé de bout en bout :** le relais ne peut pas lire la requête, le fournisseur le peut.
- **confidential :** une VM AMD SEV-SNP attestée avec un GPU NVIDIA de calcul confidentiel. Aucun fournisseur n’a
  encore ce niveau.

## La page d’administration

`https://<relais>/admin`, protégée par le mot de passe de l’opérateur. L’opérateur définit lui-même le mot de passe
dans les réglages d’opérateur du relais (`DYNAMIS_ADMIN_PASSWORD`).

- **Fournisseurs :** faire confiance à un GPU (il entre ainsi dans l’écosystème) et choisir qui peut l’utiliser.
- **Modèles :** inspecter, approuver et suivre un téléchargement ; supprimer un modèle de l’entrepôt.
- **Placements :** placer un modèle sur un GPU de l’écosystème qui accepte les placements, suivre son état, le retirer.
  Pendant le téléchargement, sa ligne montre une barre de progression, la part arrivée du total, la vitesse sur la
  dernière minute et le temps restant, et se met à jour toutes les 5 s. Un placement échoué affiche son erreur.
