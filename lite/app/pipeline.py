"""pipeline.py run REC_DIR             process a recording (or an imported file) into a vault note + inbox copy
   pipeline.py file AUDIO [--title T] process an existing audio file (phone recording etc.) now
   pipeline.py queue AUDIO [--title T] hand an existing audio file to the tray app's queue
   pipeline.py name SLUG IDX NAME     name a voice: saves the print, relabels this note, re-checks other notes
   pipeline.py ignore SLUG IDX        never ask about this voice again (labelled Guest N)
Pipeline: tracks -> VAD -> drop speaker echo -> TitaNet print per turn -> cluster voices -> Parakeet -> voice library -> note.
Your mic and the call audio are separate tracks, so who-is-you comes free and only the call side needs voice clustering."""
import argparse, datetime, json, re, shutil, sys
from pathlib import Path
import numpy as np, soundfile as sf
sys.path.insert(0, str(Path(__file__).parent))
import voices
from config import ORG, OWNER, INBOX, REC, VAULT, WORK, load_json, save_json

SR = 16000
CLUSTER_DIST, MERGE_COS, LONG_S = 0.6, 0.3, 1.5
JOIN_GAP_S, JOIN_MAX_S = 1.5, 45.0

def slugify(s): return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
def hms(t): t = int(t); return f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}"
def log(*a): print(datetime.datetime.now().strftime("%H:%M:%S"), *a, flush=True)

# ---------- tracks ----------

def load_tracks(rec):
    """-> {"mic": x, "call": x} for a live recording, {"room": x} for an imported file."""
    import speech
    room = [p for p in rec.glob("room.*")]
    if room: return {"room": speech.decode(room[0])}
    def read(pat):
        out = {}
        for p in sorted(rec.glob(pat)):
            out.setdefault(p.stem, speech.read_track(p))   # .flac sorts before .pcm
        return out
    mics, calls = read("mic*.flac") | read("mic*.pcm"), read("call*.flac") | read("call*.pcm")
    tracks = {}
    if mics:   # Teams may use any mic: keep the one that heard the most speech
        secs = {k: sum(e - s for s, e in speech.speech(x)) for k, x in mics.items()}
        best = max(secs, key=secs.get); log("mic speech (s):", {k: round(v) for k, v in secs.items()}, "->", best)
        tracks["mic"] = mics[best]
    if calls:
        n = max(len(x) for x in calls.values()); call = np.zeros(n, np.float32)
        for x in calls.values(): call[:len(x)] += x
        if np.abs(call).max() > 0.01: tracks["call"] = np.clip(call, -1, 1)
    return tracks

def envelope(a, hop=320):
    n = len(a) // hop; return np.log(np.sqrt((a[:n * hop].reshape(n, hop) ** 2).mean(1)) + 1e-4)

def overlap(s, e, segs): return sum(max(0, min(e, b) - max(s, a)) for a, b in segs)

def echo_turns(segs, mic, call, echo_corr=0.6):
    """Mic turns that are really the call coming out of the speakers: the mic's loudness contour follows the call track's.
    The tracks start a few hundred ms apart and the room adds delay, so first find the one offset echo shows up at."""
    em, ec = envelope(mic), envelope(call); fps = SR // 320
    calls = [(s["start"], s["end"]) for s in segs if s["track"] == "call"]
    def corr(s, lag):
        a = em[int(s["start"] * fps):int(s["end"] * fps)]; i = int(s["start"] * fps) + lag; b = ec[max(i, 0):i + len(a)]
        if len(a) < 10 or len(b) != len(a) or a.std() < 1e-6 or b.std() < 1e-6: return 0.0
        return float(np.corrcoef(a, b)[0, 1])
    cand = [s for s in segs if s["track"] == "mic" and overlap(s["start"], s["end"], calls) >= 0.5 * (s["end"] - s["start"])]
    best = [max((corr(s, L), L) for L in range(-fps, fps + 1)) for s in cand]
    lags = [L for c, L in best if c >= echo_corr]
    if not lags: return []
    L0 = max(set(lags), key=lags.count)
    return [s for s in cand if max(corr(s, L) for L in range(L0 - 3, L0 + 4)) >= echo_corr]

# ---------- voices ----------

def cluster(E, dur):
    """Average-linkage cosine clustering of per-turn prints; tiny fragment clusters fold into the nearest real voice."""
    from scipy.cluster.hierarchy import fcluster, linkage
    if len(E) < 2: return np.zeros(len(E), int)
    lab = fcluster(linkage(E, "average", metric="cosine"), CLUSTER_DIST, "distance")
    def cents(lab): return {k: voices._unit(E[lab == k].mean(0)) for k in set(lab)}
    C = cents(lab); D = {k: dur[lab == k].sum() for k in C}
    big = [k for k in C if D[k] >= max(30, 0.05 * sum(D.values()))] or [max(D, key=D.get)]
    remap = {}
    for k in C:
        if k in big: continue
        near = max(big, key=lambda b: C[b] @ C[k])
        if D[k] < 10 or C[near] @ C[k] >= MERGE_COS: remap[k] = near
    lab = np.array([remap.get(l, l) for l in lab])
    order = {k: i for i, k in enumerate(dict.fromkeys(lab))}   # number speakers by first appearance
    return np.array([order[l] for l in lab])

def assign(segs, tracks):
    """Give every segment a speaker index. Each track is clustered on its own: a voice is on your mic or on the call, not both."""
    import speech
    nxt = 0
    for tk in tracks:
        ss = [s for s in segs if s["track"] == tk]
        if not ss: continue
        x = tracks[tk]
        for s in ss: s["emb"] = speech.embed(x[int(s["start"] * SR):int(s["end"] * SR)]) if s["end"] - s["start"] >= 0.3 else None
        long = [s for s in ss if s["end"] - s["start"] >= LONG_S] or [s for s in ss if s["emb"] is not None][:1]
        if not long:
            for s in ss: s["spk"] = nxt
            nxt += 1; continue
        lab = cluster(np.array([s["emb"] for s in long]), np.array([s["end"] - s["start"] for s in long]))
        for s, l in zip(long, lab): s["spk"] = nxt + int(l)
        C = {k: voices._unit(np.mean([s["emb"] for s in long if s["spk"] == k], 0)) for k in {s["spk"] for s in long}}
        for i, s in enumerate(ss):
            if "spk" in s: continue
            if s["emb"] is not None: s["spk"] = max(C, key=lambda k: C[k] @ s["emb"])
            else: s["spk"] = min(long, key=lambda o: abs(o["start"] - s["start"]))["spk"]
        nxt += len(C)
    for s in segs: s.pop("emb", None)

def speaker_info(segs, tracks):
    """Name each voice from the library; on a call, the main voice on your own mic is you even if the print is weak."""
    import speech
    info = {}
    for k in sorted({s["spk"] for s in segs}):
        ss = [s for s in segs if s["spk"] == k]; x = tracks[ss[0]["track"]]
        a = np.concatenate([x[int(s["start"] * SR):int(s["end"] * SR)] for s in ss])[:120 * SR]
        emb = speech.embed(a); secs = sum(s["end"] - s["start"] for s in ss)
        r = voices.identify(emb, secs)
        info[k] = dict(r, track=ss[0]["track"], minutes=round(secs / 60, 1), emb=emb.tolist(),
                       owner_score=round(voices.score(OWNER, emb), 3), ignored=voices.is_ignored(emb))
    mic = [k for k, v in info.items() if v["track"] == "mic"]
    if "call" in tracks and mic and not any(v["name"] == OWNER for v in info.values()):
        k = max(mic, key=lambda k: info[k]["minutes"])
        if info[k]["name"] is None: info[k].update(name=OWNER, assumed=True)
    return info

def label(k, v):
    if v.get("name"): return v["name"]
    return f"Guest {k + 1}" if v.get("ignored") else f"Unknown {k + 1}"

def save_clip(work, k, segs, tracks):
    """Up to 12 s of this voice (its longest turns) for the naming dialog."""
    ss = sorted((s for s in segs if s["spk"] == k), key=lambda s: s["start"] - s["end"])[:4]
    x = tracks[ss[0]["track"]]
    a = np.concatenate([x[int(s["start"] * SR):int(s["end"] * SR)] for s in sorted(ss, key=lambda s: s["start"])])[:12 * SR]
    (work / "clips").mkdir(exist_ok=True); sf.write(work / "clips" / f"{k}.wav", a, SR, subtype="PCM_16")

# ---------- notes ----------

def turns(segs, names):
    out = []
    for s in sorted(segs, key=lambda s: s["start"]):
        if not s.get("text"): continue
        who = names[s["spk"]]; p = out[-1] if out else None
        if p and p["who"] == who and s["start"] - p["end"] <= JOIN_GAP_S and s["end"] - p["start"] <= JOIN_MAX_S:
            p["text"] += " " + s["text"]; p["end"] = s["end"]
        else: out.append(dict(start=s["start"], end=s["end"], who=who, text=s["text"]))
    return out

def note_path(meta): return VAULT / f"{meta['date']} {meta['title']}.md"

def write_note(work):
    meta, segs, sp = load_json(work / "meta.json"), load_json(work / "transcript.json"), load_json(work / "speakers.json")
    info = {int(k): v for k, v in sp.items()}; names = {k: label(k, v) for k, v in info.items()}
    tt = turns(segs, names); spoken = {t["who"] for t in tt}
    who = [n for n in dict.fromkeys(names[k] for k in sorted(info)) if n in spoken]
    unknown = [k for k in sorted(info) if names[k].startswith("Unknown") and names[k] in spoken]
    att = "".join(f"  - name: {n}\n" + (f"    org: {ORG}\n" if ORG and n == OWNER else "") for n in who)
    fm = (f"---\ntitle: {meta['title']}\ndate: {meta['date']}\nstart_et: \"{meta['start']}\"\nduration_min: {round(meta.get('seconds', 0) / 60)}\n"
          f"source: MeetingRecap\nmeeting_id: {work.name}\nteams_meeting: {str(bool(meta.get('teams'))).lower()}\nattendees:\n{att}"
          f"recording_quality: {'good' if OWNER in who else 'partial'}\ntags: [meeting]\n---\n")
    md = [fm, f"# {meta['title']}\n"]
    if unknown:
        hints = [f"{names[k]} (sounds like {info[k]['hint']}?)" if info[k].get("hint") else names[k] for k in unknown]
        md.append(f"> [!warning] Unidentified voices: {', '.join(hints)}. Name them from the MeetingRecap Lite tray icon (Name speakers).\n")
    shaky = [f"{names[k]} ({info[k]['score']:.2f})" for k in sorted(info) if info[k].get("name") and not info[k].get("confirmed")
             and not info[k].get("assumed") and info[k]["score"] < 0.65 and names[k] != OWNER and names[k] in spoken]
    if shaky: md.append(f"> [!note] Matched by voice only, not confirmed by you: {', '.join(shaky)}.\n")
    md += ["\n## Transcript\n"] + [f"[{hms(t['start'])}] {t['who']}: {t['text']}\n" for t in tt]
    text = "\n".join(md)
    old = meta.get("note")
    if old and Path(old) != note_path(meta): Path(old).unlink(missing_ok=True)
    VAULT.mkdir(parents=True, exist_ok=True); path = note_path(meta); path.write_text(text, encoding="utf-8")
    meta["note"] = str(path); export(meta, text); save_json(work / "meta.json", meta)
    return path

def export(meta, text):
    """Inbox copy, written once; later renames rewrite it only while it is still sitting in the inbox (unprocessed)."""
    if INBOX is None or not INBOX.parent.exists(): return
    INBOX.mkdir(exist_ok=True)
    name = meta.get("exported") or f"{meta['date']}_{meta['start'].replace(':', '')}_{slugify(meta['title'])}.md"
    dest = INBOX / name
    if meta.get("exported") and not dest.exists(): return
    dest.write_text(text, encoding="utf-8"); meta["exported"] = name

# ---------- commands ----------

def run(rec):
    import speech
    rec = Path(rec); meta = load_json(rec / "meta.json")
    slug = slugify(f"{meta['date']}-{meta['start'].replace(':', '')}-{meta['title']}"); work = WORK / slug; work.mkdir(parents=True, exist_ok=True)
    t0 = datetime.datetime.now(); tracks = load_tracks(rec)
    seconds = max((len(x) for x in tracks.values()), default=0) / SR
    segs = [dict(track=k, start=s, end=e) for k, x in tracks.items() for s, e in speech.speech(x)]
    log(f"{seconds / 60:.1f} min audio, tracks {list(tracks)}, {len(segs)} speech turns")
    if "mic" in tracks and "call" in tracks:
        echo = echo_turns(segs, tracks["mic"], tracks["call"])
        if echo: log(f"dropped {len(echo)} mic turns that were the call playing through speakers")
        segs = [s for s in segs if s not in echo]
    if sum(s["end"] - s["start"] for s in segs) < 15:
        log("under 15 s of speech: no note"); save_json(rec / "done.json", dict(skipped="no speech")); return
    assign(segs, tracks)
    if "call" in tracks:   # on a call, a scrap of a voice on your own mic that is not you is leftover echo or room noise
        for k in {s["spk"] for s in segs if s["track"] == "mic"}:
            ss = [s for s in segs if s["spk"] == k]
            if sum(s["end"] - s["start"] for s in ss) < 5:
                a = np.concatenate([tracks["mic"][int(s["start"] * SR):int(s["end"] * SR)] for s in ss])
                if voices.score(OWNER, speech.embed(a)) < voices.MATCH: segs = [s for s in segs if s["spk"] != k]; log("dropped mic scrap", k)
    log("voices:", len({s["spk"] for s in segs}))
    texts = speech.transcribe([tracks[s["track"]][int(s["start"] * SR):int(s["end"] * SR)] for s in segs])
    for s, t in zip(segs, texts): s["text"] = t
    info = speaker_info(segs, tracks)
    for k in info:
        if not info[k]["name"]: save_clip(work, k, segs, tracks)
    meta.update(seconds=round(seconds), slug=slug)
    save_json(work / "transcript.json", segs); save_json(work / "speakers.json", info); save_json(work / "meta.json", meta)
    path = write_note(work)
    log("speakers:", {k: (label(k, v), v["score"], v["minutes"]) for k, v in info.items()})
    log(f"wrote {path} in {(datetime.datetime.now() - t0).seconds}s")
    save_json(rec / "done.json", dict(slug=slug, note=str(path), unknown=sum(1 for v in info.values() if not v["name"] and not v["ignored"])))

def queue(audio, title=None, date=None):
    """Copy an existing recording into the queue; the tray app's worker (or `file`) processes it."""
    src = Path(audio); ts = datetime.datetime.fromtimestamp(src.stat().st_mtime)
    rec = REC / ("import_" + ts.strftime("%Y-%m-%d_%H%M%S")); rec.mkdir(parents=True, exist_ok=True)
    meta = dict(title=title or src.stem, date=date or ts.date().isoformat(), start=ts.strftime("%H:%M"), teams=False, source=str(src))
    shutil.copy2(src, rec / ("room" + src.suffix.lower())); save_json(rec / "meta.json", meta)
    return rec

def relabel(work, idx, update):
    sp = load_json(work / "speakers.json"); sp[str(idx)].update(update); save_json(work / "speakers.json", sp)
    log("rewrote", write_note(work))

def name_cmd(slug, idx, name):
    work = WORK / slug; sp = load_json(work / "speakers.json"); v = sp[str(idx)]; emb = np.array(v["emb"])
    for wrong in {v.get("name"), v.get("hint")} - {None, name}: voices.reject(wrong, emb)
    voices.enroll(name, emb)
    relabel(work, idx, dict(name=name, hint=None, confirmed=True, assumed=False, ignored=False))
    backfill(exclude=slug)

def ignore_cmd(slug, idx):
    work = WORK / slug; v = load_json(work / "speakers.json")[str(idx)]
    voices.ignore(np.array(v["emb"])); relabel(work, idx, dict(name=None, hint=None, ignored=True))
    backfill(exclude=slug)

def backfill(exclude=None):
    """Re-check every note's unidentified voices against the updated library (prints are stored, so no audio is needed)."""
    for spf in sorted(WORK.glob("*/speakers.json")):
        if spf.parent.name == exclude: continue
        sp = load_json(spf); changed = False
        for k, v in sp.items():
            if v.get("name") or v.get("ignored"): continue
            emb = np.array(v["emb"]); r = voices.identify(emb, v["minutes"] * 60)
            v.update(score=r["score"], margin=r["margin"], hint=r["hint"])
            if r["name"]: v["name"] = r["name"]; changed = True
            elif voices.is_ignored(emb): v["ignored"] = True; changed = True
        save_json(spf, sp)
        if changed: log("backfilled", write_note(spf.parent))

def pending():
    """[(slug, idx, info, meta)] for every voice still waiting to be named, newest meeting first."""
    out = []
    for spf in sorted(WORK.glob("*/speakers.json"), reverse=True):
        meta = load_json(spf.parent / "meta.json", {}) or {}
        for k, v in (load_json(spf, {}) or {}).items():
            if not v.get("name") and not v.get("ignored") and not v.get("skipped"): out.append((spf.parent.name, int(k), v, meta))
    return out

if __name__ == "__main__":
    p = argparse.ArgumentParser(); sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run").add_argument("rec")
    for c in ("file", "queue"):
        f = sub.add_parser(c); f.add_argument("audio"); f.add_argument("--title"); f.add_argument("--date")
    n = sub.add_parser("name"); n.add_argument("slug"); n.add_argument("idx", type=int); n.add_argument("name")
    g = sub.add_parser("ignore"); g.add_argument("slug"); g.add_argument("idx", type=int)
    a = p.parse_args()
    if a.cmd == "run": run(a.rec)
    elif a.cmd == "file": run(queue(a.audio, a.title, a.date))
    elif a.cmd == "queue": queue(a.audio, a.title, a.date)
    elif a.cmd == "name": name_cmd(a.slug, a.idx, a.name)
    else: ignore_cmd(a.slug, a.idx)
