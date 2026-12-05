"""Speed + cleanup pass ke tests (2026-12-05, user demand):
- bina captions wale videos me transcript slow tha (poora video
  download + phir Whisper, ek ke baad ek) — ab audio-only download
  pehle, video background me; iske liye downloader ka audio path
  aur speed options yahan pin hain.
- Whisper batched inference (GPU) fail ho to sequential fallback —
  wahi model/settings, sirf dheere; yahan stub se verify hai.
- Render ke baad source video auto-delete (sirf Shorts bachein),
  setting band ho to kuch delete na ho.
"""
import sys
import types
from types import SimpleNamespace

import pytest

from backend.jobs import queue
from backend.video import downloader


class _FakeYDL:
    captured: dict = {}
    target_file = None

    def __init__(self, opts):
        _FakeYDL.captured = opts
        self._target = _FakeYDL.target_file

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=True):
        self._target.parent.mkdir(parents=True, exist_ok=True)
        self._target.write_bytes(b"fake-media")
        return {"title": "Some Video"}

    def prepare_filename(self, info):
        return str(self._target)


@pytest.fixture()
def fake_ytdlp(tmp_path, monkeypatch):
    def _install(filename):
        mod = types.ModuleType("yt_dlp")
        target = tmp_path / filename
        mod.YoutubeDL = _FakeYDL
        _FakeYDL.target_file = target
        _FakeYDL.captured = {}
        monkeypatch.setitem(sys.modules, "yt_dlp", mod)
        monkeypatch.setattr(downloader, "project_dir", lambda pid: tmp_path)
        return target

    return _install


def test_audio_download_is_audio_only(fake_ytdlp):
    target = fake_ytdlp("audio_Some Video.m4a")
    out = downloader.download_youtube_audio("https://www.youtube.com/watch?v=abc123", "p1")
    opts = _FakeYDL.captured
    assert out == target
    assert opts["format"].startswith("ba")  # audio-only format
    assert "merge_output_format" not in opts  # koi merge nahi


def test_video_download_has_speed_opts(fake_ytdlp):
    target = fake_ytdlp("source_Some Video.mp4")
    out = downloader.download_youtube("https://www.youtube.com/watch?v=abc123", "p1")
    opts = _FakeYDL.captured
    assert out == target
    assert opts["concurrent_fragment_downloads"] == 4
    import shutil

    if shutil.which("aria2c") is None:
        assert "external_downloader" not in opts  # aria2c na ho to skip
    else:
        assert opts["external_downloader"] == "aria2c"


def _seg(text="namaste doston"):
    return SimpleNamespace(start=0.0, end=1.0, text=text, words=[],
                           avg_logprob=-0.1, no_speech_prob=0.01)


def _info():
    return SimpleNamespace(duration=1.0, language="hi", language_probability=0.9)


def test_batched_failure_falls_back_to_sequential(monkeypatch):
    from backend.transcription.whisper_engine import WhisperEngine

    stub = types.ModuleType("faster_whisper")

    class _BoomPipe:
        def __init__(self, model=None):
            raise RuntimeError("batched unavailable")

    stub.BatchedInferencePipeline = _BoomPipe
    monkeypatch.setitem(sys.modules, "faster_whisper", stub)

    class _Model:
        def transcribe(self, audio, **kw):
            return iter([_seg()]), _info()

    engine = WhisperEngine()
    segments, info = engine._consume(_Model(), "audio", None, None, batched=True)
    assert len(segments) == 1 and segments[0]["text"] == "namaste doston"


def test_batched_path_used_when_available(monkeypatch):
    from backend.transcription.whisper_engine import WhisperEngine

    stub = types.ModuleType("faster_whisper")

    class _Pipe:
        def __init__(self, model=None):
            pass

        def transcribe(self, audio, batch_size=None, **kw):
            assert batch_size == 4
            return iter([_seg("batched hello")]), _info()

    stub.BatchedInferencePipeline = _Pipe
    monkeypatch.setitem(sys.modules, "faster_whisper", stub)

    class _Model:
        def transcribe(self, audio, **kw):
            raise AssertionError("sequential path nahi chalna chahiye")

    engine = WhisperEngine()
    segments, _ = engine._consume(_Model(), "audio", None, None, batched=True)
    assert segments[0]["text"] == "batched hello"


def test_cleanup_deletes_source_and_marks_meta(tmp_path, monkeypatch):
    src = tmp_path / "source_video.mp4"
    src.write_bytes(b"x" * 2048)
    saved = {}
    monkeypatch.setattr(queue.pm, "update_project",
                        lambda pid, **kw: saved.update(kw))
    note = queue._cleanup_source_after_render(
        {"video_path": str(src), "meta": {}}, "pid1")
    assert not src.exists()
    assert saved["video_path"] is None
    assert saved["meta"]["source_deleted"] is True
    assert "delete" in note


def test_cleanup_respects_setting_off(tmp_path, monkeypatch):
    src = tmp_path / "source_video.mp4"
    src.write_bytes(b"x")
    monkeypatch.setattr(queue.settings, "delete_source_after_render", False)
    note = queue._cleanup_source_after_render(
        {"video_path": str(src), "meta": {}}, "pid1")
    assert note == ""
    assert src.exists()
