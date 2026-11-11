"""Settings and paths for MeetingRecap Lite. Everything machine-local lives in ~/.meetingrecap-lite (models, recordings,
work files, logs). Only the voice library, the vault and the inbox may point at a synced folder."""
import json, os
from pathlib import Path

HOME = Path(os.environ.get("MEETINGRECAP_LITE_HOME") or Path.home() / ".meetingrecap-lite")
CONFIG_FILE = HOME / "config.json"
try: CONFIG = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))   # Windows PowerShell 5.1 writes a BOM
except FileNotFoundError: CONFIG = {}

def _path(key, default=None):
    v = CONFIG.get(key); return Path(v).expanduser() if v else default

MODELS = _path("models", HOME / "models")
REC, WORK, LOGS = HOME / "recordings", HOME / "work", HOME / "logs"
LIBRARY = _path("library", HOME)              # voiceprints.json + ignored/rejected lists, same format as MeetingRecap (Mac)
VAULT = _path("vault", HOME / "vault") / "Meetings"
INBOX = _path("inbox")                        # optional copy of each note for the assistant; None = off
OWNER = CONFIG.get("owner", "Me")             # your name as it appears in the voice library
ORG = CONFIG.get("org")
THREADS = int(CONFIG.get("threads", 4))       # CPU threads for the speech models; the job also runs at below-normal priority
RETENTION_DAYS = int(CONFIG.get("retention_days", 30))
AUTO_APPS = CONFIG.get("auto_apps", ["MSTeams", "Zoom.exe", "CiscoCollabHost.exe", "webex"])   # record when one of these holds the mic
STOP_AFTER_S = int(CONFIG.get("stop_after_s", 15))   # stop an auto recording once the app has released the mic this long

for d in (REC, WORK, LOGS): d.mkdir(parents=True, exist_ok=True)

def load_json(p, default=None):
    try: return json.loads(Path(p).read_text(encoding="utf-8-sig"))
    except Exception: return default

def save_json(p, obj):
    """Write via a temp file so a crash or a sync client never sees half a file."""
    p = Path(p); tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1), encoding="utf-8"); os.replace(tmp, p)
