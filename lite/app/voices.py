"""The voice library, in MeetingRecap's file format so both products share one: voiceprints.json {name: [print, ...]},
ignored_voices.json [print, ...] and rejected_matches.json {name: [print, ...]}. Matching rules are MeetingRecap's."""
import shutil
import numpy as np
from config import LIBRARY, load_json, save_json

DB, IGNORED, REJECTS = LIBRARY / "voiceprints.json", LIBRARY / "ignored_voices.json", LIBRARY / "rejected_matches.json"
MATCH = 0.35      # weakest score worth offering as a hint
CONFIDENT = 0.55  # auto-name only at or above this score...
MARGIN = 0.10     # ...this far ahead of the runner-up...
MIN_SPEECH = 10   # ...with at least this many seconds of the voice

def _unit(v): v = np.asarray(v, dtype=float); return v / (np.linalg.norm(v) or 1)

def library(): return load_json(DB, {}) or {}

def identify(emb, secs=0.0):
    """-> dict(name, hint, score, margin). `name` only for a confident match; a weaker candidate is just a hint."""
    rej = load_json(REJECTS, {}) or {}; scores = []
    for n, embs in library().items():
        if any(float(_unit(e) @ emb) >= 0.8 for e in rej.get(n, [])): continue
        scores.append((float(_unit(np.mean(embs, axis=0)) @ emb), n))
    scores.sort(reverse=True)
    if not scores: return dict(name=None, hint=None, score=-1.0, margin=0.0)
    best, bn = scores[0]; margin = best - (scores[1][0] if len(scores) > 1 else 0.0)
    r = dict(name=None, hint=None, score=round(best, 3), margin=round(margin, 3))
    if best >= CONFIDENT and margin >= MARGIN and secs >= MIN_SPEECH: r["name"] = bn
    elif best >= MATCH: r["hint"] = bn
    return r

def score(name, emb):
    embs = library().get(name); return float(_unit(np.mean(embs, axis=0)) @ emb) if embs else -1.0

def enroll(name, emb):
    db = library(); db.setdefault(name, []).append(np.asarray(emb).tolist())
    if DB.exists(): shutil.copy2(DB, DB.with_name(DB.name + ".bak"))
    save_json(DB, db)

def reject(name, emb):
    """You said this voice is NOT `name`: never suggest that name for it again."""
    d = load_json(REJECTS, {}) or {}; d.setdefault(name, []).append(np.asarray(emb).tolist()); save_json(REJECTS, d)

def ignore(emb):
    d = load_json(IGNORED, []) or []; d.append(np.asarray(emb).tolist()); save_json(IGNORED, d)

def is_ignored(emb):
    return any(float(_unit(e) @ emb) >= MATCH for e in load_json(IGNORED, []) or [])
