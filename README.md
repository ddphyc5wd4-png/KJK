# devwatch — alertes quand un dev suivi lance un token

Le programme surveille une liste de wallets Solana : des devs qui ont déjà lancé
de bons coins, ou des personnalités connues. Dès que l'un d'eux crée un token,
tu reçois un message Telegram avec :

- le **nom**, le **ticker**, le **contrat**, la plateforme, la description, les
  liens du projet (site, X, Telegram), l'achat du dev à la création et la mcap
  de départ ;
- les **infos sur le dev** : son nom, sa catégorie (personnalité connue / dev
  connu), tes notes, son historique (nombre de tokens, combien au-dessus de
  1 M$ d'ATH, moyenne et meilleur ATH, ses meilleurs tokens passés).

**Le point clé : les changements de wallet.** Un dev connu crée souvent ses
tokens depuis un wallet neuf, pour ne pas être reconnu. Le programme surveille
donc aussi les **envois de SOL** des devs suivis. Dès qu'un dev finance un
wallet neuf, ce wallet est enregistré et surveillé à son tour (sur 2 sauts au
maximum). Quand il crée un token, l'alerte part tout de suite, avec la mention
« ⚠️ Nouveau wallet probable de X ». Tu reçois aussi un petit message
« 👀 X vient de financer un wallet neuf » au moment du financement.

Il n'y a **aucune analyse du token** (pas de filtre, pas d'IA) : seulement les devs.

**Après l'alerte**, le token est suivi pendant 7 jours. Tu reçois un message si :
- sa mcap fait ×2, ×5 ou ×10 depuis l'alerte (📈) ;
- il chute de 80 % depuis son plus haut, ce qui signale un rug probable (📉) ;
- le dev vend 50 %, puis 95 % de ses tokens (🔻).

**Découverte automatique des bons devs** : deux fois par jour, le bot regarde les tokens
pump.fun qui valent plus de 1 M$ en ce moment et retrouve qui les a créés. Il calcule
ensuite l'historique de ces créateurs. Ceux qui ont au moins 2 tokens au-dessus de
1 M$ d'ATH (et qui ne sont pas des robots lançant des centaines de tokens) sont ajoutés
à la surveillance, et tu reçois un message 🔎. Tu peux aussi lancer une recherche avec
`/decouvrir`. Pour qu'il propose les devs sans les ajouter, mets `auto_add: false`
dans `config.yaml` (rubrique `discovery`).

**Vitesse** : l'alerte part dès que la création est vue. La description et les liens du projet,
souvent lents à charger, sont ajoutés quelques secondes plus tard en complétant le même message.

**Score des devs** : chaque dev a un score sur 100 (🟢 70 et plus, 🟡 40 à 69, 🔴 moins de 40),
calculé à partir de son historique (gros succès, moyenne des ATH) et des **résultats réels des
alertes passées** (combien ont fait ×2, combien se sont effondrées). Il est affiché dans chaque
alerte, dans `/dev` et `/devs`. Le dimanche soir, un bilan de la semaine propose aussi de ne plus
suivre les devs qui ne donnent rien.

**Lancement probable** : quand un dev suivi finance plusieurs wallets neufs d'un coup (souvent
juste avant un lancement, pour acheter son propre token), tu reçois un seul message
🚀 « lancement probable » au lieu d'un message par wallet.

**Fiabilité** : si Telegram est injoignable, les alertes sont gardées et renvoyées dès que
possible. Si une source de données reste coupée plus de 5 minutes, tu reçois un message ⚠️,
puis ✅ quand elle revient. Chaque soir à 21 h, un récap des dernières 24 h arrive.

**Chaînes** : Solana, Ethereum et Robinhood Chain. Une adresse `0x…` (EVM) est la même
sur Ethereum et Robinhood Chain : un dev ajouté avec une adresse `0x…` est surveillé sur
les deux en même temps. Pour l'EVM, le bot demande toutes les quelques secondes à chaque
wallet suivi combien de transactions il a envoyées, et n'analyse que les blocs où il a agi.
C'est gratuit, avec les RPC publics, et ne coûte rien tant qu'aucun dev `0x…` n'est suivi.

## Ce que ça coûte

**Rien**. Seules des offres gratuites sont utilisées :

| Service | Rôle | Limite gratuite |
|---|---|---|
| PumpPortal | Voir chaque création pump.fun en temps réel | Gratuit, une seule connexion |
| Helius | Surveiller les wallets des devs, lire leurs transactions | 1 million de crédits/mois (le programme s'arrête de lui-même à 25 000/jour) |
| GeckoTerminal | Calculer l'ATH des anciens tokens d'un dev | ~30 requêtes/min |
| DexScreener | Suivre la mcap des tokens alertés | gratuit |
| RPC publics EVM (publicnode, Robinhood) | Surveiller les wallets `0x…` | gratuit, limité |
| CoinGecko / DexScreener | Prix du SOL (pour la mcap en $) | gratuit |
| Telegram | Recevoir les alertes | gratuit |

## Limites à connaître

- **Si un dev passe par un exchange** (il retire du SOL de Binance vers un wallet
  neuf) ou par un mixer, le lien est invisible : aucun outil gratuit ne peut le voir.
- **Faux liens possibles** : si un dev envoie du SOL à un wallet neuf qui
  appartient à quelqu'un d'autre (paiement, ami), ce wallet sera quand même
  suivi. C'est pour ça que l'alerte dit « probable ».
- **Découverte automatique** : elle ne part que des tokens pump.fun qui valent plus de
  1 M$ **en ce moment**. Un dev dont tous les succès sont retombés ne sera pas trouvé
  par ce biais. Ajoute-le toi-même.
- **Créateur déclaré et déployeur** : sur pump.fun, un token peut être créé par un wallet
  (le déployeur) « au nom » d'un autre (le créateur déclaré, qui touche les frais). Le bot
  détecte les deux cas. Dans le second, l'alerte arrive jusqu'à 30 secondes plus tard et
  porte la mention « Lancé au nom du dev ».
- **EVM** : l'historique d'un dev (`/stats`) et la découverte automatique ne marchent pour
  l'instant que sur Solana. Sur les chaînes EVM, seuls les envois directs de monnaie
  (ETH) vers un wallet neuf sont suivis, pas ceux qui passent par un contrat. Les
  RPC publics peuvent être lents ou saturés : tu peux mettre ceux d'une offre gratuite
  (Alchemy, QuickNode…) dans `config.yaml`.
- **Historique et ATH** : on examine les 300 dernières transactions du dev. Un
  dev très actif (qui trade beaucoup) peut avoir des tokens plus anciens non
  trouvés. L'ATH est calculé à partir du plus haut journalier, donc il est
  approximatif (les pics très courts comptent).
- **Plateformes** : toutes les créations faites par un wallet surveillé sont
  vues via Helius (pump.fun, letsbonk, autres). PumpPortal n'apporte que plus de
  détails sur les créations pump.fun (achat du dev, mcap de départ).
- **Sans clé Helius**, le bot utilise le RPC public de Solana. Il est gratuit et ne
  demande pas de clé, mais il est lent et limité, et des événements peuvent être
  manqués. C'est pratique pour essayer, mais une clé Helius gratuite est fortement
  conseillée.

---

## Installation sur Mac (pas à pas)

### 1. Python

Ouvre le **Terminal** (Applications → Utilitaires → Terminal) et tape :

```bash
python3 --version
```

Il faut une version 3.10 ou plus récente. Sinon, installe Python depuis
<https://www.python.org/downloads/>.

### 2. Le projet

Place le dossier du projet où tu veux, par exemple dans ton dossier personnel,
puis :

```bash
cd ~/memebot
```

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements.txt
```

### 3. Clé Helius (gratuite)

1. Va sur <https://dashboard.helius.dev> et crée un compte (pas besoin de carte bancaire).
2. Copie ta **API key** depuis le tableau de bord.

### 4. Bot Telegram

1. Dans Telegram, cherche **@BotFather**, envoie `/newbot` et suis les
   instructions (nom du bot, puis un identifiant qui finit par `bot`).
2. BotFather te donne un **jeton** (du genre `123456:ABC-...`). Garde-le secret.
3. Pour connaître ton **chat ID** : cherche **@userinfobot** dans Telegram,
   envoie-lui un message, il te répond avec ton `Id` (un nombre).
4. **Ouvre la conversation avec ton propre bot et appuie sur « Démarrer »**,
   sinon il n'a pas le droit de t'écrire.

### 5. Le fichier `.env` (tes secrets)

```bash
cp .env.example .env
```

```bash
open -e .env
```

Remplis les trois lignes, puis enregistre :

```
HELIUS_API_KEY=ta_cle_helius
TELEGRAM_BOT_TOKEN=le_jeton_de_botfather
TELEGRAM_CHAT_ID=ton_chat_id
```

Ce fichier n'est jamais envoyé sur git (il est dans `.gitignore`). Le bot
ignore tout message qui ne vient pas de ton chat ID.

### 6. Tout vérifier d'un coup

```bash
.venv/bin/python -m devwatch check
```

La commande vérifie le fichier `.env`, ta liste de devs, le bot Telegram (et s'il a le droit
de t'écrire), la clé Helius, PumpPortal et l'accès à chaque chaîne. Chaque ligne affiche
✅, ⚠️ ou ❌, avec ce qu'il faut faire en cas de problème.

### 6 bis. Vérifier Telegram

```bash
.venv/bin/python -m devwatch test-alert
```

Tu dois recevoir sur ton téléphone une alerte marquée 🧪 TEST, avec un faux
token et un faux dev. Regarde si la mise en forme te plaît.

### 7. Ajouter des devs

Soit dans `devs.yaml` (ouvre-le avec `open -e devs.yaml`) :

```yaml
devs:
  - wallet: "AdresseSolanaDuDev..."
    nom: "Nom du dev"
    categorie: dev            # ou personnalite, ou autre
    notes: "A lancé TOKEN_A et TOKEN_B"
```

Soit directement depuis Telegram, une fois le bot lancé :
`/adddev <wallet> <nom>` ou `/addperso <wallet> <nom>`.

### 8. Calculer l'historique des devs (tokens passés + ATH)

Le plus simple : depuis Telegram, une fois le bot lancé, envoie `/stats <wallet>`.
Le résultat arrive quand le calcul est fini. Sinon, depuis le terminal :

```bash
.venv/bin/python -m devwatch stats
```

Cela prend quelques minutes par dev (GeckoTerminal est limité à 30 requêtes par
minute) et coûte jusqu'à 1 000 crédits Helius par dev (une par transaction examinée). Relance la commande de
temps en temps, ou après avoir ajouté un dev. Pour un seul dev :

```bash
.venv/bin/python -m devwatch stats AdresseDuDev
```

### 9. Lancer

Au début, `config.yaml` contient `dry_run: true` : les alertes sont seulement
écrites à l'écran et dans `data/devwatch.log`. Pour les recevoir sur Telegram,
mets `dry_run: false`.

```bash
.venv/bin/python -m devwatch run
```

Pour arrêter : `Ctrl + C`.

### Boutons sous les alertes

Chaque alerte a trois boutons : **📋 Fiche du dev**, **📊 Historique** (lance le calcul) et
**🔕 Ne plus suivre ce dev**. Ce dernier demande une confirmation, pour éviter les erreurs de clic.

### Commandes Telegram

| Commande | Effet |
|---|---|
| `/adddev <wallet> [nom]` | suivre un dev |
| `/addperso <wallet> <nom>` | suivre une personnalité connue |
| `/deldev <wallet>` | ne plus suivre (et oublier ses wallets reliés) |
| `/stats <wallet>` | calculer l'historique d'un dev suivi (tokens créés + ATH) |
| `/decouvrir` | chercher de nouveaux bons devs tout de suite |
| `/dev <wallet>` | fiche complète d'un dev : tokens, wallets reliés, dernières alertes |
| `/devs` | liste des devs suivis, avec leurs stats |
| `/qui <token>` | qui a lancé ce token ? Son historique, et si c'est un bon dev, avec un bouton « ➕ Suivre ce dev » |
| `/export` | ta liste de devs au format `devs.yaml`, à copier pour la sauvegarder |
| `/semaine` | bilan de la semaine : meilleures alertes, classement des devs, devs à ne plus suivre (aussi envoyé le dimanche soir) |
| `/recap` | récapitulatif des dernières 24 h (envoyé aussi chaque soir à 21 h) |
| `/suivi` | tokens alertés en cours de suivi, avec leur multiple actuel |
| `/liens` | derniers wallets neufs financés par des devs suivis |
| `/status` | état : wallets surveillés, transactions reçues, alertes, crédits Helius du jour |
| `/pause`, `/resume` | couper / remettre les alertes (la surveillance continue) |

### Réglages (`config.yaml`)

Les principaux réglages :

- `chains.solana.min_funding` : montant minimum envoyé par un dev pour qu'on suive
  le wallet destinataire (0,3 SOL par défaut) ;
- `fresh_max_transactions` : nombre maximum de transactions pour qu'un wallet
  soit considéré comme neuf ;
- `max_hops` : nombre de sauts suivis ;
- `link_ttl_days` : durée de surveillance d'un wallet relié ;
- `ignore_destinations` : adresses à ne jamais relier, si tu vois des faux liens ;
- `followup` : paliers du suivi après alerte (multiples, chute, ventes du dev) ;
- `discovery` : critères et fréquence de la découverte automatique.

---

## Faire tourner le bot 24 h/24 sur le Mac

Le bot se lance tout seul à l'ouverture de ta session, redémarre s'il plante,
et empêche le Mac de se mettre en veille tant qu'il tourne.

**Activer** (depuis le dossier du projet) :

```bash
mkdir -p data && sed "s#DOSSIER_DU_PROJET#$(pwd)#g" deploy/com.devwatch.plist > ~/Library/LaunchAgents/com.devwatch.plist
```

```bash
launchctl load ~/Library/LaunchAgents/com.devwatch.plist
```

**Désactiver** :

```bash
launchctl unload ~/Library/LaunchAgents/com.devwatch.plist
```

**Voir ce qu'il fait** :

```bash
tail -f data/devwatch.log
```

⚠️ Un MacBook **écran fermé** et sur batterie se met en veille quand même.
Laisse-le ouvert et branché, ou branché à un écran externe.

## Plus tard : sur un VPS avec Docker

Un `Dockerfile` est fourni (**pas encore testé** : Docker n'était pas disponible pour
l'essayer). Sur le serveur, dans le dossier du projet (avec ton `.env`) :

```bash
docker build -t devwatch .
```

```bash
docker run -d --name devwatch --restart unless-stopped --env-file .env -v "$(pwd)/data:/app/data" -v "$(pwd)/config.yaml:/app/config.yaml" -v "$(pwd)/devs.yaml:/app/devs.yaml" devwatch
```

Pour voir ce qu'il fait :

```bash
docker logs -f devwatch
```

## Tests automatiques

```bash
.venv/bin/python -m pytest
```

Ces tests utilisent des données simulées et aussi de **vraies transactions Solana**
(une création pump.fun, un financement direct, un financement qui passe par un
wallet intermédiaire, une transaction au nouveau format « version 1 »). Ils vérifient : la détection d'un financement
vers un wallet neuf, le refus des vieux wallets et des petits montants, la
limite de sauts, l'alerte sur création (avec « nouveau wallet probable »), une
seule alerte par token même s'il est vu deux fois, le refus des autres chats
Telegram, le dry-run, la pause, le plafond de crédits Helius, le suivi après alerte
et le fonctionnement avec une autre chaîne que Solana.
