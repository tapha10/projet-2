# Radar

Veille crypto qui tourne sur votre machine : problème exprimé par un acteur qui pèse → projet avec token qui
le résout déjà → qui est derrière → empreintes cachées → fenêtre d'entrée et plan de sortie écrits à l'avance.

**Radar informe, il ne trade pas.** Aucune clé d'exchange, aucun wallet, aucun ordre. Il ne promet aucune
hausse. Zéro alerte un jour donné est un résultat normal. Les seuils de `config.yaml` ne sont pas validés.

## Installer (une commande)

Prérequis : Python 3.10+, [Claude Code](https://claude.com/claude-code) installé et connecté à votre abonnement.

| Système | Commande | Démarrage |
|---|---|---|
| Linux | `./install.sh` | service systemd utilisateur, au démarrage |
| macOS | `./install.sh` | launchd, à l'ouverture de session |
| Windows | `powershell -ExecutionPolicy Bypass -File install.ps1` | Planificateur de tâches, à l'ouverture de session |

La machine doit rester allumée et non en veille pour que la recherche tourne 24 h/24.
Le premier lancement télécharge un petit modèle local de similarité (environ 30 Mo).

## Telegram (gratuit)

1. Dans Telegram, ouvrez **@BotFather**, envoyez `/newbot`, choisissez un nom : il vous donne le **token**.
2. Ouvrez la conversation avec votre nouveau bot et envoyez-lui un message quelconque.
3. Dans un navigateur, ouvrez `https://api.telegram.org/bot<VOTRE_TOKEN>/getUpdates` : le **chat ID** est la
   valeur `"chat":{"id":…}`.
4. Écrivez les deux dans `radar/.env` (jamais dans une conversation), puis `radar telegram-test` et relancez
   l'installateur pour redémarrer le service.

Sans Telegram, les alertes sont écrites dans `alertes/` et dans `data/radar.log`.

## Les commandes

```
radar statut          activité des boucles, documents lus, archives, file d'attente, quota
radar dossier TOKEN   toutes les preuves, calculs et critères d'un dossier
radar scan            un passage complet au premier plan
radar recap           le récap (ajoutez --envoyer pour l'expédier)
radar bilan           journal des alertes, prix à J+1 / J+7 / J+30, export CSV
```
(`./radar …` depuis ce dossier si `~/.local/bin` n'est pas dans le PATH ; `radar.cmd` sous Windows.)

## Comment ça marche

Un superviseur lance quatre processus et redémarre ceux qui meurent ou restent muets plus de 30 min :
**neuf** (toutes les 15 min, sans modèle), **archives** (du plus récent au plus ancien, 3 ans, position
conservée), **sources** (10 sources candidates testées par jour) et **analyste** (seul à appeler `claude -p`,
sans outils ni secrets, 60 appels par jour : 70 % neuf, 30 % archives).

Les prix, scores, fenêtres et éliminatoires sont calculés en Python. Le modèle extrait et argumente ; ses
citations sont vérifiées mot pour mot dans les pages, puis un appel vérificateur et un appel « avocat du
diable », séparés, relisent le dossier.

- `inbox/` : collez-y les liens vus passer (voir `inbox/LISEZMOI.txt`).
- Newsletters e-mail : `IMAP_*` dans `.env` (dossier dédié, lecture seule).
- Sources : `sources.yaml`. Seuils : `config.yaml`.

## Sources

Gratuites et publiques : environ 20 fonds et recherche (Pantera, Multicoin, Paradigm, a16z crypto, Galaxy,
Bitwise, Arthur Hayes, Oaktree, Bridgewater, AQR, Man Group, Variant, 1kx, Placeholder, IOSG, Hashed,
Dragonfly, Citrini, YC « requests for startups »), institutions (BRI, Fed, BCE, Banque d'Angleterre, FSB, SEC),
forums de gouvernance et Snapshot, Farcaster, Hacker News, GitHub, médias, annonces OKX / KuCoin / Kraken /
Binance (canal Telegram public).

API : DefiLlama, CoinGecko, DEX Screener, GoPlus, iTunes, certspotter, RDAP, GDELT, archive.org,
Greenhouse / Lever / Ashby.

### Remplacé ou écarté (vérifié en décembre 2026)

| Source | Problème | À la place |
|---|---|---|
| DefiLlama volumes dérivés et unlocks | payants | volumes DEX et frais gratuits ; unlocks lus sur les pages du projet, sinon « unlock inconnu » |
| crt.sh | erreurs répétées | certspotter |
| Recherche Google Play | interdite par robots.txt | seules les fiches liées par le projet sont lues |
| Google News | interdit par robots.txt | GDELT |
| X / Twitter | API payante | blogs, Farcaster, presse, `inbox/` |
| Coinbase Institutional | page illisible sans navigateur | aucune |
| The Defiant (flux) | interdit par robots.txt | autres médias |
| Grayscale, IMF, IOSCO, Curve forum | refusent les lecteurs automatiques | aucune |
| Binance Research, VanEck, Electric Capital, Wintermute | page vide, redirection, flux mort, robots d'IA exclus | aucune |
| Annonces Binance (API du site) | non documentée | canal Telegram officiel |
| Documents SEC EDGAR | 403 sans contact | renseignez `SEC_CONTACT_EMAIL` dans `.env` (la recherche seule ne suffit pas) |

## Ce que Radar ne fait pas encore

- Unlocks : les contrats de vesting on-chain ne sont pas lus.
- On-chain : pas de signataires de multisig, de wallets de trésorerie ni de gros déposants. Le financeur du
  déployeur dépend de Blockscout, qui peut bloquer les robots.
- Podcasts et conférences : seul le texte présent dans les flux est lu (pas de transcription).
- Sorties : le funding très positif après une annonce n'est pas surveillé ; pas d'objectif T2 (stop suiveur).
- « Pump organisé » : détecté seulement parmi les textes collectés (pas X).
- Critère « peu relevé » : dépend de GDELT. S'il ne répond pas, l'empreinte reste « partielle » et aucune
  alerte ne part.
- Critères partiels : pas de seconde recherche immédiate ; le dossier est ré-enquêté au recontrôle quotidien.

## Tests

`python3 -m pytest -q tests` : barème, fenêtre, éliminatoires, plafond d'alertes, sorties, journal, Telegram
(simulé), isolement des secrets.
