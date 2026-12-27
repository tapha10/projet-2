import os
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("RADAR_DATA", ROOT / "data"))
ALERTES = ROOT / "alertes"
INBOX = ROOT / "inbox"
_cfg = None
ENV_KEYS = set()


def load_env():
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if v:
                os.environ.setdefault(k, v)
                ENV_KEYS.add(k)


def cfg():
    global _cfg
    if _cfg is None:
        load_env()
        _cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        for d in (DATA, ALERTES, INBOX):
            d.mkdir(parents=True, exist_ok=True)
    return _cfg
