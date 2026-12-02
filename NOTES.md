# Notes du projet

## Historique des décisions
- **2026-12-02** — Le plan complet de départ (`SPEC_v1_complet.md`, `PLAN_v1_complet.md` :
  filtres anti-rug, analyse IA, pépites…) est **mis de côté**. Le propriétaire veut
  d'abord un bot simple, centré sur les devs.
- **2026-12-02** — v1 de `devwatch` :
  - Helius `logsSubscribe` sur chaque wallet suivi ;
  - détection des envois de SOL vers un wallet neuf (≥ 0,3 SOL, ≤ 3 transactions,
    2 sauts maximum, surveillance pendant 30 j) ;
  - détection des créations : PumpPortal `subscribeNewToken` et transactions Helius
    (`InitializeMint`) ;
  - une seule alerte par token ;
  - commandes Telegram, historique des devs (`stats`) via Helius + GeckoTerminal.
- **2026-12-02** — L'API non officielle de pump.fun n'est **pas** utilisée : son
  accès a été refusé depuis le conteneur, et elle n'est pas fiable.
- **2026-12-02** — Ajout de la mise à jour automatique (toutes les 24 h) de l'ATH des
  tokens récents des devs suivis. GeckoTerminal n'indexe pas les tokens tout juste créés.

## État
- Tests automatiques : OK.
- **Jamais testé en direct** (il faut la clé Helius et le Mac du propriétaire).
  À faire en premier : `test-alert`, puis un vrai `run` avec 1 ou 2 devs.

## Idées en attente (à proposer au propriétaire)
- Découverte automatique des bons devs : partir des plus gros succès récents et
  retrouver leur créateur.
- Commande Telegram `/stats <wallet>` pour calculer l'historique sans passer par le terminal.
- Suivi après alerte : le dev vend, rug, ×2 / ×5 / ×10.
- Liste d'exchanges connus à ignorer par défaut (`ignore_destinations`).
- Dockerfile pour un VPS.
