"""Récap de 10 h 30."""
import json
import re
from collections import Counter
from datetime import timedelta

from . import alerts, config, db, extract, llm, market, projects

PROMPT = """Pour chaque crypto de la liste, dis en une courte phrase en français à quoi elle sert, UNIQUEMENT d'après la description
fournie. Réponds : {"utilites":{"slug":"phrase"}}"""


def cited(since):
    """Cryptos citées dans les documents récents, avec le lien. Un nom qui est aussi un mot courant
    (« cycle », « hedge ») n'est compté que s'il est écrit $SYMBOLE."""
    docs = db.q("SELECT d.url, d.titre, d.texte, s.groupe FROM docs d LEFT JOIN sources s ON s.name=d.source WHERE d.vu>=? "
                "AND (d.publie IS NULL OR d.publie>=?) AND d.doublon_de IS NULL", since, since)
    everything = " ".join(r["texte"][:3000] for r in db.q("SELECT texte FROM docs ORDER BY id DESC LIMIT 1500"))
    words = Counter(re.findall(r"(?<![\w$])[a-z]{3,}(?![\w])", everything))  # formes en minuscules = mots courants
    projs = {}
    for p in db.q("SELECT slug,nom,symbole,categorie,description,extra,gecko_id FROM projets WHERE gecko_id IS NOT NULL"):
        if "Bridge" in (p["categorie"] or ""):
            continue
        base = re.sub(r"\s+(V\d+|Protocol|Finance|Network|Exchange|Perps?|DEX|AMM|Lending|Spot|CLOB|Liquid Staking)$", "", p["nom"], flags=re.I)
        x = json.loads(p["extra"] or "{}")
        rank = (x.get("tvl") or 0) + 10 * (x.get("frais_30j") or 0)
        if rank >= 1_000_000 and len(base) >= 3 and (base not in projs or rank > projs[base][0]):
            projs[base] = (rank, p)
    pats = []
    for name, (_, p) in projs.items():
        common = all(words[w] >= 3 for w in name.lower().split())
        by_name = None if common else re.compile(rf"(?<![\w.$-]){re.escape(name)}(?![\w-])")
        sym = p["symbole"]
        by_sym = re.compile(rf"\${re.escape(sym)}(?![\w])") if sym and len(sym) >= 3 else None
        pats.append((by_name, by_sym, p))
    found = {}
    for d in docs:
        t = d["titre"] + "\n" + d["texte"]
        for by_name, by_sym, p in pats:
            if (by_name and by_name.search(t)) or (by_sym and by_sym.search(t)):
                f = found.setdefault(p["gecko_id"], {"p": p, "n": 0, "url": d["url"]})
                f["n"] += 1
    return sorted(found.values(), key=lambda x: -x["n"])


def build(use_llm=True):
    since = db.iso(db.now() - timedelta(hours=24))
    out = [f"📡 RADAR — récap du {alerts.local(db.now()):%d/%m/%Y %H:%M}"]
    top = cited(since)[:12]
    uses = {}
    if use_llm and top:
        try:
            desc = "\n".join(f"{c['p']['slug']}: {c['p']['description'][:250]}" for c in top)
            uses = (llm.ask(f"{PROMPT}\n\n{llm.data_block(desc)}", "neuf" if llm.remaining("neuf") else "archives") or {}).get("utilites", {})
        except llm.Quota:
            pass
    out.append("\nCRYPTOS CITÉES DEPUIS HIER")
    for c in top:
        p = c["p"]
        out.append(f"• {p['symbole'] or p['nom']} ({p['nom']}, {c['n']}×) : {uses.get(p['slug']) or p['description'][:120]} {c['url']}")
    if not top:
        out.append("• aucune")
    out.append("\nPROBLÈMES QUI MONTENT")
    hot = extract.hot_problems()
    for r in hot:
        m = db.one("SELECT * FROM mentions WHERE probleme_id=? ORDER BY poids DESC, publie DESC LIMIT 1", r["id"])
        out.append(f"• {r['texte']} — {m['qui']} (poids {r['w']}, {r['n']} source(s) indép., {(m['publie'] or '')[:10] or 'date inconnue'}) {m['url']}")
    if not hot:
        n = db.one("SELECT COUNT(*) n FROM passages WHERE etat='attente'")["n"]
        out.append(f"• aucun extrait pour l'instant ({n} passages en file d'analyse)")
    out.append("\nDOSSIERS")
    # seuls les projets qui résolvent tout le problème sont présentés
    rows = [r for r in db.q("SELECT * FROM dossiers WHERE maj>=? AND couleur!='✖' ORDER BY score DESC", since)
            if json.loads(r["donnees"])["criteres"]["B"]["v"] == "OUI"][:12]
    for r in rows:
        d = json.loads(r["donnees"])
        out.append(f"• {d['couleur']} {d['symbole']} {d['score']:.0f}/100 — {d['motif']} (radar dossier {d['symbole']})")
    if not rows:
        out.append("• aucune mise à jour")
    n_rej = db.one("SELECT COUNT(*) n FROM dossiers WHERE maj>=? AND couleur='✖'", since)["n"]
    if n_rej:
        out.append(f"• {n_rej} dossier(s) rejeté(s), raison gardée en mémoire")
    n_open = db.one("SELECT COUNT(*) n FROM dossiers WHERE alerte_le>=?", since)["n"]
    if not n_open:
        out.append("Aucune alerte depuis hier : résultat normal, pas de quota à remplir.")
    delayed = db.q("SELECT texte FROM evenements WHERE genre='recap' AND ts>=?", since)
    out += [f"• {r['texte']}" for r in delayed]
    down = db.q("SELECT name, erreur, echecs FROM sources WHERE erreur IS NOT NULL ORDER BY echecs DESC")
    out.append("\nSOURCES EN PANNE : " + (", ".join(f"{r['name']} ({r['erreur'][:60]})" for r in down) or "aucune"))
    errs = db.get("portfolios_erreurs", {})
    if errs:
        out.append("Portefeuilles illisibles : " + ", ".join(errs))
    inj = db.one("SELECT COUNT(*) n FROM evenements WHERE genre='injection' AND ts>=?", since)["n"]
    if inj:
        out.append(f"⚠️ {inj} texte(s) contenant des instructions cachées : ignorés, fiabilité abaissée.")
    return "\n".join(out)


def maybe_send():
    local = alerts.local(db.now())
    if local.strftime("%H:%M") >= config.cfg()["heure_recap"] and db.get("recap_envoye") != local.strftime("%Y-%m-%d"):
        db.put("recap_envoye", local.strftime("%Y-%m-%d"))
        alerts.send(build(), "recap")
