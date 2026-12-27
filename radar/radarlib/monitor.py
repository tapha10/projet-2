"""Sorties, recontrôles quotidiens, journal J+1 / J+7 / J+30."""
import json
import re
from datetime import timedelta

from . import alerts, config, db, dossier, extract, llm, market, projects, scoring, text

BROKEN = re.compile(r"\b(hack(ed)?|exploit(ed)?|drain(ed)?|rug ?pull|shut(ting)? down|winding down|delist(ed|ing)?|denies (any )?partnership|insider(s)? (sold|selling))\b", re.I)


def _save(row, d):
    db.run("UPDATE dossiers SET donnees=?, maj=? WHERE id=?", json.dumps(d, default=str), db.iso(), row["id"])


def exits():
    """Applique le plan écrit avant l'entrée. Chaque signal n'est envoyé qu'une fois."""
    c = config.cfg()["sortie"]
    for row in db.q("SELECT * FROM dossiers WHERE alerte_le IS NOT NULL"):
        d = json.loads(row["donnees"])
        pos = d.get("position")
        if not pos or pos.get("ferme"):
            continue
        p = projects.get(row["slug"])
        if not p or not p["gecko_id"]:
            continue
        q = market.quote(p["gecko_id"])
        if not q or not q.get("prix"):
            continue
        price = q["prix"]
        pos["plus_haut"] = max(pos["plus_haut"], price)
        hist = market.history(p["gecko_id"], 60)
        a = market.atr(hist) or price * 0.08
        sig = pos["signales"]

        def signal(key, msg, close=False):
            if key not in sig:
                sig.append(key)
                if close:
                    pos["ferme"] = db.iso()
                alerts.immediate(f"🚪 SORTIE [{d['symbole']}] {msg}\nPrix {market.fp(price)} ({price / pos['entree'] - 1:+.0%} depuis l'alerte). {q['lien']}",
                                 "sortie", row["id"])

        closed = hist[-1][1] if hist else price
        if closed < pos["s"]:
            signal("sous_s", f"clôture sous l'invalidation {market.fp(pos['s'])} : sortie immédiate.", True)
        since = pos["depuis"]
        name = d["nom"]
        for doc in db.q("SELECT url,titre FROM docs WHERE vu>=? AND titre LIKE ? ORDER BY id DESC LIMIT 20", since, f"%{name}%"):
            if BROKEN.search(doc["titre"]) and text.mentions_word(name, doc["titre"]):
                signal("these", f"thèse possiblement cassée : « {doc['titre']} » {doc['url']}. Vérifiez et sortez si confirmé.")
        cat = db.parse_date(pos.get("catalyseur"))
        if cat and db.now() < cat and price >= pos["entree"] * (1 + c["hausse_avant_annonce"]):
            signal("avant_annonce", "+50 % ou plus avant une annonce connue : allégez de 30 à 50 % avant elle.")
        if pos.get("t1") and price >= pos["t1"] and "t1" not in sig:
            signal("t1", f"T1 {market.fp(pos['t1'])} atteint : sortez un tiers et remontez l'invalidation au prix d'entrée.")
            pos["s"] = max(pos["s"], pos["entree"])
        if "t1" in sig and price <= pos["plus_haut"] - c["stop_suiveur_atr"] * a:
            signal("suiveur", f"stop suiveur touché (plus haut {market.fp(pos['plus_haut'])} − {c['stop_suiveur_atr']:g} ATR) : sortez le reste.", True)
        if pos.get("t2") and price >= pos["t2"]:
            signal("t2", f"T2 {market.fp(pos['t2'])} atteint : sortez le reste.", True)
        if cat and timedelta(hours=24) <= db.now() - cat <= timedelta(hours=72):
            vol0 = pos.get("volume0") or 0
            week = [x for t, x in hist if t >= cat.timestamp()]
            stalled = bool(week and price <= week[0])
            f = market.funding_8h(d["symbole"])
            hot = bool(f and f[0] >= c["funding_8h_tres_positif"])
            if stalled and (hot or (q.get("volume") and vol0 and q["volume"] < vol0)):
                signal("apres_annonce", "l'annonce est passée, le prix n'avance plus et "
                       + (f"le funding est très positif ({f[0]:.3%}/8 h, {f[1]})" if hot else "le volume baisse")
                       + " : sortez encore un tiers.")
        if pos.get("date_limite") and db.now() > alerts.time_exit(pos.get("catalyseur"), pos["date_limite"]) and "t1" not in sig:
            signal("temps", "rien ne s'est passé à l'échéance prévue : sortie au temps.", True)
        un = db.parse_date((d.get("unlock") or {}).get("date"))
        if un and timedelta(0) < un - db.now() <= timedelta(days=c["alerte_unlock_jours"]):
            signal("unlock", f"unlock prévu le {un.date()} : la pression commence souvent 30 jours avant.")
        n = dossier.mention_counts(p, 7)
        base = max(1.0, pos.get("mentions0", 0) * 7 / 30)
        vol0 = pos.get("volume0")
        if (n >= 5 and n >= base * c["multiplicateur_foule"]) or (vol0 and q.get("volume") and q["volume"] >= vol0 * c["multiplicateur_foule"]):
            signal("foule", "la foule arrive (mentions ou volume × 5) : signal de SORTIE, pas d'entrée.")
        _save(row, d)


def daily_rechecks(lot="neuf"):
    """Recontrôle quotidien : alertés d'abord, puis « empreinte manquante », puis les autres ⚪."""
    rows = db.q("SELECT * FROM dossiers WHERE couleur!='✖' AND (controle_le IS NULL OR controle_le<?) ORDER BY "
                "alerte_le IS NULL, (donnees LIKE '%empreinte manquante%') DESC, score DESC LIMIT 1", db.today())
    if not rows:
        return False
    r = rows[0]
    old = json.loads(r["donnees"])
    db.run("UPDATE dossiers SET controle_le=? WHERE id=?", db.today(), r["id"])
    dossier.build(r["slug"], r["probleme_id"], old.get("match"), lot, existing=old)
    return True


def reopen_rejected():
    """Un rejet est réexaminé quand un élément nouveau arrive sur son problème."""
    for r in db.q("SELECT d.id FROM dossiers d JOIN problemes p ON p.id=d.probleme_id WHERE d.couleur='✖' AND p.maj>d.maj"):
        db.run("UPDATE dossiers SET couleur='⚪', controle_le=NULL WHERE id=?", r["id"])


def journal_prices():
    for r in db.q("SELECT * FROM journal WHERE j30 IS NULL AND prix IS NOT NULL"):
        age = db.now() - db.parse_date(r["ts"])
        for col, days in (("j1", 1), ("j7", 7), ("j30", 30)):
            if r[col] is None and age >= timedelta(days=days):
                p = projects.get(r["slug"])
                if not p:
                    continue
                hist = market.history(p["gecko_id"], 60)
                price = market.price_at(hist, db.parse_date(r["ts"]) + timedelta(days=days))
                if price:
                    db.run(f"UPDATE journal SET {col}=? WHERE id=?", price, r["id"])
