"""Service permanent : un superviseur et quatre boucles en processus séparés."""
import subprocess
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta

from . import alerts, collect, config, db, discover, dossier, extract, footprints, http, llm, market, monitor, projects, recap

WORKERS = ("neuf", "archives", "sources", "analyste")


def guard(label, fn, *a):
    try:
        return fn(*a)
    except llm.Quota:
        raise
    except Exception as e:
        db.event("erreur", f"{label} : {type(e).__name__}: {e}")
        print(f"[{label}] {traceback.format_exc()}", file=sys.stderr, flush=True)
        return None


def neuf_once():
    """Boucle 1 : sans modèle (prix, annonces, diffs) ; les bons passages partent en file."""
    total = 0
    db.put("neuf_occupe", True)
    with ThreadPoolExecutor(8) as pool:  # sites différents en parallèle, limite de débit par site
        jobs = {pool.submit(collect.fetch_source, row): row["name"] for row in collect.due_sources()}
        for job in as_completed(jobs):
            db.beat("neuf", jobs[job])
            total += guard(jobs[job], job.result) or 0
    total += guard("inbox", collect.inbox) or 0
    total += guard("imap", collect.imap) or 0
    db.put("neuf_occupe", False)
    db.beat("neuf", "projets et prix")
    guard("projets", projects.refresh)
    guard("portefeuilles", footprints.portfolio_snapshot)
    guard("sorties", monitor.exits)
    guard("journal", monitor.journal_prices)
    guard("recap", recap.maybe_send)
    guard("cache", http.purge_cache)
    # alertes Telegram non parties (réseau coupé)
    if alerts.telegram_configured():
        for r in db.q("SELECT id,message FROM alertes WHERE envoyee=0 AND ts>=?", db.iso(db.now() - timedelta(hours=12))):
            alerts.deliver(r["id"], r["message"])
    db.beat("neuf", f"{total} nouveaux documents")
    return total


def archives_once():
    """Boucle 2 : remonte le temps quand la boucle 1 n'a rien à traiter."""
    if db.get("neuf_occupe"):
        db.beat("archives", "attend la boucle du neuf")
        return 0
    waiting = db.one("SELECT COUNT(*) n FROM passages WHERE etat='attente' AND lot='archives'")["n"]
    if waiting > 3000:
        db.beat("archives", "file pleine, collecte suspendue")
        return 0
    rows = db.q("SELECT s.*, a.maj m FROM sources s LEFT JOIN archives a ON a.source=s.name "
                "WHERE COALESCE(a.fini,0)=0 ORDER BY COALESCE(a.maj,''), s.poids DESC")
    for row in rows:
        import json
        spec = json.loads(row["spec"])
        if not spec.get("archive") and spec["type"] != "sitemap":
            continue
        db.beat("archives", row["name"])
        try:
            n = collect.archive_step(row)
        except Exception as e:
            db.event("archives", f"{row['name']} : {type(e).__name__}: {e}")
            db.run("INSERT OR IGNORE INTO archives(source,curseur) VALUES(?,'null')", row["name"])
            db.run("UPDATE archives SET maj=? WHERE source=?", db.iso(), row["name"])
            n = 0
        db.beat("archives", f"{row['name']} : {n} document(s)")
        return n
    db.beat("archives", "toutes les archives lues")
    return 0


def analyse_once():
    """Extraction par lots, matching, dossiers, recontrôles. S'arrête au quota : la file attend."""
    did = 0
    for lot in ("neuf", "archives"):
        if llm.remaining(lot) <= 0:
            continue
        db.beat("analyste", f"extraction {lot}")
        try:
            did += extract.extract_batch(lot)
        except llm.Quota:
            pass
    guard("projets nouveaux", dossier.rematch_new_projects)
    guard("rejets", monitor.reopen_rejected)
    if db.one("SELECT 1 FROM projets LIMIT 1"):
        try:
            free = max(("neuf", "archives"), key=llm.remaining)
            pbs = dossier.next_problems() if llm.remaining(free) >= 4 else []
            if pbs:
                db.beat("analyste", f"matching de {len(pbs)} problèmes")
                since = db.iso(db.now() - timedelta(days=21))
                recent = any(extract.stats(pb["id"])["dernier"] >= since for pb in pbs)
                want = "neuf" if recent else "archives"
                lot = want if llm.remaining(want) >= 4 else free
                for pid, slug, info in dossier.match(pbs, lot):
                    guard("dossier", dossier.build, slug, pid, info, lot)
                did += len(pbs)
            else:
                did += bool(guard("recontrôle", monitor.daily_rechecks))
        except llm.Quota:
            pass
    db.beat("analyste", "en attente" if llm.used() < config.cfg()["llm"]["appels_max_par_jour"] else "quota du jour atteint")
    return did


def worker(name):
    c = config.cfg()["boucles"]
    collect.load_sources()
    while True:
        try:
            if name == "neuf":
                start = time.time()
                neuf_once()
                pause = max(30, c["neuf_minutes"] * 60 - (time.time() - start))
            elif name == "archives":
                archives_once()
                pause = c["archives_pause_secondes"]
            elif name == "analyste":
                analyse_once()
                pause = c["analyse_pause_secondes"]
            else:
                last = db.get("decouverte_le", "")
                if last < db.iso(db.now() - timedelta(hours=c["sources_heures"])) and db.one("SELECT COUNT(*) n FROM docs")["n"] > 100:
                    db.beat("sources", "découverte")
                    discover.discover()
                    db.put("decouverte_le", db.iso())
                db.beat("sources", "en attente")
                pause = 600
        except Exception:
            db.event("erreur", f"boucle {name} : {traceback.format_exc()[-800:]}")
            pause = 120
        end = time.time() + pause
        while time.time() < end:
            time.sleep(min(60, max(1, end - time.time())))
            prev = db.get(f"battement:{name}", {})
            db.beat(name, prev.get("info", ""))


def spawn(name):
    db.beat(name, "démarrage")
    return subprocess.Popen([sys.executable, "-m", "radarlib.cli", "worker", name], cwd=config.ROOT)


def supervise():
    stall = timedelta(minutes=config.cfg()["boucles"]["blocage_minutes"])
    collect.load_sources()
    db.put("neuf_occupe", False)
    db.put("superviseur", {"depuis": db.iso()})
    procs = {n: spawn(n) for n in WORKERS}
    print("Radar tourne. Ctrl+C pour arrêter.", flush=True)
    restarts = {}
    try:
        while True:
            time.sleep(30)
            db.beat("superviseur")
            for n, p in procs.items():
                beat = db.get(f"battement:{n}", {}).get("ts")
                stalled = beat and db.now() - db.parse_date(beat) > stall
                if p.poll() is None and not stalled:
                    continue
                why = "muette depuis plus de 30 min" if stalled else f"arrêtée (code {p.returncode})"
                if p.poll() is None:
                    p.kill()
                    p.wait(timeout=30)
                procs[n] = spawn(n)
                restarts[n] = restarts.get(n, 0) + 1
                db.event("redemarrage", f"boucle {n} {why}")
                if restarts[n] <= 3 or restarts[n] % 20 == 0:
                    alerts.send(f"⚠️ Radar : la boucle « {n} » était {why} ; redémarrée.", "panne")
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs.values():
            p.terminate()
