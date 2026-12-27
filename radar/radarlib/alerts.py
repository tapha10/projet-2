"""Format des alertes, envoi Telegram (ou dossier alertes/ + terminal), journal."""
import json
import os
from datetime import timedelta
from zoneinfo import ZoneInfo

import requests

from . import config, db, market, scoring


def local(d):
    return d.astimezone(ZoneInfo(config.cfg()["fuseau"]))


def day(s):
    d = db.parse_date(s)
    return local(d).strftime("%d/%m") if d else "inconnu"


def telegram_configured():
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))


def send(message, genre="info", dossier_id=None):
    """Écrit toujours dans alertes/, envoie sur Telegram si configuré."""
    config.cfg()
    stamp = db.now().strftime("%Y%m%d-%H%M%S")
    aid = db.run("INSERT INTO alertes(dossier_id,ts,genre,message) VALUES(?,?,?,?)", dossier_id, db.iso(), genre, message).lastrowid
    (config.ALERTES / f"{stamp}-{aid}-{genre}.txt").write_text(message + "\n", encoding="utf-8")
    print("\n" + message + "\n", flush=True)
    return deliver(aid, message)


def deliver(aid, message):
    if not telegram_configured():
        return False
    ok = True
    for i in range(0, len(message), 3900):
        try:
            r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
                              data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": message[i:i + 3900],
                                    "disable_web_page_preview": "true"}, timeout=30)
            ok = ok and r.ok
            if not r.ok:
                db.event("telegram", f"refus Telegram : {r.status_code} {r.json().get('description')}")
        except requests.RequestException as e:
            ok = False
            db.event("telegram", f"envoi impossible : {type(e).__name__}")  # jamais l'URL : elle contient le jeton
    if ok:
        db.run("UPDATE alertes SET envoyee=1 WHERE id=?", aid)
    return ok


def time_exit(catalyst, deadline):
    """Sortie au temps : 14 jours après le catalyseur, à défaut après la date limite d'entrée."""
    ref = db.parse_date(catalyst) or db.parse_date(deadline)
    return ref + timedelta(days=config.cfg()["sortie"]["jours_apres_catalyseur"])


def format_alert(d):
    cr, w, q = d["criteres"], d["fenetre"], d.get("prix") or {}
    lines = [f"{d['couleur']} [{d['symbole']}] {d['nom']}, score {d['score']:.0f}/100"]
    miss = scoring.missing(cr)
    if miss:
        lines.append("MANQUE : " + " ; ".join(miss))
    lines.append(f"VÉRIFIÉ : {scoring.marks(cr)} (liens : radar dossier {d['symbole']})")
    lines.append(f"PROBLÈME : {d['probleme']} — {cr['A']['raison'].split(' : ')[0]} ({d.get('note_date') or 'date inconnue'}) {cr['A']['lien'] or ''}")
    since = d.get("en_service_depuis")
    lines.append(f"SOLUTION : {d.get('solution') or d['nom']}" + (f", en service depuis {since}" if since and since != "inconnu" else ""))
    backed = cr["D"]["v"] == "OUI"
    lines.append(f"DERRIÈRE : {cr['D']['raison']} [PROUVÉ] {cr['D']['lien']}" if backed else "DERRIÈRE : non confirmé")
    g = next((f for f in d["faits"] if f["lien"] == cr["G"].get("lien") and f.get("interpretation")), None)
    if g:
        lines.append(f"INDICE CACHÉ : {g['fait']} → {g['interpretation']} [INDICE] ; explication banale : {g.get('explication_banale') or 'inconnue'} {g['lien']}")
    else:
        lines.append("INDICE CACHÉ : aucun")
    if d.get("token"):
        rise = f"{w['hausse']:+.0%}" if w.get("hausse") is not None else "inconnu"
        since_note = d.get("depuis_note")
        extra = f" | depuis la note du {since_note['date']} : {since_note['hausse']:+.0%}" if since_note and since_note.get("hausse") is not None else ""
        lines.append(f"PRIX : actuel {market.fp(q.get('prix'))} | depuis T0 : {rise}{extra}")
        if w.get("emax"):
            lines.append(f"FENÊTRE : jusqu'au {day(w['date_limite'])}, pas au-dessus de {market.fp(w['emax'])}")
            if w["statut"] == "🔴":
                lines.append(f"Ne pas courir après. Redeviendrait intéressant sous {market.fp(w['emax'])} avec un nouveau déclencheur.")
        else:
            lines.append("FENÊTRE : non calculable")
        if d.get("declencheurs"):
            t = d["declencheurs"][-1]
            lines.append(f"DÉCLENCHEUR : {t['quoi']} ({t['date']}) {t['lien']}")
    c = d.get("catalyseur")
    lines.append(f"CATALYSEUR : {c['quoi']}, {c['date'] or 'pas de date connue'}, {c['url']}" if c and c.get("quoi") else "CATALYSEUR : pas de date connue")
    if d.get("token") and w.get("t1"):
        lines.append(f"SORTIE : allège à {market.fp(w['t1'])}" + (f", reste à T2 {market.fp(w['t2'])}" if w.get("t2") else ", reste en stop suiveur")
                     + f" | invalidé sous {market.fp(w['s'])} | au plus tard le "
                     + day(db.iso(time_exit((c or {}).get("date"), w["date_limite"]))))
    u = d.get("unlock")
    if u and u.get("date"):
        kind = " [ESTIMÉ d'après l'évolution de l'offre]" if u.get("estime") else ""
        lines.append(f"UNLOCK : {u['date']} ({u.get('pct') or '?'} %){kind} {u['url']}")
    else:
        d30 = f" (offre en circulation {u['dilution_30j']:+.1f} % sur 30 j)" if u and u.get("dilution_30j") is not None else ""
        lines.append("UNLOCK : unlock inconnu" + d30)
    lines.append(f"CONTRE : {d['diable'].get('argument_principal')}")
    ct = d.get("securite", {}).get("contrat")
    lines.append(f"CONTRAT : {ct['adresse']} ({ct['chaine']}), {ct['lien']}" if ct else "CONTRAT : non confirmé par le site officiel")
    if d["couleur"] in ("⚪", "✖"):
        lines.append(f"STATUT : {d['motif']}")
    lines.append("Radar informe, ne promet rien et ne trade pas.")
    return "\n".join(lines)


def immediate_quota_left():
    start = local(db.now()).replace(hour=0, minute=0, second=0, microsecond=0)
    n = db.one("SELECT COUNT(*) n FROM alertes WHERE ts>=? AND genre IN ('ouverture','changement')",
               db.iso(start.astimezone(ZoneInfo("UTC"))))["n"]
    return config.cfg()["alertes"]["immediates_max_par_jour"] - n


def immediate(message, genre, dossier_id=None):
    """Alerte immédiate, limitée à 3 par jour (hors sorties) ; le surplus va au récap."""
    if genre != "sortie" and immediate_quota_left() <= 0:
        db.event("recap", "Alerte différée au récap (limite quotidienne) : " + message.splitlines()[0])
        return False
    send(message, genre, dossier_id)
    return True


def journal(did, d):
    w, q = d["fenetre"], d.get("prix") or {}
    plan = {"t1": w.get("t1"), "s": w.get("s"), "date_limite": w.get("date_limite"), "regles": "⅓ à T1 puis invalidation au prix d'entrée ; "
            "⅓ après l'annonce si le volume retombe ; reste en stop suiveur ; sortie immédiate sous S ou thèse cassée"}
    db.run("INSERT INTO journal(dossier_id,slug,symbole,ts,couleur,score,prix,fenetre,plan) VALUES(?,?,?,?,?,?,?,?,?)",
           did, d["slug"], d["symbole"], db.iso(), d["couleur"], d["score"], q.get("prix"), json.dumps(w), json.dumps(plan))


def on_dossier(did, d, prev, already_alerted):
    open_colors = ("🟢", "🟠")
    if not already_alerted:
        if d["couleur"] in open_colors and immediate(format_alert(d), "ouverture", did):
            d["position"] = {"entree": d["prix"]["prix"], "s": d["fenetre"]["s"], "t1": d["fenetre"]["t1"], "t2": d["fenetre"].get("t2"), "plus_haut": d["prix"]["prix"],
                             "mentions0": d["reference"].get("mentions", 0), "volume0": d["reference"].get("volume"),
                             "catalyseur": (d.get("catalyseur") or {}).get("date"), "date_limite": d["fenetre"]["date_limite"], "signales": [], "depuis": db.iso()}
            db.run("UPDATE dossiers SET alerte_le=?, donnees=? WHERE id=?", db.iso(), json.dumps(d, default=str), did)
            journal(did, d)
        return
    if not prev:
        return
    changes = []
    for k in "ABGCDE":
        a, b = prev["criteres"].get(k, {}).get("v"), d["criteres"].get(k, {}).get("v")
        if a == "OUI" and b != "OUI":
            changes.append(f"le critère {k} ({scoring.NOMS[k]}) tombe : {b}")
    lim = config.cfg()["decision"]["alerte"]
    if prev["score"] >= lim > d["score"]:
        changes.append(f"le score passe sous {lim} ({d['score']:.0f})")
    if prev["couleur"] != d["couleur"]:
        changes.append(f"couleur {prev['couleur']} → {d['couleur']}")
    a, b = (prev.get("catalyseur") or {}).get("date"), (d.get("catalyseur") or {}).get("date")
    if a and b and a != b:
        changes.append(f"catalyseur {'avancé' if b < a else 'reporté'} : {a} → {b}")
    if changes:
        immediate(f"⚠️ [{d['symbole']}] {d['nom']} : " + " ; ".join(changes) + f"\nradar dossier {d['symbole']}", "changement", did)
