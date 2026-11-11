# MeetingRecap Lite (Windows)

A light rebuild of MeetingRecap for an ordinary Windows laptop: CPU only, no GPU, no admin rights. It records Teams calls automatically (or anything by hand), transcribes them locally, names speakers from the existing MeetingRecap voice library and writes the same markdown note to the vault and the assistant inbox. Nothing leaves the machine. There is no local summary; the inbox reader summarizes.

## How it differs from MeetingRecap

| | MeetingRecap (Mac) | Lite |
|---|---|---|
| Speech to text | Qwen3-ASR-1.7B (GPU) | Parakeet-TDT 0.6B int8 via sherpa-onnx, about 7x faster than realtime on CPU |
| Who spoke | Nemotron diarization | Your mic and the call audio are separate tracks; voices on each track are grouped by TitaNet voice prints |
| Voice library | TitaNet-large prints | Same files and same model, so prints are shared both ways |
| Summary | Ollama | None (`llm` off) |
| Install | Homebrew, Swift helpers | `install.ps1`, pip packages, 3 models (~0.7 GB) |

A 45-minute 1:1 processes in about 9 minutes, in the background at below-normal priority, after the call ends.

## Install

```powershell
powershell -ExecutionPolicy Bypass -File lite\install.ps1 -Owner "Your Name" -Inbox "<folder>"
```

`-Owner` is your name exactly as it is in the voice library. The MeetingRecap data folder (with `voiceprints.json`) is found under OneDrive automatically, or pass `-Library`. Notes go to `<Library>\vault\Meetings` unless you pass `-Vault`. The installer creates a venv in `~\.venvs\meetingrecap-lite`, downloads the models to `~\.meetingrecap-lite\models`, writes `~\.meetingrecap-lite\config.json`, adds shortcuts to the Startup folder (starts it at sign-in) and the Start menu (type "MeetingRecap" to reopen it after quitting), and starts the app. Re-run it after pulling changes; it restarts the app.

## Use

The tray icon is a dot: grey = waiting, red = recording, amber = processing.

- **Teams calls** start and stop recording on their own (Windows reports when Teams holds the microphone). Zoom and Webex are watched too (`auto_apps`).
- **Start / Stop recording** records anything else, such as an in-person meeting, from the microphone.
- **Stop and discard recording** stops and deletes what was recorded; nothing is processed. If it was a call, the rest of that call is not recorded either; auto-record resumes with the next call.
- **Process an audio file...** takes a phone recording or any audio/video file.
- **Name speakers (N)** opens a window per unknown voice: play the clip, read what they said, pick a known name or type a new one. Saving adds the print to the library and relabels every note that voice appears in. **Ignore this voice** labels it Guest from then on.

## How a recording is processed

1. The recorder (`record.py`, its own process) writes every microphone and the loopback of every output device as crash-safe raw tracks and converts them to FLAC at the end.
2. The mic that heard the most speech is kept; the loopback tracks are mixed into one call track.
3. Silero VAD cuts both tracks into speech turns. Mic turns whose loudness follows the call track are the call coming out of the speakers and are dropped.
4. A TitaNet print per turn, clustered per track. On a call, a scrap of a voice on your mic that is not you is dropped as noise.
5. Parakeet transcribes each turn. Each voice is matched against the library (MeetingRecap's thresholds); on a call, the main voice on your own mic is you.
6. The note is written to the vault and copied to the inbox once (`INBOX_FORMAT.md` in the parent folder describes it).

## Files

| Path | What |
|---|---|
| `app/tray.py` | Tray app: call detection, recorder control, processing queue, retention |
| `app/record.py` | Recorder process |
| `app/pipeline.py` | Processing, notes, naming (`run`, `file`, `queue`, `name`, `ignore`) |
| `app/speech.py` | VAD, ASR and voice-print models |
| `app/voices.py` | Voice library (MeetingRecap format) |
| `app/namer.py` | Name-speakers window |
| `~\.meetingrecap-lite\` | config, models, recordings (kept 30 days), work files, logs (`app.log`, `pipeline.log`, `record.log`) |

Command line, for example to process a file without the tray app:

```powershell
~\.venvs\meetingrecap-lite\Scripts\python.exe lite\app\pipeline.py file "recording.m4a" --title "Site visit"
```

## Settings (`config.json`)

`library`, `vault`, `inbox`, `owner`, `org` (written to the note for the owner), `threads` (default 4), `retention_days` (30), `auto_apps`, `stop_after_s` (15).

## Limits

- One machine at a time on a shared voice library, as with MeetingRecap.
- In a single-track recording (phone, in-person) a quick back-and-forth can land in one line under one name. Teams calls do not have this problem.
- If your speakers are loud, some echo can survive; a headset gives the cleanest notes.
- Recordings, transcripts and voice prints are personal data: never commit them.
