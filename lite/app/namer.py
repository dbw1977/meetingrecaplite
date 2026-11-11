"""Name speakers: one window that walks through every voice not yet named, newest meeting first. Play the clip, read what
they said, pick or type a name. Save adds the voice print to the library and relabels every note it appears in."""
import sys, tkinter as tk, winsound
from tkinter import ttk
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import pipeline, voices
from config import WORK, load_json

class Namer:
    def __init__(self):
        self.todo = pipeline.pending(); self.i = 0
        self.r = tk.Tk(); self.r.title("MeetingRecap Lite: name speakers"); self.r.attributes("-topmost", True); self.r.minsize(560, 0)
        self.head = ttk.Label(self.r, font=("Segoe UI", 11, "bold"), wraplength=540); self.head.pack(padx=14, pady=(14, 2), anchor="w")
        self.sub = ttk.Label(self.r, foreground="#555", wraplength=540); self.sub.pack(padx=14, anchor="w")
        self.said = tk.Text(self.r, height=7, width=70, wrap="word", font=("Segoe UI", 9), relief="flat", background="#f4f4f4")
        self.said.pack(padx=14, pady=8, fill="x")
        row = ttk.Frame(self.r); row.pack(padx=14, fill="x")
        ttk.Button(row, text="Play clip", command=self.play).pack(side="left")
        ttk.Button(row, text="Stop", command=lambda: winsound.PlaySound(None, 0)).pack(side="left", padx=4)
        ttk.Label(self.r, text="Who is this? Pick a known voice or type a new name.").pack(padx=14, pady=(10, 2), anchor="w")
        self.name = ttk.Combobox(self.r, values=sorted(voices.library(), key=str.lower), width=50); self.name.pack(padx=14, fill="x")
        b = ttk.Frame(self.r); b.pack(padx=14, pady=12, anchor="e")
        ttk.Button(b, text="Ignore this voice", command=self.ignore).pack(side="left", padx=3)
        ttk.Button(b, text="Skip", command=self.next).pack(side="left", padx=3)
        ttk.Button(b, text="Save", command=self.save).pack(side="left", padx=3)
        self.r.bind("<Return>", lambda _: self.save()); self.r.protocol("WM_DELETE_WINDOW", self.close)
        self.show()

    def show(self):
        if self.i >= len(self.todo): self.close(); return
        slug, k, v, meta = self.todo[self.i]
        self.head["text"] = f"{pipeline.label(k, v)} in \"{meta.get('title', slug)}\" ({meta.get('date', '')} {meta.get('start', '')})"
        self.sub["text"] = (f"{v['minutes']} min of speech. " + (f"Closest voice: {v['hint']} ({v['score']:.2f}). " if v.get("hint") else "")
                            + f"{self.i + 1} of {len(self.todo)}")
        segs = [s for s in load_json(WORK / slug / "transcript.json", []) if s["spk"] == k and s.get("text")]
        lines = [f"[{pipeline.hms(s['start'])}] {s['text']}" for s in sorted(segs, key=lambda s: s["start"] - s["end"])[:6]]
        self.said.configure(state="normal"); self.said.delete("1.0", "end"); self.said.insert("1.0", "\n".join(sorted(lines)))
        self.said.configure(state="disabled")
        self.name.set(v.get("hint") or ""); self.name.focus_set(); self.name.select_range(0, "end")
        self.r.after(100, self.play)

    def clip(self): slug, k, _, _ = self.todo[self.i]; return WORK / slug / "clips" / f"{k}.wav"

    def play(self):
        if self.clip().exists(): winsound.PlaySound(str(self.clip()), winsound.SND_FILENAME | winsound.SND_ASYNC)

    def save(self):
        n = self.name.get().strip()
        if not n: return
        slug, k, _, _ = self.todo[self.i]; winsound.PlaySound(None, 0); pipeline.name_cmd(slug, k, n)
        self.todo = self.todo[:self.i + 1] + [t for t in pipeline.pending() if t[:2] not in {x[:2] for x in self.todo[:self.i + 1]}]
        self.next()   # backfill may have named later voices too

    def ignore(self):
        slug, k, _, _ = self.todo[self.i]; winsound.PlaySound(None, 0); pipeline.ignore_cmd(slug, k); self.next()

    def next(self): winsound.PlaySound(None, 0); self.i += 1; self.show()
    def close(self): winsound.PlaySound(None, 0); self.r.destroy()

if __name__ == "__main__":
    n = Namer()
    if n.todo: n.r.mainloop()
