"""Persistent JSON state with atomic writes (survives restarts)."""
import json, os, tempfile

DEFAULT = {"positions": {}, "realized": 0.0, "fees": 0.0, "trades": 0, "wins": 0,
           "killed": False, "halt_day": None, "day": None, "day_start_realized": 0.0,
           "last_bar_ts": {}, "pending": {}, "started_at": None}


def load(path):
    if not os.path.exists(path):
        s = json.loads(json.dumps(DEFAULT))
        return s
    with open(path) as fh:
        s = json.load(fh)
    for k, v in DEFAULT.items():
        s.setdefault(k, json.loads(json.dumps(v)))
    return s


def save(path, state):
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".state.")
    with os.fdopen(fd, "w") as fh:
        json.dump(state, fh, indent=1, sort_keys=True)
        fh.flush(); os.fsync(fh.fileno())
    os.replace(tmp, path)
