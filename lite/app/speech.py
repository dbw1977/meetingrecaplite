"""Speech models, all sherpa-onnx on CPU: Silero VAD (where is speech), Parakeet-TDT 0.6B int8 (what was said, ~7x
realtime on a laptop CPU) and TitaNet-large (voice prints, the same model MeetingRecap's voice library was built with)."""
import numpy as np, sherpa_onnx, soundfile as sf
from config import MODELS, THREADS

SR = 16000
PARAKEET = MODELS / "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
TITANET = MODELS / "nemo_en_titanet_large.onnx"
SILERO = MODELS / "silero_vad.onnx"

def decode(path):
    """Any audio or video file (m4a, aac, mp3, mp4, wav...) -> float32 16 kHz mono."""
    import av
    c = av.open(str(path)); r = av.AudioResampler(format="s16", layout="mono", rate=SR); out = []
    for f in c.decode(audio=0):
        out += [g.to_ndarray().ravel() for g in r.resample(f)]
    out += [g.to_ndarray().ravel() for g in r.resample(None)]
    c.close()
    return np.concatenate(out).astype(np.float32) / 32768 if out else np.zeros(0, np.float32)

def read_track(path):
    """A recorder track: .flac when the recording ended cleanly, raw 16 kHz int16 .pcm when it did not."""
    if str(path).endswith(".pcm"): return np.fromfile(path, dtype=np.int16).astype(np.float32) / 32768
    x, sr = sf.read(str(path), dtype="float32"); assert sr == SR
    return x if x.ndim == 1 else x.mean(1)

def speech(x, min_silence=0.3, max_s=20.0):
    """[(start, end)] seconds of speech. Short pauses split turns, so one segment is almost always one voice."""
    vc = sherpa_onnx.VadModelConfig(); vc.sample_rate = SR; vc.num_threads = 1
    vc.silero_vad.model = str(SILERO); vc.silero_vad.min_silence_duration = min_silence
    vc.silero_vad.min_speech_duration = 0.25; vc.silero_vad.max_speech_duration = max_s
    vad = sherpa_onnx.VoiceActivityDetector(vc, buffer_size_in_seconds=len(x) / SR + 30); out = []
    def drain():
        while not vad.empty():
            out.append((vad.front.start / SR, (vad.front.start + len(vad.front.samples)) / SR)); vad.pop()
    for i in range(0, len(x), 512): vad.accept_waveform(x[i:i + 512]); drain()
    vad.flush(); drain()
    return out

_asr = _ext = None

def transcribe(clips):
    """[float32 array] -> [text], one Parakeet pass per clip."""
    global _asr
    if _asr is None:
        p = PARAKEET
        _asr = sherpa_onnx.OfflineRecognizer.from_transducer(encoder=str(p / "encoder.int8.onnx"), decoder=str(p / "decoder.int8.onnx"),
            joiner=str(p / "joiner.int8.onnx"), tokens=str(p / "tokens.txt"), num_threads=THREADS, model_type="nemo_transducer")
    out = []
    for a in clips:
        s = _asr.create_stream(); s.accept_waveform(SR, a); _asr.decode_stream(s); out.append(s.result.text.strip())
    return out

def embed(a):
    """Unit-length 192-d TitaNet voice print."""
    global _ext
    if _ext is None:
        _ext = sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(TITANET), num_threads=THREADS))
    s = _ext.create_stream(); s.accept_waveform(SR, a); s.input_finished()
    e = np.array(_ext.compute(s)); return e / (np.linalg.norm(e) or 1)
