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

## État
- 65 tests automatiques OK (dont des données réelles Solana et EVM dans `tests/data/`).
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
