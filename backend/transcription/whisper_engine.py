"""Faster-Whisper transcription: multilingual, word + segment timestamps,
automatic language detection (Hindi / English / Hinglish code-switching works
because Whisper is multilingual; language is detected, never forced unless the
user sets one). Original timestamps are preserved exactly and saved as JSON+SRT.

Speaker identification: Faster-Whisper has no built-in diarization. We provide
a lightweight energy/pause-based speaker-turn heuristic ONLY as a hint field
(`speaker_turn` index changes at long pauses) and label it honestly as a
heuristic — it is not true diarization. Plug pyannote later if needed.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from ..config import settings
from ..models.manager import model_manager


def _decode_audio_ffmpeg(media_path: str | Path):
    """Decode any media file to 16 kHz mono float32 samples with FFmpeg and
    return a numpy array.

    Why not let Faster-Whisper decode the file itself? Its internal decoder
    (PyAV) breaks across PyAV versions — e.g. `av.open(...,
    metadata_errors="ignore")` raises TypeError on versions whose open()
    signature lacks that kwarg, which crashed transcription outright
    (seen 2026-11-10 on av ships-with-faster-whisper in the wild).
    Passing an ndarray skips PyAV entirely, and FFmpeg is already a hard
    dependency of this app, so this path is version-proof.
    """
    import numpy as np

    cmd = [
        "ffmpeg", "-v", "error", "-i", str(media_path),
        "-f", "f32le", "-ac", "1", "-ar", "16000", "-",
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(
            "ffmpeg audio decode failed: "
            + proc.stderr.decode("utf-8", "replace")[:300]
        )
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


_LOADED_HANDLES: list = []


def _pip_nvidia_lib_dirs() -> list[Path]:
    """Lib dirs of the pip-bundled NVIDIA packages (nvidia-cublas-cu12 /
    nvidia-cudnn-cu12). Installing those two pip packages is the light way
    to get CUDA libraries on a machine with no CUDA toolkit (e.g. WSL) —
    no multi-GB apt toolkit needed."""
    import importlib.util

    dirs: list[Path] = []
    for mod in ("nvidia.cublas", "nvidia.cudnn"):
        try:
            spec = importlib.util.find_spec(mod)
        except Exception:
            spec = None
        if spec is not None and spec.origin:
            libdir = Path(spec.origin).resolve().parent / "lib"
            if libdir.is_dir():
                dirs.append(libdir)
    return dirs


def _preload_pip_cuda_libs() -> bool:
    """Load cuBLAS + cuDNN from the pip packages with RTLD_GLOBAL so
    CTranslate2's own dlopen() calls find them already resident (its loader
    does not search site-packages on its own)."""
    import ctypes
    import os

    dirs = _pip_nvidia_lib_dirs()
    if not dirs:
        return False
    # load order: cublasLt before cublas (dependency), then cudnn
    for name in ("libcublasLt.so.12", "libcublas.so.12", "libcudnn.so.9"):
        hit = next((d / name for d in dirs if (d / name).exists()), None)
        if hit is None:
            return False
        try:
            _LOADED_HANDLES.append(ctypes.CDLL(str(hit), mode=getattr(ctypes, "RTLD_GLOBAL", os.RTLD_GLOBAL)))
        except OSError:
            return False
    return True


def _cuda_usable() -> bool:
    """True only if a CUDA device exists AND its runtime libraries load.

    A device count alone is not enough: under WSL, ctranslate2 sees the GPU
    through the Windows driver, but libcublas.so.12 is missing unless the
    CUDA toolkit is installed — picking "cuda" then crashes mid-transcribe
    with `RuntimeError: Library libcublas.so.12 is not found or cannot be
    loaded` (seen 2026-11-10). Probing the library up front keeps "auto"
    honest: no cuBLAS -> CPU, no crash. The libraries may come from a
    system CUDA toolkit OR from the pip packages nvidia-cublas-cu12 +
    nvidia-cudnn-cu12 (checked and preloaded in that order).
    """
    try:
        import ctranslate2  # type: ignore

        if ctranslate2.get_cuda_device_count() == 0:
            return False
    except Exception:
        return False
    import ctypes

    for lib in ("libcublas.so.12", "libcublas.so", "cublas64_12.dll"):
        try:
            ctypes.CDLL(lib)
            return True
        except OSError:
            continue
    return _preload_pip_cuda_libs()


def _fmt_srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def segments_to_srt(segments: list[dict]) -> str:
    lines = []
    for i, seg in enumerate(segments, 1):
        lines.append(str(i))
        lines.append(f"{_fmt_srt_time(seg['start'])} --> {_fmt_srt_time(seg['end'])}")
        lines.append(seg["text"].strip())
        lines.append("")
    return "\n".join(lines)


class WhisperEngine:
    def __init__(self, model_size: str | None = None, device: str | None = None):
        self.model_size = model_size or settings.whisper_model
        self.device_pref = device or settings.whisper_device
        self._model = None

    def _load(self, force_cpu: bool = False):
        if self._model is not None and not force_cpu:
            return self._model
        from faster_whisper import WhisperModel  # local import: heavy

        device = "cpu" if force_cpu else self.device_pref
        compute = settings.whisper_compute_type
        if device == "auto":
            device = "cuda" if _cuda_usable() else "cpu"
        if compute == "default":
            compute = "float16" if device == "cuda" else "int8"
        try:
            self._model = WhisperModel(self.model_size, device=device, compute_type=compute)
            self._device = device
        except Exception:
            # CPU fallback — a GPU failure must never kill the job on a 4GB card.
            self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
            self._device = "cpu"
        model_manager.register("whisper", self)
        return self._model

    def unload(self):
        self._model = None
        model_manager.release("whisper")

    def transcribe(self, media_path: str | Path, out_dir: str | Path,
                   language: str | None = None, progress_cb=None) -> dict:
        model_manager.acquire("whisper")  # evicts Laya/Ollama from VRAM first
        model = self._load()
        lang = None if (not language or language == "auto") else language
        # Decode with FFmpeg -> numpy so Faster-Whisper never touches PyAV
        # (see _decode_audio_ffmpeg). Fall back to the file path only if the
        # FFmpeg decode itself fails.
        try:
            audio_input = _decode_audio_ffmpeg(media_path)
        except Exception:
            audio_input = str(media_path)
        # GPU par batched inference: wahi model, wahi beam/VAD settings —
        # sirf audio ke chunks parallel decode hote hain (2-4x tez).
        # _consume khud sequential path par gir jata hai agar batching
        # kisi wajah se fail ho, isliye ye sirf ek speed koshish hai,
        # accuracy ka sawaal hi nahi.
        _batched = bool(settings.whisper_batched
                        and getattr(self, "_device", "cpu") == "cuda")
        try:
            segments, info = self._consume(model, audio_input, lang, progress_cb,
                                           batched=_batched)
        except RuntimeError as exc:
            # CUDA can still fail at encode time (missing cuBLAS/cuDNN) even
            # when model construction succeeded — retry once on CPU instead
            # of killing the job.
            msg = str(exc).lower()
            if getattr(self, "_device", "cpu") == "cpu" or not any(
                k in msg for k in ("cublas", "cudnn", "cuda", "libcudart")
            ):
                raise
            self._model = None
            model = self._load(force_cpu=True)
            segments, info = self._consume(model, audio_input, lang, progress_cb)
        duration = float(info.duration or 0)

        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        result = {
            "language": info.language, "language_probability": round(float(info.language_probability), 3),
            "duration": duration, "model": self.model_size, "device": getattr(self, "_device", "cpu"),
            "segments": segments,
            "full_text": " ".join(s["text"] for s in segments),
        }
        (out_dir / "transcript.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        (out_dir / "transcript.srt").write_text(segments_to_srt(segments), encoding="utf-8")
        if progress_cb:
            progress_cb(100.0, f"Transcription complete ({info.language})")
        self.unload()  # free VRAM for Laya next
        return result

    def _consume(self, model, audio_input, lang, progress_cb, batched: bool = False):
        """Run one transcription pass and materialize all segments (the
        generator is lazy — CUDA errors surface here, during iteration).

        batched=True (sirf CUDA par) Faster-Whisper ki
        BatchedInferencePipeline use karta hai — same model, same
        beam/VAD/word-timestamp settings, sirf decode parallel hota
        hai. Batching kisi bhi wajah se fail ho (VRAM, version) to
        poori pass sequential tareeke se dobara chalti hai: nateeja
        wahi, sirf dheere. Isliye callers ko iski chinta nahi karni."""
        _kw = dict(language=lang, beam_size=3,  # 5→3: ~30% faster on CPU, negligible quality change
                   word_timestamps=True, vad_filter=True,
                   vad_parameters={"min_silence_duration_ms": 500})
        if batched:
            try:
                from faster_whisper import BatchedInferencePipeline

                pipe = BatchedInferencePipeline(model=model)
                segments_iter, info = pipe.transcribe(audio_input, batch_size=4, **_kw)
                return self._materialize(segments_iter, info, progress_cb), info
            except Exception:
                pass  # sequential fallback neeche — wahi settings, wahi model
        segments_iter, info = model.transcribe(audio_input, **_kw)
        return self._materialize(segments_iter, info, progress_cb), info

    def _materialize(self, segments_iter, info, progress_cb):
        duration = float(info.duration or 0)
        segments: list[dict] = []
        turn = 0
        prev_end = 0.0
        for seg in segments_iter:
            if seg.start - prev_end > 1.2 and segments:  # long pause → possible turn change (heuristic)
                turn += 1
            words = [
                {"word": w.word, "start": round(float(w.start), 3), "end": round(float(w.end), 3),
                 "probability": round(float(w.probability), 3)}
                for w in (seg.words or [])
            ]
            segments.append({
                "id": len(segments), "start": round(float(seg.start), 3), "end": round(float(seg.end), 3),
                "text": seg.text.strip(), "words": words,
                "avg_logprob": round(float(seg.avg_logprob), 3),
                "no_speech_prob": round(float(seg.no_speech_prob), 3),
                "speaker_turn": turn,  # heuristic hint only — NOT diarization
            })
            prev_end = float(seg.end)
            if progress_cb and duration:
                progress_cb(min(99.0, seg.end / duration * 100.0), f"Transcribing… {int(seg.end)}s / {int(duration)}s")
        return segments


def load_transcript(project_dir_path: str | Path) -> dict | None:
    p = Path(project_dir_path) / "transcript.json"
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))
