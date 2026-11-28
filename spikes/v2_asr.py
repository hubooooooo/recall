"""V2 spike: compare local ASR backends on Apple silicon.

Usage (16 kHz mono wav input; convert with ffmpeg first):
  python spikes/v2_asr.py sherpa  <audio.wav>   # project venv (sherpa-onnx)
  python spikes/v2_asr.py mlx     <audio.wav>   # spike venv (mlx-audio)
  python spikes/v2_asr.py whispercpp <audio.wav>  # needs `whisper-cli` (brew install whisper-cpp)

Prints one JSON line: backend, audio seconds, load / transcribe seconds,
speed (x realtime), segment count and a text sample. Not production code.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

MODELS = Path(os.getenv("RECALL_MODELS", Path.home() / "RecallData" / "models"))
SENSE = MODELS / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09"
VAD = MODELS / "silero_vad.onnx"
MLX_MODEL = os.getenv("MLX_ASR_MODEL", "mlx-community/whisper-large-v3-turbo")
WHISPER_CPP_MODEL = MODELS / "ggml-large-v3-turbo-q5_0.bin"


def read_wav(path: str):
    import soundfile as sf

    samples, sr = sf.read(path, dtype="float32", always_2d=False)
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    if sr != 16000:
        raise SystemExit(f"expected 16 kHz mono wav, got {sr} Hz; convert with ffmpeg -ar 16000 -ac 1")
    return samples, sr


def run_sherpa(path: str) -> dict:
    import sherpa_onnx

    t0 = time.perf_counter()
    rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(SENSE / "model.int8.onnx"), tokens=str(SENSE / "tokens.txt"),
        num_threads=int(os.getenv("ASR_THREADS", "4")), use_itn=True, language="auto")
    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = str(VAD)
    cfg.silero_vad.min_silence_duration = 0.4
    cfg.silero_vad.max_speech_duration = 20
    cfg.sample_rate = 16000
    vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=120)
    load_s = time.perf_counter() - t0

    samples, sr = read_wav(path)
    t1 = time.perf_counter()
    segments = []
    window = cfg.silero_vad.window_size

    def drain():
        while not vad.empty():
            seg = vad.front
            stream = rec.create_stream()
            stream.accept_waveform(sr, seg.samples)
            rec.decode_stream(stream)
            start = seg.start / sr
            segments.append({"start": round(start, 2), "end": round(start + len(seg.samples) / sr, 2),
                             "text": stream.result.text, "lang": stream.result.lang})
            vad.pop()

    for i in range(0, len(samples), window):
        vad.accept_waveform(samples[i:i + window])
        drain()
    vad.flush()
    drain()
    return _report("sherpa-onnx+SenseVoice-int8", samples, sr, load_s, time.perf_counter() - t1, segments)


def run_mlx(path: str) -> dict:
    from mlx_audio.stt.utils import load_model

    t0 = time.perf_counter()
    model = load_model(MLX_MODEL)
    load_s = time.perf_counter() - t0
    samples, sr = read_wav(path)
    t1 = time.perf_counter()
    out = model.generate(path)
    segs = getattr(out, "segments", None) or []
    segments = [{"start": round(float(s.get("start", 0)), 2), "end": round(float(s.get("end", 0)), 2),
                 "text": s.get("text", "")} for s in segs] or [{"start": 0, "end": 0, "text": getattr(out, "text", "")}]
    return _report(f"mlx-audio:{MLX_MODEL}", samples, sr, load_s, time.perf_counter() - t1, segments)


def run_whispercpp(path: str) -> dict:
    samples, sr = read_wav(path)
    out_base = Path(os.getenv("TMPDIR", "/tmp")) / "v2_whispercpp"
    t1 = time.perf_counter()
    subprocess.run(["whisper-cli", "-m", str(WHISPER_CPP_MODEL), "-f", path, "-l", "auto",
                    "-oj", "-of", str(out_base), "-np"], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elapsed = time.perf_counter() - t1
    data = json.loads(out_base.with_suffix(".json").read_text(encoding="utf-8"))
    segments = [{"start": s["offsets"]["from"] / 1000, "end": s["offsets"]["to"] / 1000, "text": s["text"]}
                for s in data.get("transcription", [])]
    # whisper-cli loads the model inside the timed run; load time is included.
    return _report("whisper.cpp:large-v3-turbo-q5_0", samples, sr, 0.0, elapsed, segments)


def _report(backend, samples, sr, load_s, run_s, segments) -> dict:
    audio_s = len(samples) / sr
    text = "".join(s["text"] for s in segments)
    return {"backend": backend, "audio_s": round(audio_s, 1), "load_s": round(load_s, 2),
            "transcribe_s": round(run_s, 2), "x_realtime": round(audio_s / run_s, 1) if run_s else None,
            "segments": len(segments), "chars": len(text), "sample": text[:200],
            "first_segments": segments[:3], "text": text}


if __name__ == "__main__":
    backend, wav = sys.argv[1], sys.argv[2]
    fn = {"sherpa": run_sherpa, "mlx": run_mlx, "whispercpp": run_whispercpp}[backend]
    print(json.dumps(fn(wav), ensure_ascii=False))
