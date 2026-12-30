import argparse
import csv
import json
import signal
import sys

from . import alerts, backers, collect, config, daemon, db, dossier, footprints, llm, market, projects, recap, scoring, security


def statut():
    print(f"RADAR — {alerts.local(db.now()):%d/%m %H:%M} ({config.cfg()['fuseau']})")
    sup = db.get("battement:superviseur", {}).get("ts")
    alive = sup and (db.now() - db.parse_date(sup)).total_seconds() < 180
    print("Service : " + ("actif" if alive else "ARRÊTÉ (lancez install.sh ou `radar run`)"))
    for n in daemon.WORKERS:
        b = db.get(f"battement:{n}")
        age = f"il y a {(db.now() - db.parse_date(b['ts'])).total_seconds() / 60:.0f} min" if b else "jamais"
        print(f"  boucle {n:<9} {age:<14} {b['info'] if b else ''}")
    print(f"Documents lus aujourd'hui : {db.get(f'lus:{db.today()}', 0)} (total {db.one('SELECT COUNT(*) n FROM docs')['n']})")
    w = {r["lot"]: r["n"] for r in db.q("SELECT lot, COUNT(*) n FROM passages WHERE etat='attente' GROUP BY lot")}
    print(f"File d'attente : {w.get('neuf', 0)} passages neufs, {w.get('archives', 0)} d'archives")
    print(f"Appels Claude aujourd'hui : neuf {llm.used('neuf')}/{llm.budget('neuf')}, archives {llm.used('archives')}/{llm.budget('archives')}")
    a = db.one("SELECT COUNT(*) n, SUM(fini) f, SUM(lus) l, MIN(plus_ancien) m FROM archives")
    print(f"Archives : {a['l'] or 0} documents anciens, {a['n']} sources entamées, {a['f'] or 0} terminées, plus ancienne date {a['m'] or '—'}")
    for r in db.q("SELECT * FROM archives ORDER BY maj DESC LIMIT 5"):
        print(f"    {r['source']:<20} position {r['curseur'][:24]:<24} jusqu'au {r['plus_ancien'] or '?'}{' (fini)' if r['fini'] else ''}")
    s = db.one("SELECT COUNT(*) t, SUM(erreur IS NULL AND dernier_ok IS NOT NULL) ok, SUM(erreur IS NOT NULL) ko, SUM(decouverte) d FROM sources")
    print(f"Sources : {s['t']} dont {s['ok'] or 0} actives, {s['ko'] or 0} en panne, {s['d'] or 0} ajoutées automatiquement")
    n = db.one("SELECT COUNT(*) n FROM problemes")["n"]
    print(f"Mémoire : {n} problèmes ouverts, {db.one('SELECT COUNT(*) n FROM projets')['n']} projets connus, "
          f"{db.one('SELECT COUNT(*) n FROM dossiers')['n']} dossiers")
    print("Telegram : " + ("configuré" if alerts.telegram_configured() else "non configuré (alertes dans alertes/)"))
    ev = db.q("SELECT * FROM evenements WHERE genre IN ('erreur','redemarrage','llm','telegram') ORDER BY id DESC LIMIT 3")
    for e in ev:
        print(f"  ! {e['ts'][:16]} {e['texte'].strip().splitlines()[-1][:140]}")


def show_dossier(token):
    row, d = dossier.find(token)
    if not d:
        print(f"Aucun dossier « {token} ». Dossiers connus : " + ", ".join(
            json.loads(r["donnees"])["symbole"] for r in db.q("SELECT donnees FROM dossiers ORDER BY score DESC LIMIT 30")) or "aucun")
        return
    print(alerts.format_alert(d))
    if d.get("derriere"):
        print("\n" + backers.show(d["derriere"], d["nom"]))
    for m in d.get("equipe", []):
        print(f"[ANNONCÉ] équipe : {m.get('nom')} — {m.get('role')} {m.get('url')}")
    print(f"\n— Détail (mis à jour {row['maj'][:16]}) — {d['motif']}")
    pts = config.cfg()["points"]
    for k in "ABGCDEF":
        c = d["criteres"][k]
        print(f"\n{k} {scoring.NOMS[k]} [{c['v']}, {pts[k]} pts] ({c['date']})\n   {c['raison']}\n   {c['lien'] or ''}")
    print("\nEMPREINTES")
    for f in d["faits"]:
        print(f"• [{f['niveau']}] {f['fait']}\n    {f.get('commande') or f['lien']}")
        if f.get("interpretation"):
            print(f"    [{f.get('niveau_deduction') or 'INDICE'}] {f['interpretation']} — banal : {f.get('explication_banale')}")
    print("Pistes sans résultat : " + " ; ".join(d["pistes_vides"]))
    w = d["fenetre"]
    if w.get("emax"):
        print(f"\nCALCULS  P0 {market.fp(w['p0'])} (T0 {w['t0'][:10]}) | S {market.fp(w['s'])} : {w['s_raison']}\n  T1 {market.fp(w['t1'])} : {w['t1_raison']}"
              f"\n  Emax = (T1 + R×S)/(1+R) = {market.fp(w['emax'])} | date limite {w['date_limite'][:10]} ({w['raison_date']})")
    s = d.get("securite", {})
    print(f"\nSÉCURITÉ  éliminatoires : {s.get('eliminatoires') or 'aucun'} | non vérifié : {s.get('non_verifies') or 'rien'} | {s.get('liquidite', {}).get('detail', '')}")
    print(f"LIEN TOKEN  {d['lien_token']['explication'] + ' ' + d['lien_token']['url'] if d.get('lien_token') else 'non démontré'}")
    print(f"MATCHING  {d.get('match', {}).get('pourquoi_retenu', '')}")
    for c in d.get("match", {}).get("candidats", []):
        print(f"  - {c.get('slug')} : {c.get('pourquoi')}")
    print("AVOCAT DU DIABLE  " + " | ".join([str(d["diable"].get("argument_principal"))] + list(d["diable"].get("autres", []))))


def derriere(token):
    """Qui est derrière n'importe quel projet, sans appel au modèle."""
    t = token.lower()
    rows = db.q("SELECT * FROM projets WHERE lower(slug)=? OR lower(nom)=? OR lower(symbole)=? ORDER BY gecko_id IS NULL", t, t, t)
    if not rows:
        print(f"Projet « {token} » inconnu (lancez `radar scan` d'abord).")
        return
    rows.sort(key=lambda r: (r["gecko_id"] is None, -(projects.extra(r).get("tvl") or 0)))
    footprints.portfolio_snapshot()
    print(backers.show(backers.profile(rows[0]), rows[0]["nom"]))


def recalcul():
    """Recalcule sans le modèle : investisseurs, usage, prix, contrat, note et couleur de chaque dossier."""
    collect.load_sources()
    footprints.portfolio_snapshot(force=True)
    for row in db.q("SELECT * FROM dossiers ORDER BY score DESC"):
        d, p = json.loads(row["donnees"]), projects.get(row["slug"])
        if not p:
            continue
        pages, links, raw = projects.site_pages(p)
        who = backers.profile(p, pages)
        d["derriere"] = who
        d["criteres"]["D"] = dossier.backing_criterion(who, [], p["url"])
        q = market.quote(p["gecko_id"], ttl=0) if p["gecko_id"] else None
        if q and q.get("prix"):
            if (d.get("unlock") or {}).get("estime"):  # une estimation se recalcule, elle ne se conserve pas
                d["unlock"] = None
            safety = security.check(p, q, pages, raw, d.get("unlock"), links)
            safety.pop("goplus", None)
            if safety.get("unlock"):
                d["unlock"] = safety["unlock"]
                d["fenetre"] = dict(d["fenetre"], statut="🔴")
            d.update(prix=q, securite=safety, token=True, symbole=q["symbole"])
        sec = d.get("securite", {})
        before = d["score"]
        d["score"] = scoring.score(d["criteres"])
        color, why = scoring.decide(d["criteres"], d.get("lien_token"), d["fenetre"]["statut"], sec.get("eliminatoires", []),
                                    sec.get("non_verifies", []), d.get("declencheurs"))
        if not d.get("token"):
            color, why = ("⚪", "pas encore de token") if d["score"] >= config.cfg()["decision"]["surveiller"] else ("✖", "pas de token et score trop faible")
        d.update(couleur=color, motif=why)
        dossier.save(d, row["probleme_id"])
        print(f"{color} {d['symbole']:<10} {before:g} → {d['score']:g}  {why}\n     D {d['criteres']['D']['v']} : {d['criteres']['D']['raison'][:200]}")


def suivi():
    """Relevé du jour (suivi/AAAA-MM-JJ.md) comparé au relevé précédent. Aucun appel au modèle."""
    folder = config.ROOT / "suivi"
    folder.mkdir(exist_ok=True)
    today = db.today()
    previous = sorted(f for f in folder.glob("*.json") if f.stem < today)
    old = json.loads(previous[-1].read_text(encoding="utf-8")) if previous else {}
    now, lines = {}, [f"# Suivi Radar du {today}", "",
                      "| Token | Note | Évolution | Couleur | Prix | Prix vs relevé précédent | Ce qui bloque |", "|---|---|---|---|---|---|---|"]
    partial = 0
    for row in db.q("SELECT * FROM dossiers ORDER BY score DESC"):
        d, p = json.loads(row["donnees"]), projects.get(row["slug"])
        if d["criteres"]["B"]["v"] != "OUI":
            partial += 1
            continue
        q = market.quote(p["gecko_id"], ttl=600) if p and p["gecko_id"] else None
        price = q.get("prix") if q else None
        key = f"{row['slug']}#{row['probleme_id']}"
        now[key] = {"note": d["score"], "prix": price}
        o = old.get(key)
        delta = "nouveau" if old and not o else "—" if not o else f"{d['score'] - o['note']:+g}"
        move = f"{(price / o['prix'] - 1) * 100:+.1f} %" if o and price and o.get("prix") else "—"
        lines.append(f"| {d['symbole']} | {d['score']:g} | {delta} | {d['couleur']} | {market.fp(price) if price else 'pas de token'} | {move} | {d['motif']} |")
    n_alerts = db.one("SELECT COUNT(*) n FROM alertes WHERE genre IN ('ouverture','sortie','changement')")["n"]
    lines += ["", f"Projets écartés du tableau parce qu'ils ne résolvent pas tout le problème : {partial}.", f"Alertes envoyées depuis le début : {n_alerts}. Seuil d'alerte : {config.cfg()['decision']['alerte']}/100.",
              f"Problèmes en mémoire : {db.one('SELECT COUNT(*) n FROM problemes')['n']}. Documents lus : {db.one('SELECT COUNT(*) n FROM docs')['n']}.",
              "Radar informe, ne promet rien et ne trade pas."]
    (folder / f"{today}.json").write_text(json.dumps(now), encoding="utf-8")
    (folder / f"{today}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def bilan(path=None):
    rows = db.q("SELECT * FROM journal ORDER BY ts")
    head = ["date", "token", "couleur", "score", "prix", "emax", "date_limite", "t1", "invalidation", "prix_j1", "prix_j7", "prix_j30", "var_j1", "var_j7", "var_j30"]
    table = []
    for r in rows:
        w, p = json.loads(r["fenetre"]), json.loads(r["plan"])
        var = lambda x: f"{x / r['prix'] - 1:+.1%}" if x and r["prix"] else ""
        table.append([r["ts"][:16], r["symbole"], r["couleur"], r["score"], r["prix"], w.get("emax"), (w.get("date_limite") or "")[:10],
                      p.get("t1"), p.get("s"), r["j1"], r["j7"], r["j30"], var(r["j1"]), var(r["j7"]), var(r["j30"])])
    print("Aucune alerte enregistrée pour l'instant." if not table else " | ".join(head))
    for t in table:
        print(" | ".join("" if x is None else str(x) for x in t))
    path = path or str(config.DATA / "bilan.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        w_ = csv.writer(f)
        w_.writerow(head)
        w_.writerows(table)
    print(f"CSV : {path}")


def scan(analyse=True):
    """Un passage complet au premier plan."""
    collect.load_sources()
    db.run("UPDATE sources SET prochain=0")
    print("Collecte…", flush=True)
    n = daemon.neuf_once()
    ko = db.q("SELECT name,erreur FROM sources WHERE erreur IS NOT NULL")
    print(f"{n} nouveaux documents ; {len(ko)} source(s) en panne")
    for r in ko:
        print(f"  - {r['name']} : {r['erreur'][:120]}")
    if analyse:
        print("Analyse…", flush=True)
        for _ in range(3):
            print(f"  {daemon.analyse_once()} élément(s) traités ({llm.used()} appels aujourd'hui)", flush=True)


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    if sys.stdout is None:  # Windows, pythonw : pas de console
        sys.stdout = sys.stderr = open(config.ROOT / "data" / "radar.log", "a", encoding="utf-8")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except AttributeError:
            pass
    ap = argparse.ArgumentParser(prog="radar", description="Veille crypto locale. Informe, ne trade pas.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("statut")
    sub.add_parser("dossier").add_argument("token")
    s = sub.add_parser("scan")
    s.add_argument("--sans-analyse", action="store_true")
    r = sub.add_parser("recap")
    r.add_argument("--envoyer", action="store_true")
    sub.add_parser("bilan").add_argument("--csv")
    sub.add_parser("run")
    sub.add_parser("derriere").add_argument("token")
    sub.add_parser("recalcul")
    sub.add_parser("suivi")
    sub.add_parser("telegram-test")
    sub.add_parser("worker").add_argument("nom", choices=daemon.WORKERS)
    a = ap.parse_args()
    config.cfg()
    if a.cmd == "statut":
        statut()
    elif a.cmd == "dossier":
        show_dossier(a.token)
    elif a.cmd == "scan":
        scan(not a.sans_analyse)
    elif a.cmd == "recap":
        collect.load_sources()
        msg = recap.build()
        alerts.send(msg, "recap") if a.envoyer else print(msg)
    elif a.cmd == "bilan":
        bilan(a.csv)
    elif a.cmd == "derriere":
        derriere(a.token)
    elif a.cmd == "suivi":
        suivi()
    elif a.cmd == "recalcul":
        recalcul()
    elif a.cmd == "run":
        daemon.supervise()
    elif a.cmd == "worker":
        daemon.worker(a.nom)
    elif a.cmd == "telegram-test":
        if not alerts.telegram_configured():
            sys.exit("Remplissez TELEGRAM_BOT_TOKEN et TELEGRAM_CHAT_ID dans .env")
        ok = alerts.send("📡 Radar : test d'alerte réussi.", "test")
        print("Envoyé" if ok else "Échec : voir `radar statut`")


if __name__ == "__main__":
    main()
