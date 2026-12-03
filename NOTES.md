# Notes du projet

## Historique des décisions
- **2026-12-02** — Le plan complet de départ (`SPEC_v1_complet.md`, `PLAN_v1_complet.md` :
  filtres anti-rug, analyse IA, pépites…) est **mis de côté**. Le propriétaire veut
  d'abord un bot simple, centré sur les devs.
- **2026-12-02** — v1 de `devwatch` :
  - `logsSubscribe` sur chaque wallet suivi ;
  - détection des envois vers un wallet neuf ;
  - détection des créations (PumpPortal + transactions) ;
  - une seule alerte par token, commandes Telegram, historique via GeckoTerminal.
- **2026-12-02** — GeckoTerminal est retenu pour les ATH (le propriétaire est d'accord).
  GMGN n'a pas d'API publique, DexScreener n'a pas d'historique, Birdeye est trop limité
  en gratuit. L'API non officielle de pump.fun n'est pas utilisée.
- **2026-12-02** — Mise à jour automatique (24 h) des ATH des tokens récents des devs.
- **2026-12-02** — **Restructuration multi-chaînes** : le cœur (`core.py`) ne connaît plus
  Solana. Chaque chaîne est un adaptateur (`devwatch/chains/base.py`). Les devs ont une
  *famille* d'adresse (solana / evm) ; les liens, tokens et alertes ont une *chaîne*.
  La base passe en schéma v2, avec migration automatique depuis la v1.
- **2026-12-02** — Tests sur le **vrai réseau** (RPC public Solana, depuis le conteneur) :
  - **Bug critique corrigé** : Solana utilise des transactions « version 1 » (11 sur 12
    chez pump.fun). Il faut `maxSupportedTransactionVersion: 1`, sinon l'API refuse.
  - **Amélioration** : un financement peut passer par un intermédiaire dans la même
    transaction (A → B → C, vu en vrai). `extract_sol_flows` relie C, pas B.
  - La création pump.fun actuelle s'appelle `CreateV2` et utilise Token-2022 ; elle est
    bien détectée (log `InitializeMint2`).
  - Test de bout en bout sur un wallet d'exchange actif : notification → tri →
    transaction → wallet neuf → lien → nouveau wallet surveillé. Tout fonctionne.
  - Observation : la plupart des créations pump.fun viennent de robots qui lancent en
    série (toujours les mêmes wallets).
- **2026-12-02** — Ajouts :
  - suivi après alerte (×2/×5/×10, chute de 80 % depuis le plus haut, ventes du dev
    50/95 %), via DexScreener et le solde du créateur ;
  - commandes `/stats <wallet>` (en arrière-plan) et `/suivi` ;
  - RPC public Solana en secours s'il n'y a pas de clé Helius ;
  - compteurs de transactions reçues et analysées dans `/status`.

- **2026-12-02** — **Découverte automatique des bons devs** (`discovery.py`) :
  - candidats : tokens pump.fun à plus de 1 M$ (GeckoTerminal, pools tendance + PumpSwap) ;
  - créateur lu dans le compte bonding curve (`solana_pda.py`, calcul de l'adresse en pur
    Python, vérifié contre DexScreener) ;
  - **Découverte sur données réelles** : le compte fait 206 octets. La position 49 contient le
    *créateur déclaré* (qui touche les frais ; c'est aussi le `developer_address` de
    GeckoTerminal), qui diffère du signataire dans 2 cas sur 11. La position 174 contient le
    *déployeur* (le signataire, 8 cas sur 8). Les deux sont examinés ;
  - le token de départ compte toujours dans l'historique (bug réel corrigé : la création
    était trop ancienne pour apparaître dans les 150 dernières transactions) ;
  - historique : 1 000 transactions par défaut (au lieu de 300) ;
  - test réel : créateurs de CATE (ATH ~121 M$) et ANSEM (ATH ~422 M$) trouvés. Ces ATH ont
    été vérifiés : ce ne sont pas des mèches de bougies.
  - Les robots qui lancent en série (plus de 30 tokens dans l'historique récent) sont écartés.

- **2026-12-03** — Nouvel environnement cloud « kjk » (approuvé par le propriétaire) : accès aux
  RPC EVM publics et à PumpPortal pour les tests en direct.
- **2026-12-03** — **Adaptateur EVM** (`chains/evm.py`, `chains/evm_tx.py`) pour Ethereum,
  Robinhood Chain et Elysium :
  - mesuré : ~10 blocs/s sur Robinhood et Elysium. Lire tous les blocs coûterait des dizaines
    de Go par jour, donc on **interroge le nonce** de chaque wallet suivi (une requête groupée
    toutes les 4 à 6 s). Quand il augmente, une recherche dichotomique retrouve le bloc et on
    ne lit que lui ;
  - historique d'état disponible sur les RPC publics : Ethereum ~100 blocs, Robinhood plusieurs
    milliers, Elysium plus de 20 000. C'est largement suffisant ;
  - chain ID confirmés : Robinhood 4663, **Elysium 99901**. GeckoTerminal : eth / robinhood /
    elysium ; DexScreener : ethereum / robinhood / elysium ; explorateur Robinhood :
    robinhoodchain.blockscout.com ; Elysium : aucun explorateur public trouvé ;
  - création = contrat qui n'existait pas au bloc précédent et qui est un ERC-20, que ce soit
    un déploiement direct ou un launchpad (« factory »). Testé sur de vraies créations :
    Elysium 3/3 (launchpad 0x38d3…cd15), Robinhood 3/3 (2 launchpads + 1 déploiement direct) ;
  - financement : envoi direct d'ETH ou de HYPE vers un wallet sans code et avec un nonce ≤ 3.
    Testé en réel sur Ethereum : 19 transactions, 3 wallets neufs reliés, refus corrects ;
  - surveillance en direct testée : 43 transactions détectées sur Elysium et 41 sur Robinhood
    en 1 minute.
- **2026-12-03** — **Tokens lancés « au nom » d'un dev suivi** (pump.fun) : PumpPortal donne
  `bondingCurveKey`. Toutes les 30 s, un seul `getMultipleAccounts` lit les bonding curves des
  créations dont le signataire n'est pas suivi ; si le créateur déclaré (position 49) est
  suivi, on alerte. Test réel : 15 créations en 1 requête, 1 lancée au nom d'un autre, alerte
  OK ; la position 174 = signataire PumpPortal dans 15 cas sur 15.
- Messages PumpPortal réels vérifiés : les champs utilisés par le bot sont corrects, et les
  créations letsbonk (`pool: bonk`) arrivent aussi.

- **2026-12-03** — Elysium abandonné (décision du propriétaire). Code EVM générique conservé.
- **2026-12-03** — **Bug** : `.gitignore` ignorait `tests/data/` (motif `data/`), donc les vraies
  transactions de test n'étaient pas sur GitHub. Corrigé (`/data/`). Vérifié sur une copie neuve.
- **2026-12-03** — Test en direct de 15 min (bot complet, lanceurs en série réels) : 8 alertes,
  0 erreur. Bugs trouvés et corrigés :
  - **PumpPortal donne parfois une mauvaise adresse de token** : pour les lancements pump.fun cotés
    en WBTC, `mint` = l'adresse du WBTC. Le bot a alerté sur le WBTC (« ×10 », mcap 201 M$).
    Correction : la bonding curve se calcule à partir du mint ; si elle ne correspond pas, on relit
    la transaction. Les monnaies de cotation (SOL, USDC, USDT, WBTC) ne sont jamais alertées ;
  - tokens « (sans nom) » quand l'alerte vient du RPC sans Helius : nom et ticker sont maintenant
    lus sur la chaîne (extension Token-2022 ou compte Metaplex, en 1 requête), avec getAsset en
    secours ;
  - suivi bruité : ×10 en 30 s depuis 2 k$, « −85 % » de 2 k$ à 290 $. Les multiples se comptent
    maintenant depuis au moins 10 k$ (`followup.min_ref_mcap_usd`), et les chutes ne sont annoncées
    que si le token a atteint ce seuil.
- **2026-12-03** — Robustesse :
  - file d'attente Telegram persistante (table `outbox`), renvoi toutes les 60 s, abandon après 24 h ;
  - messages longs découpés sans couper de balise ; renvoi en texte brut si le HTML est refusé ;
  - PumpPortal : reconnexion si aucun message pendant 3 min (connexion « muette ») ;
  - alarme Telegram si un flux (WS Solana, PumpPortal, RPC EVM) est coupé plus de 5 min, et
    message quand il est rétabli ;
  - EVM : un wallet tout juste relié qui crée son token avant la vérification suivante était raté.
    Le nonce relevé au moment du lien sert maintenant de référence (le test échoue sans la
    correction, ce qui a été vérifié) ;
  - `ignore_destinations` insensible à la casse ; statistiques du dev recalculées après une alerte.
- **2026-12-03** — Nouveautés :
  - récap quotidien (21 h, `/recap`), fiche d'un dev (`/dev <wallet>`) ;
  - `python -m devwatch check` : vérifie toute l'installation (✅/⚠️/❌ avec la solution) ;
    erreur claire si `config.yaml` est mal écrit ;
  - regroupement des lanceurs en série : au-delà de 3 alertes en 1 h pour un même dev, un seul
    message 🔁, le reste dans `/recap`, sans suivi. Base en schéma v3 (colonne `muted`) ;
  - boutons sous les alertes : fiche, historique, ne plus suivre (avec confirmation) ;
  - `/export` : liste des devs au format `devs.yaml` (sauvegarde) ;
  - `/stats` sur une adresse 0x explique que l'historique EVM n'existe pas encore ;
  - Dockerfile (**non testé** : pas de service Docker dans le conteneur).
- **2026-12-03** — 2ᵉ test réel de 12 min avec toutes les corrections : 13 alertes, 0 erreur,
  0 token sans nom, 2 regroupements, suivi cohérent.

- **2026-12-03** — Passe qualité :
  - `ruff` (config dans `pyproject.toml`) : 0 problème. **Bug trouvé** : les tâches de traitement
    des transactions Solana n'étaient pas référencées, donc Python pouvait les supprimer en cours
    de route ;
  - couverture des tests de 66 % à 77 % : websocket Solana testé contre un faux serveur local
    (reconnexion, réabonnement), clients HTTP avec `httpx.MockTransport`, commande `check`,
    point d'entrée ;
  - sécurité : les métadonnées (adresse choisie par le créateur du token) ne sont jamais lues
    depuis une adresse locale ou privée, même après une redirection, et la durée totale est limitée ;
  - le `pip` du `.venv` du conteneur pointe vers l'ancien dossier `memebot` : utiliser
    `.venv/bin/python -m pip`.
- **2026-12-03** — **Signal « lancement probable »** : les financements d'un même dev sont regroupés
  pendant `funding.group_window_s` (45 s). Plusieurs wallets neufs = un seul message 🚀. Les wallets
  sont surveillés tout de suite, seule la notification attend.
- **2026-12-03** — Test réel du bot complet sur l'EVM (6 min) : chaîne de financement à 2 sauts sur
  Ethereum suivie en direct ; 429 du RPC public Robinhood sur des wallets très actifs, gérés par les
  nouvelles tentatives. `max_rps` de Robinhood baissé à 6.

- **2026-12-03** — **Bug réel important** : le tri rapide des logs ne reconnaissait une création que
  par la ligne « InitializeMint ». L'ancien format pump.fun (« Create », token classique + Metaplex)
  ne l'écrit pas : ces créations n'étaient pas vues via le RPC (seulement via PumpPortal).
  Le tri accepte maintenant `Instruction: Create…`, `InitializeMint`, `Initialize`, `InitializeV2`.
  Vérifié sur toutes les vraies transactions de `tests/data/` (pas de faux positif sur les trades).
- **2026-12-03** — Test « histoire réelle complète » : vrai financement ABNL41… → 9uEVsj…, puis vraie
  création A4GrPb… par 9uEVsj… → alerte « nouveau wallet probable ». Test EVM complet de 6 min :
  5 wallets neufs reliés (dont une chaîne à 2 sauts), 0 erreur.
- **2026-12-03** — Vraie création letsbonk capturée (`tests/data/real_create_letsbonk.json`). **PumpPortal
  est faux pour letsbonk** : `mint` = une monnaie de cotation, `traderPublicKey` = une adresse absente
  de la transaction, achat initial et mcap absurdes. Correction : pour les pools autres que pump, on
  relit toujours la transaction, le dev suivi doit l'avoir signée, on prend le vrai token et on
  n'affiche pas les chiffres de PumpPortal. La surveillance directe du wallet (RPC) détecte bien la
  création letsbonk (testé sur la vraie transaction).

- **2026-12-03** — **Alertes instantanées** (`alert.instant: true`) : l'alerte part sans attendre les
  métadonnées (IPFS peut prendre plusieurs secondes), puis le message Telegram est complété
  (`editMessageText`) avec la description et les liens. Les notifications de financement en attente
  de regroupement sont envoyées à l'arrêt du bot.

- **2026-12-03** — **`/qui <token>`** : retrouve qui a lancé un token (pump.fun : bonding curve ;
  sinon `developer_address` de GeckoTerminal ; EVM : recherche sur la chaîne du bloc où le contrat
  apparaît, limitée à l'historique du RPC public), analyse son historique (comme la découverte) et
  propose un bouton « ➕ Suivre ce dev ». Testé en réel : CATE (Solana), 4/4 tokens Robinhood récents.
  GeckoTerminal ne donne pas toujours `developer_address` (vide pour PEPE et des tokens Robinhood).

- **2026-12-03** — **Score et performance des devs** (`performance.py`) : résultat réel des alertes
  passées (multiple atteint mesuré depuis `min_ref_mcap_usd`, effondrements, ventes du dev), score
  0-100 expliqué (historique 60 pts, résultats 40 pts, malus si le dev revend tout). Affiché dans les
  alertes (alertes PASSÉES seulement), `/dev`, `/devs` (triés). **Bilan hebdomadaire** (dimanche avec
  le récap, `/semaine`) : meilleures alertes, classement, suggestions « à ne plus suivre » (3 alertes
  ou plus en 30 j sans ×2) avec bouton.

## État
- 133 tests automatiques OK, `ruff` propre, couverture 77 % (dont des données réelles Solana et EVM dans `tests/data/`).
- Testé en direct : financements Solana et EVM, créations EVM, PumpPortal, créateur déclaré.
- **Pas encore testé avec la clé Helius ni avec un vrai bot Telegram** : à faire sur le Mac
  du propriétaire.

## Multi-chaînes : ce qu'on sait (recherche du 2026-12-02)
- **Ethereum**, **Robinhood Chain** et **Elysium** sont tous EVM, donc **un seul adaptateur
  EVM** avec un réglage par chaîne.
  - Robinhood Chain : L2 Arbitrum Orbit, gas en ETH, mainnet depuis le 1er juillet 2026,
    chain ID 4663, RPC public `https://rpc.mainnet.chain.robinhood.com` (limité).
  - Elysium (Kinetiq) : L2 Arbitrum Orbit qui règle sur HyperEVM, gas en HYPE, mainnet
    public depuis le 9 novembre 2026, blocs d'environ 0,1 s. QuickNode donne le RPC
    `https://rpc.elysium.kinetiq.xyz` et le chain ID 99901 (**à vérifier** sur la doc Kinetiq,
    les sources se contredisent).
- Difficultés prévues pour l'EVM :
  - les envois d'ETH ou de HYPE n'émettent pas de logs : il faut lire chaque bloc
    (`eth_getBlockByNumber` avec les transactions) et filtrer par expéditeur. C'est lourd
    sur Elysium (10 blocs/s) avec un RPC public ;
  - la création de token se voit soit comme un déploiement de contrat (`to = null`) par le
    wallet suivi, soit comme un événement de la « factory » d'un launchpad ;
  - wallet neuf = `eth_getTransactionCount` (nonce) proche de 0, mais un wallet qui
    a seulement *reçu* a un nonce de 0 : c'est ce qu'on veut ;
  - sources gratuites à évaluer : RPC publics, offres gratuites Alchemy / QuickNode /
    Chainstack, Etherscan API V2 (multi-chaînes ?), GeckoTerminal / DexScreener pour les
    identifiants de réseau.

## Idées en attente (par priorité)
0. Tester le Dockerfile sur une machine avec Docker.
1. EVM : historique d'un dev (`/stats`) et découverte automatique. Piste : GeckoTerminal donne
   `developer_address` sur les nouveaux tokens ; Blockscout (Robinhood) a une API, mais il faut
   une clé gratuite. EVM : suivre aussi le prix de l'ETH et du HYPE pour la mcap en $.
2. EVM : envois qui passent par un contrat (multisend, bridge) : non détectés.
2b. Découverte : partir aussi des tokens dont l'ATH (et pas seulement la mcap actuelle) dépasse
   1 M$ ; GeckoTerminal donne `developer_address` sur toutes les chaînes, ce qui sera utile pour l'EVM.
3. Liste d'exchanges connus : un dev qui retire depuis un exchange vers un wallet neuf est
   aujourd'hui invisible. On pourrait au moins le signaler si le retrait a lieu juste avant
   une création… (difficile).
4. Dockerfile pour un VPS.
