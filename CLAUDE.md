# Consignes pour Claude

- Le propriétaire est francophone et débutant en programmation : réponses, messages
  Telegram, logs, README et commentaires en **français simple**.
- Lire `NOTES.md` au début de chaque session : décisions prises, état, idées en attente.
  Le mettre à jour à la fin de chaque changement.
- Projet : `devwatch` (Python, asyncio, SQLite). Alerte Telegram quand un dev suivi,
  ou un wallet neuf qu'il a financé, crée un token Solana. Pas d'analyse de token, pas d'IA.
- Uniquement des API gratuites. Toute source payante doit être proposée au
  propriétaire avant d'être ajoutée.
- Tous les réglages dans `config.yaml`, les secrets dans `.env` (jamais commité).
- Tests : `.venv/bin/python -m pytest` (données simulées, aucun appel réseau). Ajouter un
  test pour chaque nouveau comportement.
- Un commit par amélioration qui fonctionne, puis push sur `main`.
- Ce conteneur ne peut pas joindre `pumpportal.fun`, et il n'a pas de clé Helius :
  les tests en direct se font sur le Mac du propriétaire. Il faut lui donner les commandes.
