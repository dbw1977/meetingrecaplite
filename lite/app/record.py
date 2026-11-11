"""record.py DIR: record every microphone (mic<N>) and the loopback of every output device (call<N>) into DIR until the file
DIR/stop appears. Tracks are written as raw 16 kHz mono int16 (.pcm) while recording, so a crash loses nothing, and
converted to FLAC at the end. Runs as its own process so a hung audio device can never freeze the tray app."""
import json, sys, threading, time, warnings
from pathlib import Path
import numpy as np, sounddevice as sd, soundfile as sf

warnings.filterwarnings("ignore")   # soundcard warns about every loopback discontinuity
SR, BLOCK = 16000, 1600
D = Path(sys.argv[1]); STOP = threading.Event(); devices, errors, files = {}, {}, []

def track(name, device):
    f = open(D / f"{name}.pcm", "wb", buffering=SR * 2); files.append(f); devices[name] = device; return f

def open_mics():
    """WASAPI shared mode with auto-convert gives 16 kHz mono from any mic. PortAudio must open streams one at a time."""
    api = next((i for i, h in enumerate(sd.query_hostapis()) if "WASAPI" in h["name"]), None)
    mics = [(i, d["name"]) for i, d in enumerate(sd.query_devices()) if d["hostapi"] == api and d["max_input_channels"] > 0]
    streams = []
    for n, (i, name) in enumerate(mics):
        f = track(f"mic{n}", name)
        try:
            s = sd.InputStream(device=i, samplerate=SR, channels=1, dtype="int16", blocksize=BLOCK,
                               callback=lambda data, *_, f=f: f.write(data.tobytes()), extra_settings=sd.WasapiSettings(auto_convert=True))
            s.start(); streams.append(s)
        except Exception as e: errors[f"mic{n}"] = str(e)[:200]
    return streams

def loopback(name, speaker):
    """Everything that plays on one output device (Teams may not use the default one, so every device is tapped)."""
    import ctypes, soundcard as sc
    f = track(name, speaker)
    try:
        ctypes.windll.ole32.CoInitializeEx(None, 0)   # COM per thread: PortAudio made the main thread single-threaded, so nothing is inherited
        dev = sc.get_microphone(id=speaker, include_loopback=True)
        with dev.recorder(samplerate=SR, channels=1, blocksize=BLOCK) as r:
            while not STOP.is_set():
                a = r.record(numframes=BLOCK)[:, 0]
                f.write((np.clip(a, -1, 1) * 32767).astype(np.int16).tobytes())
    except Exception as e: errors[name] = str(e)[:200]

def finish():
    for f in files: f.close()
    for p in D.glob("*.pcm"):
        x = np.fromfile(p, dtype=np.int16)
        if len(x) < SR: p.unlink(); continue   # device failed to deliver audio
        sf.write(D / (p.stem + ".flac"), x, SR, format="FLAC"); p.unlink()
    (D / "tracks.json").write_text(json.dumps(dict(devices=devices, errors=errors, ended=time.strftime("%H:%M:%S")), indent=1))

def main():
    import soundcard as sc
    streams = open_mics()
    threads = [threading.Thread(target=loopback, args=(f"call{n}", s.name), daemon=True) for n, s in enumerate(sc.all_speakers())]
    for t in threads: t.start()
    (D / "recording").write_text(str(time.time()))
    while not (D / "stop").exists(): time.sleep(0.5)
    STOP.set()
    for s in streams:
        try: s.stop(); s.close()
        except Exception: pass
    for t in threads: t.join(3)
    finish(); (D / "recording").unlink(missing_ok=True)

if __name__ == "__main__": main()
