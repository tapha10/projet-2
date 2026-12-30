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
| Grayscale, IMF, IOSCO, Curve forum | refusent les lecteurs automatiques | autres institutions et chercheurs (voir plus bas) |
| Binance Research, VanEck, Electric Capital, Wintermute | page vide, redirection, flux mort, robots d'IA exclus | autres chercheurs (voir plus bas) |
| Annonces Binance (API du site) | non documentée | canal Telegram officiel |
| Documents SEC EDGAR | 403 sans contact | renseignez `SEC_CONTACT_EMAIL` dans `.env` (la recherche seule ne suffit pas) |

## Équivalents gratuits utilisés

| Besoin | Équivalent | Limite |
|---|---|---|
| Calendrier d'unlocks / vesting | page tokenomics, puis offre en circulation reconstituée (CoinGecko) : marches mensuelles → date **estimée** | un premier unlock (cliff) jamais observé reste inconnu |
| Multisigs | `getOwners` / `getThreshold` sur nœuds publics | seuls les Safe, sur les chaînes EVM courantes |
| Trésoreries | API DefiLlama `treasury` | protocoles suivis seulement |
| Podcasts | transcriptions publiées dans le flux (Bankless, Odd Lots) | les autres émissions n'en publient pas |
| Funding après annonce | API publiques Aster, OKX, Hyperliquid | tokens cotés en perp sur ces trois places |
| Objectif T2 | comparable supérieur, même décote | absent si rien ne le justifie |
| Seconde recherche | pistes en erreur, documentation complète, article d'un fonds disant avoir investi | pas de recherche web générale |
| Grayscale, IMF, VanEck, Binance Research | NBER, NEP-PAY, discours Fed, CFTC, ESMA, Chainalysis, Coin Metrics, Artemis, Decentralised.co | ce ne sont pas les mêmes auteurs |

## Solution complète seulement

Les notes de fonds, d'institutions et de chercheurs sont lues en entier. Radar en tire le problème central et les
fonctions qu'une solution doit avoir. Un projet n'est « solution » que si chacune est prouvée par une phrase de ses
pages, pour un produit qui existe aujourd'hui. Le relevé et le récap ne montrent que ceux-là. Souvent : aucun.

## Qui est derrière

`radar derriere <token>` (aucun appel au modèle). Chaque nom porte son niveau de preuve :

- **PROUVÉ** : le fonds liste lui-même le projet (21 pages portefeuille).
- **ANNONCÉ** : levées publiques DefiLlama, ou fonds cités sur le site du projet.
- **DÉCLARÉ** : société nommée dans les conditions d'utilisation, dépôt SEC Form D.

Seul PROUVÉ valide le critère D. Limites : YZi Labs et Coinbase Ventures n'ont pas de page lisible ; un projet sans levée publique ni société déclarée peut rester anonyme ; les noms de dirigeants SEC exigent `SEC_CONTACT_EMAIL`.

`radar suivi` écrit le relevé du jour dans `suivi/` et le compare au précédent.

`radar recalcul` remet à jour investisseurs, prix, contrat et notes sans appel au modèle.

## Empreinte cachée : ce qui la repère

| Piste | État |
|---|---|
| Pages nouvelles ou modifiées de la documentation, liées au problème | la plus utile ; la détection des nouvelles pages commence au 2e passage |
| Paquets npm publiés depuis moins de 60 jours | pour les projets qui publient du code |
| Multisig, domaine, entité légale, portefeuilles de fonds | faits fiables mais rarement liés au problème |
| App Store, GitHub | refusés depuis un serveur cloud ; à vérifier sur votre machine |
| « Déjà dans la presse ? » | GDELT ; s'il ne répond pas, comptage dans nos sources et Hacker News (plus faible) |

Une empreinte reste rare : la plupart des passages n'en trouvent pas.

## Sans équivalent gratuit

- Gros déposants d'un protocole : non suivis.
- X / Twitter : seuls les relais (presse, Farcaster, blogs, `inbox/`) sont lus. « Pump organisé » n'y voit rien.
- Recherche dans Google Play : interdite aux robots.
- Documents SEC : il faut `SEC_CONTACT_EMAIL` dans `.env` (gratuit).
- Pages portefeuille YZi Labs et Coinbase Ventures : illisibles sans navigateur.

## Tests

`python3 -m pytest -q tests` : barème, fenêtre, éliminatoires, plafond d'alertes, sorties, journal, Telegram
(simulé), isolement des secrets.
