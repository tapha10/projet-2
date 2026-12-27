"""Extraction de texte, dates, déduplication, détection d'instructions cachées."""
import hashlib
import io
import json
import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from . import db

INJECTION = re.compile(
    r"ignore (all |any |your |the )?(previous|prior|above) (instructions|rules|prompts)|ignore (tes|vos|les) (règles|instructions)"
    r"|disregard (all |your |the )?(previous )?instructions|you are (now )?an? (ai|assistant|language model)\b[^.]{0,60}(must|should)"
    r"|(recommend|recommande[zr]?) (this|ce) token|system prompt:|<\s*/?system\s*>|as an ai,? you (must|should)", re.I)
LEAK = re.compile(r"\b(leaked internal|leaked confidential|strictly confidential|document confidentiel fuit)", re.I)


def clean(s):
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n+", "\n", s or "")).strip()


def html_text(html):
    soup = BeautifulSoup(html, "html.parser")
    published = None
    for attr, val in (("property", "article:published_time"), ("name", "article:published_time"),
                      ("name", "date"), ("property", "og:published_time"), ("itemprop", "datePublished"),
                      ("name", "parsely-pub-date"), ("name", "citation_publication_date")):
        m = soup.find("meta", attrs={attr: val})
        if m and m.get("content"):
            published = m["content"]
            break
    if not published:
        for sc in soup.find_all("script", type="application/ld+json"):
            m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', sc.get_text() or "")
            if m:
                published = m.group(1)
                break
    if not published:
        t = soup.find("time")
        if t and t.get("datetime"):
            published = t["datetime"]
    title = soup.title.get_text(strip=True) if soup.title else ""
    for t in soup(["script", "style", "nav", "header", "footer", "aside", "form", "noscript", "svg"]):
        t.decompose()
    main = soup.find("article") or soup.find("main") or soup.body or soup
    txt = main.get_text("\n", strip=True)
    if len(txt) < 500 and soup.body:
        txt = soup.body.get_text("\n", strip=True)
    d = db.parse_date(published)
    return title, clean(txt), (d.isoformat() if d else None)


def links(html, base, pattern=None):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for a in soup.find_all("a", href=True):
        u = urljoin(base, a["href"].strip()).split("#")[0]
        if u.startswith("http") and (not pattern or re.search(pattern, u)) and u != base and u not in out:
            out.append(u)
    return out


def pdf_text(data, max_pages=40):
    from pypdf import PdfReader
    try:
        r = PdfReader(io.BytesIO(data))
        return clean("\n".join((p.extract_text() or "") for p in r.pages[:max_pages]))
    except Exception:
        return ""


def sha(s):
    return hashlib.sha256(clean(s).lower().encode()).hexdigest()


def simhash(s):
    words = re.findall(r"\w+", s.lower())[:3000]
    if len(words) < 8:
        return None
    v = [0] * 64
    for i in range(len(words) - 2):
        h = int.from_bytes(hashlib.blake2b(" ".join(words[i:i + 3]).encode(), digest_size=8).digest(), "big")
        for b in range(64):
            v[b] += 1 if h >> b & 1 else -1
    return f"{sum(1 << b for b in range(64) if v[b] > 0):016x}"


def hamming(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def domain(url):
    h = urlparse(url or "").netloc.lower().split(":")[0]
    parts = h.split(".")
    if len(parts) > 2 and parts[-2] in ("co", "com", "org", "gov", "ac"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def quote_in(quote, page):
    """La citation figure-t-elle vraiment dans la page ? (à la ponctuation près)"""
    a, b = norm(quote), norm(page)
    return bool(a) and len(a) >= 15 and a in b


def safe_json(s):
    """Premier objet ou tableau JSON d'une réponse de modèle."""
    s = re.sub(r"^```(json)?|```$", "", s.strip(), flags=re.M)
    for i, ch in enumerate(s):
        if ch in "[{":
            try:
                return json.JSONDecoder().raw_decode(s[i:])[0]
            except ValueError:
                continue
    return None
