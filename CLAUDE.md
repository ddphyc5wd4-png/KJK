# Consignes pour Claude

- Le propriétaire est francophone et débutant en programmation : réponses, messages
  Telegram, logs, README et commentaires en **français simple**.
- Lire `NOTES.md` au début de chaque session : décisions prises, état, idées en attente.
  Le mettre à jour à la fin de chaque changement.
- Projet : `devwatch` (Python, asyncio, SQLite). Alerte Telegram quand un dev suivi,
  ou un wallet neuf qu'il a financé, crée un token sur **Solana uniquement**.
  Elysium, puis Ethereum et Robinhood Chain ont été retirés à la demande du propriétaire
  (le code EVM existe dans l'historique git, commit e8df2af, si besoin un jour). Pas d'analyse de token, pas d'IA.
- Uniquement des API gratuites. Toute source payante doit être proposée au
  propriétaire avant d'être ajoutée.
- Tous les réglages dans `config.yaml`, les secrets dans `.env` (jamais commité).
- Tests : `.venv/bin/python -m pytest` (données simulées, aucun appel réseau). Ajouter un
  test pour chaque nouveau comportement.
- Un commit par amélioration qui fonctionne, puis push sur `main`.
- L'environnement cloud « kjk » autorise : RPC public Solana, PumpPortal, DexScreener,
  GeckoTerminal, CoinGecko (et des RPC EVM, inutilisés désormais). On peut donc
  tester en direct depuis le conteneur (sans clé Helius : RPC public Solana). Les scripts de
  test en direct ne vont pas dans le dépôt (scratchpad).
- Pas de clé Helius ni de bot Telegram ici : ces tests-là se font sur le Mac du
  propriétaire, et il faut lui donner les commandes.
