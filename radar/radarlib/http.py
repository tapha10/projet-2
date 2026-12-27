"""Téléchargement poli : robots.txt, limite par site, cache."""
import json
import threading
import time
import urllib.robotparser
from urllib.parse import urlparse

import requests

from . import config, db

_last = {}
_robots = {}
_locks = {}
_blocked = {}
_session = requests.Session()
# Hôtes d'API publiques documentées : l'usage est régi par leur documentation, pas par robots.txt.
API_HOSTS = {"api.llama.fi", "coins.llama.fi", "api.coingecko.com", "api.dexscreener.com", "api.gopluslabs.io",
             "hub.snapshot.org", "api.github.com", "hn.algolia.com", "efts.sec.gov", "api.certspotter.com",
             "rdap.org", "itunes.apple.com", "api.telegram.org", "api.farcaster.xyz", "archive.org",
             "api.kucoin.com", "www.okx.com", "api.hyperliquid.xyz", "api.gdeltproject.org",
             "boards-api.greenhouse.io", "base-rpc.publicnode.com", "arbitrum-one-rpc.publicnode.com",
             "optimism-rpc.publicnode.com", "bsc-rpc.publicnode.com", "polygon-bor-rpc.publicnode.com", "fapi.asterdex.com", "api.lever.co", "api.ashbyhq.com", "ethereum-rpc.publicnode.com"}
MAX_BYTES = 40_000_000


class Refused(Exception):
    pass


def _ua(host):
    ua = config.cfg()["reseau"]["agent"]
    import os
    if host.endswith("sec.gov") and os.environ.get("SEC_CONTACT_EMAIL"):
        ua = f"RadarVeille/1.0 {os.environ['SEC_CONTACT_EMAIL']}"
    return ua


def _wait(host):
    r = config.cfg()["reseau"]
    delay = r["delais_specifiques"].get(host, r["delai_par_site_secondes"])
    with _locks.setdefault(host, threading.Lock()):  # un seul accès à la fois par site
        dt = time.time() - _last.get(host, 0)
        if dt < delay:
            time.sleep(delay - dt)
        _last[host] = time.time()


def allowed(url):
    p = urlparse(url)
    host = p.netloc
    if host in API_HOSTS:
        return True
    rp, ts = _robots.get(host, (None, 0))
    if time.time() - ts > 86400:
        rp = urllib.robotparser.RobotFileParser()
        try:
            _wait(host)
            r = _session.get(f"{p.scheme}://{host}/robots.txt", headers={"User-Agent": _ua(host)}, timeout=20)
            if r.status_code >= 500:
                rp.disallow_all = True
            elif r.status_code >= 400:
                rp.allow_all = True
            else:
                rp.parse(r.text.splitlines())
        except requests.RequestException:
            rp.allow_all = True
        _robots[host] = (rp, time.time())
    return rp.can_fetch("RadarVeille", url)


def fetch(url, ttl=0, method="GET", headers=None, json_body=None, timeout=45):
    """Renvoie (statut, content_type, bytes). Lève Refused si robots.txt interdit."""
    key = url if json_body is None else url + "#" + json.dumps(json_body, sort_keys=True)
    if ttl:
        r = db.one("SELECT * FROM cache WHERE url=?", key)
        if r and time.time() - r["ts"] < ttl:
            return r["statut"], r["type"], r["corps"]
    if not url.startswith(("http://", "https://")):
        raise Refused("schéma non autorisé")
    host = urlparse(url).netloc
    if host.split(":")[0] in ("localhost", "127.0.0.1", "0.0.0.0") or host.startswith(("10.", "192.168.", "169.254.")):
        raise Refused("adresse locale")
    if _blocked.get(host, 0) > time.time():
        raise IOError(f"HTTP 429 : {host} demande d'attendre")
    if not allowed(url):
        raise Refused(f"robots.txt interdit {url}")
    h = {"User-Agent": _ua(host), "Accept": "*/*"}
    h.update(headers or {})
    import os
    if host == "api.github.com" and os.environ.get("GITHUB_TOKEN"):
        h["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    if host == "api.coingecko.com" and os.environ.get("COINGECKO_DEMO_KEY"):
        h["x-cg-demo-api-key"] = os.environ["COINGECKO_DEMO_KEY"]
    for attempt in range(3):
        _wait(host)
        r = _session.request(method, url, headers=h, json=json_body, timeout=timeout, stream=True)
        if r.status_code == 429:
            wait = r.headers.get("Retry-After", "")
            wait = int(wait) if wait.isdigit() else 15 * (attempt + 1)
            if attempt < 2 and wait <= 30:
                time.sleep(wait)
                continue
            _blocked[host] = time.time() + min(wait, 3600)
        break
    body = b""
    for chunk in r.iter_content(65536):
        body += chunk
        if len(body) > MAX_BYTES:
            break
    ctype = r.headers.get("Content-Type", "")
    if ttl and r.status_code < 400:
        db.run("INSERT OR REPLACE INTO cache(url,ts,statut,type,corps) VALUES(?,?,?,?,?)",
               key, time.time(), r.status_code, ctype, body)
    return r.status_code, ctype, body


def get_text(url, ttl=0, **kw):
    s, _, b = fetch(url, ttl=ttl, **kw)
    if s >= 400:
        raise IOError(f"HTTP {s} {url}")
    return b.decode("utf-8", "replace")


def get_json(url, ttl=0, **kw):
    return json.loads(get_text(url, ttl=ttl, **kw))


def try_json(url, ttl=0, **kw):
    try:
        return get_json(url, ttl=ttl, **kw)
    except Exception:
        return None


def purge_cache(days=3):
    db.run("DELETE FROM cache WHERE ts < ?", time.time() - days * 86400)
