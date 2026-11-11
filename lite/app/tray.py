"""MeetingRecap Lite tray app. Starts recording when Teams (or Zoom/Webex) takes the microphone and stops when it lets go;
records by hand for anything else. Finished recordings are processed one at a time in a below-normal-priority job."""
import ctypes, datetime, json, os, shutil, subprocess, sys, threading, time, winreg
from pathlib import Path
import pystray
from PIL import Image, ImageDraw
sys.path.insert(0, str(Path(__file__).parent))
from config import AUTO_APPS, HOME, LOGS, REC, RETENTION_DAYS, STOP_AFTER_S, VAULT, load_json, save_json

APP = Path(__file__).parent
PY = str(Path(sys.executable).with_name("python.exe"))   # children get python.exe without a console, so pipes work
NOWIN = subprocess.CREATE_NO_WINDOW
STATE = HOME / "state.json"
MIC_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"

def log(*a):
    with open(LOGS / "app.log", "a", encoding="utf-8") as f: f.write(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S ") + " ".join(map(str, a)) + "\n")

CALL_APPS = {"ms-teams.exe": "Teams", "teams.exe": "Teams", "zoom.exe": "Zoom", "ciscocollabhost.exe": "Webex", "webex.exe": "Webex"}
_names = {}

def _app_of(pid):
    """Call app owning a process, walking up the tree (Teams can run its media in child processes)."""
    if pid in _names: return _names[pid]
    import psutil
    r = None
    try:
        for p in [psutil.Process(pid)] + psutil.Process(pid).parents():
            if p.name().lower() in CALL_APPS: r = CALL_APPS[p.name().lower()]; break
    except psutil.Error: pass
    if len(_names) > 500: _names.clear()
    _names[pid] = r; return r

def mic_session_holder():
    """A call app with an active capture stream on any microphone (what the volume mixer sees)."""
    import comtypes
    from pycaw.pycaw import AudioUtilities as A, IAudioSessionControl2, IAudioSessionManager2
    comtypes.CoInitialize()
    coll = A.GetDeviceEnumerator().EnumAudioEndpoints(1, 1)   # capture endpoints, active
    for i in range(coll.GetCount()):
        en = coll.Item(i).Activate(IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2).GetSessionEnumerator()
        for j in range(en.GetCount()):
            c = en.GetSession(j).QueryInterface(IAudioSessionControl2)
            if c.GetState() == 1 and c.GetProcessId() and (app := _app_of(c.GetProcessId())): return app
    return None

def mic_holder():
    try:
        if app := mic_session_holder(): return app
    except Exception as e: log("mic sessions:", repr(e))
    return mic_registry_holder()

def mic_registry_holder():
    """Fallback: Windows keeps LastUsedTimeStop = 0 while an app holds the mic (stale on some machines)."""
    for sub in (MIC_KEY, MIC_KEY + r"\NonPackaged"):
        try: h = winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub)
        except OSError: continue
        with h:
            i = 0
            while True:
                try: name = winreg.EnumKey(h, i)
                except OSError: break
                i += 1
                if not any(t.lower() in name.lower() for t in AUTO_APPS): continue
                try:
                    with winreg.OpenKey(h, name) as k:
                        if winreg.QueryValueEx(k, "LastUsedTimeStop")[0] == 0 and winreg.QueryValueEx(k, "LastUsedTimeStart")[0] > 0:
                            return "Teams" if "msteams" in name.lower() else name.split("#")[-1].replace(".exe", "")
                except OSError: pass
    return None

def dot(color):
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    d.ellipse((6, 6, 58, 58), fill=color, outline=(255, 255, 255, 255), width=4); return im
ICONS = dict(idle=dot((120, 120, 120, 255)), rec=dot((214, 40, 40, 255)), busy=dot((230, 150, 20, 255)))

class App:
    def __init__(self):
        self.state = load_json(STATE, {}) or {}; self.state.setdefault("auto", True)
        self.rec = None; self.last_held = 0; self.job = None; self.pending = 0; self.lock = threading.RLock()
        self.suppress = False   # a discarded call is not re-recorded until the app lets go of the mic
        self.recover()
        self.icon = pystray.Icon("MeetingRecapLite", ICONS["idle"], "MeetingRecap Lite", menu=pystray.Menu(
            pystray.MenuItem(lambda _: self.status(), None, enabled=False),
            pystray.MenuItem(lambda _: "Stop recording" if self.rec else "Start recording", self.toggle),
            pystray.MenuItem("Stop and discard recording", self.discard, enabled=lambda _: bool(self.rec)),
            pystray.MenuItem("Record Teams calls automatically", self.toggle_auto, checked=lambda _: self.state["auto"]),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(lambda _: f"Name speakers ({self.pending})", self.name, enabled=lambda _: self.pending > 0),
            pystray.MenuItem("Process an audio file...", self.import_file),
            pystray.MenuItem("Open notes folder", lambda: os.startfile(VAULT) if VAULT.exists() else None),
            pystray.MenuItem("Open log", lambda: os.startfile(LOGS / "app.log")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", self.quit)))

    # ---- recording ----
    def start(self, auto, app=None):
        with self.lock:
            if self.rec: return
            now = datetime.datetime.now(); d = REC / now.strftime("%Y-%m-%d_%H%M%S"); d.mkdir(parents=True)
            title = f"{app} call {now:%H%M}" if app else f"Meeting {now:%H%M}"
            save_json(d / "meta.json", dict(title=title, date=now.date().isoformat(), start=now.strftime("%H:%M"), teams=app == "Teams", app=app, auto=auto))
            p = subprocess.Popen([PY, "-B", str(APP / "record.py"), str(d)], creationflags=NOWIN, stderr=open(LOGS / "record.log", "a"))
            self.rec = dict(dir=d, proc=p, auto=auto, started=time.time(), title=title); self.last_held = time.time()
            log("recording", d.name, "auto" if auto else "manual", app or ""); self.refresh()

    def stop(self):
        with self.lock:
            r, self.rec = self.rec, None
        if not r: return
        (r["dir"] / "stop").touch()
        try: r["proc"].wait(60)
        except subprocess.TimeoutExpired: r["proc"].kill(); log("recorder did not stop, killed")
        log("stopped", r["dir"].name, f"{(time.time() - r['started']) / 60:.1f} min"); self.refresh()

    def discard(self, *_):
        """Stop recording and delete everything recorded so far. Nothing is processed or kept; if it was a call, the rest of
        that call is not recorded either."""
        with self.lock:
            r, self.rec = self.rec, None
            if not r: return
            self.suppress = True
            (r["dir"] / "discard").touch()   # the worker and crash recovery skip it from here on
        self.refresh(); self.notify("Recording discarded. Nothing was saved.")
        def rm():
            try: r["proc"].kill(); r["proc"].wait(10)
            except Exception: pass
            for _ in range(10):   # the killed recorder can hold its files for a moment
                shutil.rmtree(r["dir"], ignore_errors=True)
                if not r["dir"].exists(): break
                time.sleep(1)
            log("discarded", r["dir"].name, f"{(time.time() - r['started']) / 60:.1f} min")
        threading.Thread(target=rm, daemon=True).start()

    def recover(self):
        """A recorder left running by a crashed app gets told to stop; its tracks are processed like any other.
        A discard that was cut short is finished."""
        for m in REC.glob("*/discard"): shutil.rmtree(m.parent, ignore_errors=True)
        for m in REC.glob("*/recording"): (m.parent / "stop").touch()

    def toggle(self, *_):
        if self.rec: self.stop()
        else: self.start(auto=False, app=mic_holder())

    def toggle_auto(self, *_): self.state["auto"] = not self.state["auto"]; save_json(STATE, self.state); self.refresh()

    def watch(self):
        while True:
            try:
                held = mic_holder()
                if held: self.last_held = time.time()
                elif self.suppress and time.time() - self.last_held > STOP_AFTER_S: self.suppress = False   # discarded call is over
                if self.rec and self.rec["proc"].poll() is not None:
                    log("recorder exited unexpectedly"); self.rec = None
                if not self.rec and held and self.state["auto"] and not self.suppress: self.start(auto=True, app=held)
                elif self.rec and self.rec["auto"] and not held and time.time() - self.last_held > STOP_AFTER_S: self.stop()
                self.refresh()
            except Exception as e: log("watch:", repr(e))
            time.sleep(3)

    # ---- processing ----
    def todo(self):
        cur = self.rec["dir"] if self.rec else None
        for d in sorted(REC.iterdir()):
            if d == cur or not d.is_dir() or (d / "done.json").exists() or (d / "recording").exists() or (d / "discard").exists(): continue
            if not (d / "meta.json").exists() or (load_json(d / "failed.json", {}) or {}).get("count", 0) >= 3: continue
            return d

    def worker(self):
        last_purge = 0
        while True:
            try:
                self.pending = len(__import__("pipeline").pending())
                if time.time() - last_purge > 6 * 3600: self.purge(); last_purge = time.time()
                d = self.todo()
                if not d: self.refresh(); time.sleep(5); continue
                self.job = d.name; self.refresh(); log("processing", d.name)
                with open(LOGS / "pipeline.log", "a", encoding="utf-8") as out:
                    out.write(f"\n=== {d.name} ===\n"); out.flush()
                    rc = subprocess.call([PY, "-B", str(APP / "pipeline.py"), "run", str(d)], stdout=out, stderr=out,
                                         creationflags=NOWIN | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
                self.job = None
                if rc:
                    f = load_json(d / "failed.json", {}) or {}; f["count"] = f.get("count", 0) + 1; save_json(d / "failed.json", f)
                    log("processing failed", d.name, rc); self.notify(f"Could not process {d.name}. See pipeline.log.")
                    time.sleep(60); continue
                done = load_json(d / "done.json", {}) or {}; meta = load_json(d / "meta.json", {}) or {}
                self.pending = len(__import__("pipeline").pending())
                if done.get("note"):
                    msg = f"Notes ready: {meta.get('title')}."
                    if done.get("unknown"): msg += f" {done['unknown']} voice(s) need a name: tray menu > Name speakers."
                    self.notify(msg)
            except Exception as e: log("worker:", repr(e)); self.job = None; time.sleep(30)

    def purge(self):
        cut = time.time() - RETENTION_DAYS * 86400
        for d in REC.iterdir():
            if d.is_dir() and (d / "done.json").exists() and d.stat().st_mtime < cut: shutil.rmtree(d, ignore_errors=True); log("purged", d.name)

    # ---- UI ----
    def status(self):
        if self.rec: return f"Recording {self.rec['title']} ({int(time.time() - self.rec['started']) // 60} min)"
        if self.job: return f"Processing {self.job}..."
        if self.suppress: return "Not recording this call (discarded)"
        return "Waiting for a call" if self.state["auto"] else "Idle (auto-record off)"

    def refresh(self):
        if not hasattr(self, "icon"): return
        self.icon.icon = ICONS["rec" if self.rec else "busy" if self.job else "idle"]
        self.icon.title = "MeetingRecap Lite: " + self.status(); self.icon.update_menu()

    def notify(self, msg):
        try: self.icon.notify(msg, "MeetingRecap Lite")
        except Exception: pass

    def name(self, *_): subprocess.Popen([PY, "-B", str(APP / "namer.py")], creationflags=NOWIN)

    def import_file(self, *_):
        def pick():
            r = subprocess.run([PY, "-B", "-c", "import tkinter as t, tkinter.filedialog as f; t.Tk().withdraw(); print(f.askopenfilename("
                                "title='Choose a recording', filetypes=[('Audio or video', '*.m4a *.aac *.mp3 *.wav *.mp4 *.flac *.ogg *.wma *.amr *.3gp'), ('All files', '*.*')]))"],
                               capture_output=True, text=True, creationflags=NOWIN)
            p = r.stdout.strip()
            if p: subprocess.Popen([PY, "-B", str(APP / "pipeline.py"), "queue", p], creationflags=NOWIN).wait(); self.notify(f"Queued {Path(p).name}.")
        threading.Thread(target=pick, daemon=True).start()

    def quit(self, *_): self.stop(); self.icon.stop()

    def run(self):
        threading.Thread(target=self.watch, daemon=True).start()
        threading.Thread(target=self.worker, daemon=True).start()
        self.icon.run()

if __name__ == "__main__":
    ctypes.windll.kernel32.CreateMutexW(None, False, "MeetingRecapLiteTray")
    if ctypes.windll.kernel32.GetLastError() == 183: sys.exit(0)   # already running
    log("start"); App().run()
