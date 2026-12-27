"""Tri local gratuit : mots-clés + similarité (petit modèle local, sinon hachage)."""
import hashlib
import re
import threading

import numpy as np

from . import config, db

_model = None
_lock = threading.Lock()
DOMAIN = re.compile(r"crypto|token|blockchain|on-?chain|defi|dex\b|exchange|stablecoin|ethereum|solana|bitcoin|perp|"
                    r"derivative|options?\b|settlement|custody|wallet|liquidity|lending|yield|rwa|tokeni[sz]|oracle|rollup|"
                    r"smart contract|trading|payments?|collateral|staking|bridge", re.I)
CUES = re.compile(r"problem|challenge|lack(s|ing)?\b|missing|no (good |easy |native )?way|cannot|can't|unable|friction|"
                  r"fragment|inefficien|expensive|bottleneck|pain point|need(s|ed)? (a|an|to|for|better)|demand for|"
                  r"we('d| would) (love|like) to (see|fund)|request for|opportunity|would be (great|useful|valuable)|"
                  r"shortcoming|limitation|risk of|vulnerab|unsolved|gap\b|want(s|ed)? (exposure|access)|"
                  r"manque|besoin|problème|impossible", re.I)
ANCHORS = ["a financial institution describes an unsolved problem with crypto market infrastructure",
           "we want to fund a project that solves this need in decentralized finance",
           "traders complain that existing exchanges lack this feature",
           "investors want exposure to a market that is not yet available on-chain"]


def _load():
    global _model
    if _model is None:
        try:
            from model2vec import StaticModel
            _model = StaticModel.from_pretrained(config.cfg()["tri"]["modele_local"])
        except Exception as e:  # repli sans modèle
            db.event("tri", f"Modèle local indisponible ({e}) : similarité par hachage de mots")
            _model = False
    return _model


def embed(texts):
    with _lock:
        m = _load()
    if m:
        v = np.asarray(m.encode(list(texts)), dtype=np.float32)
    else:
        v = np.zeros((len(texts), 512), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in re.findall(r"[a-z]{3,}", t.lower()):
                v[i, int(hashlib.md5(w.encode()).hexdigest()[:8], 16) % 512] += 1
    n = np.linalg.norm(v, axis=1, keepdims=True)
    return v / np.where(n == 0, 1, n)


def to_blob(v):
    return np.asarray(v, dtype=np.float32).tobytes()


def from_blob(b):
    return np.frombuffer(b, dtype=np.float32)


def split_passages(t, size=1400):
    paras, out, cur = t.split("\n"), [], ""
    for p in paras:
        while len(p) > size:
            out.append(p[:size])
            p = p[size:]
        if len(cur) + len(p) > size and cur:
            out.append(cur)
            cur = ""
        cur += p + "\n"
    if cur.strip():
        out.append(cur)
    return out


def score_passages(passages):
    """Score = indices de problème + vocabulaire du domaine + proximité sémantique."""
    if not passages:
        return []
    anchors = embed(ANCHORS)
    emb = embed(passages)
    out = []
    for p, e in zip(passages, emb):
        cues, dom = len(CUES.findall(p)), len(DOMAIN.findall(p))
        sim = float((anchors @ e).max())
        s = min(cues, 4) * 0.8 + min(dom, 6) * 0.25 + max(sim, 0) * 3 if cues and dom else 0.0
        out.append(s)
    return out


def queue_passages(doc_id, t, lot):
    c = config.cfg()["tri"]
    ps = split_passages(t)
    scored = sorted(zip(score_passages(ps), ps), key=lambda x: -x[0])
    for s, p in scored[:min(10, c["passages_max_par_document"] + len(t) // 12000)]:  # long document = plus de passages
        if s >= c["score_min_passage"]:
            db.run("INSERT INTO passages(doc_id,texte,score,lot,cree) VALUES(?,?,?,?,?)", doc_id, p, s, lot, db.iso())
