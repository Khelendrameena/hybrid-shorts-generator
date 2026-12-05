"""Auto mode ke tests (2026-12-05, user demand: background service +
roz schedule par best video process karke Short auto-upload).

Network/GPU kuch nahi chalta — store, due-logic, video-picking aur
runner ki orchestration stub se verify hoti hai."""
from datetime import datetime

import pytest

from backend.automation import runner, scheduler, sources, store


@pytest.fixture()
def tmp_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    return tmp_path


def test_store_roundtrip_and_defaults(tmp_store):
    cfg = store.load()
    assert cfg["enabled"] is False and cfg["daily_time"] == "11:00"
    store.update(enabled=True, daily_time="09:30", sources=["https://www.youtube.com/@x"])
    cfg = store.load()
    assert cfg["enabled"] is True and cfg["daily_time"] == "09:30"
    store.mark_processed("vid1")
    store.mark_processed("vid1")  # duplicate na bane
    store.mark_processed("vid2")
    assert store.load()["processed_video_ids"] == ["vid1", "vid2"]


def test_is_due_logic():
    now = datetime(2026, 12, 5, 12, 0)
    base = {"enabled": True, "daily_time": "11:00", "last_run_date": None}
    assert scheduler.is_due(base, now) is True           # waqt nikal gaya, run nahi hua
    assert scheduler.is_due({**base, "last_run_date": "2026-12-05"}, now) is False  # aaj ho gaya
    assert scheduler.is_due({**base, "enabled": False}, now) is False
    assert scheduler.is_due(base, datetime(2026, 12, 5, 10, 0)) is False  # waqt nahi aaya
    assert scheduler.is_due({**base, "daily_time": "galat"}, now) is False  # kharab time = no run


def test_channel_videos_url():
    assert sources.channel_videos_url("https://www.youtube.com/@chan") == \
        "https://www.youtube.com/@chan/videos"
    assert sources.channel_videos_url("https://www.youtube.com/@chan/videos") == \
        "https://www.youtube.com/@chan/videos"
    pl = "https://www.youtube.com/playlist?list=PL123"
    assert sources.channel_videos_url(pl) == pl  # playlist ko mat chhedo


def test_pick_next_video_skips_processed(monkeypatch):
    entries = {
        "chan": [{"id": "v1", "title": "purana"}, {"id": "v2", "title": "naya"}],
    }
    monkeypatch.setattr(sources, "_entries", lambda src: entries["chan"])
    pick = sources.pick_next_video(["https://www.youtube.com/@chan"], ["v1"])
    assert pick["id"] == "v2" and pick["title"] == "naya"
    assert sources.pick_next_video(["https://www.youtube.com/@chan"], ["v1", "v2"]) is None


def test_pick_next_video_direct_url(monkeypatch):
    monkeypatch.setattr(sources, "_entries",
                        lambda src: [{"id": "abc123", "title": "Seedha video"}])
    pick = sources.pick_next_video(["https://www.youtube.com/watch?v=abc123"], [])
    assert pick["url"].startswith("http") and pick["id"] == "abc123"


class _FakePM:
    def __init__(self):
        self.clips = [
            {"id": "c1", "status": "pending", "score": 90, "output_path": None},
            {"id": "c2", "status": "pending", "score": 70, "output_path": None},
        ]
        self.project = {"id": "p1"}

    def create_project(self, title, source_type, source_ref):
        return dict(self.project)

    def list_clips(self, pid):
        return [dict(c) for c in self.clips]

    def update_clip(self, cid, **kw):
        for c in self.clips:
            if c["id"] == cid:
                c.update(kw)


def test_run_daily_end_to_end(tmp_store, monkeypatch):
    store.update(enabled=True, sources=["https://www.youtube.com/@chan"],
                 uploads_per_day=1)
    fake_pm = _FakePM()
    monkeypatch.setattr(runner, "pm", fake_pm)
    monkeypatch.setattr(runner.src_mod, "pick_next_video",
                        lambda srcs, done: {"id": "v9", "url": "https://www.youtube.com/watch?v=v9",
                                            "title": "Aaj ka video", "source": srcs[0]})
    monkeypatch.setattr(runner.progress, "create_job", lambda pid: {"id": "j1"})
    monkeypatch.setattr(runner.progress, "get_job", lambda jid: {"stage": "done"})
    monkeypatch.setattr(runner.queue, "run_pipeline", lambda jid, pid, opts: None)

    def fake_render(jid, pid):
        for c in fake_pm.clips:
            if c["status"] == "approved":
                c["status"] = "rendered"
                c["output_path"] = "/tmp/x.mp4"

    monkeypatch.setattr(runner.queue, "render_all_approved", fake_render)
    monkeypatch.setattr(runner, "_upload_clip_sync",
                        lambda cid: {"status": "uploaded",
                                     "youtube_url": "https://www.youtube.com/watch?v=UP1"})
    import backend.upload.youtube as ytmod
    monkeypatch.setattr(ytmod, "is_configured", lambda: True)

    result = runner.run_daily(force=True)
    assert result["status"] == "done"
    assert result["uploaded"] == ["https://www.youtube.com/watch?v=UP1"]
    # uploads_per_day=1: sirf best clip (c1) approve hua, c2 pending raha
    assert fake_pm.clips[0]["status"] == "rendered"
    assert fake_pm.clips[1]["status"] == "pending"
    saved = store.load()
    assert saved["processed_video_ids"] == ["v9"]
    assert saved["last_run"]["status"] == "done"


def test_run_daily_no_youtube_login(tmp_store, monkeypatch):
    store.update(enabled=True, sources=["https://www.youtube.com/@chan"])
    import backend.upload.youtube as ytmod
    monkeypatch.setattr(ytmod, "is_configured", lambda: False)
    result = runner.run_daily(force=True)
    assert result["status"] == "youtube_not_connected"
    assert store.load()["processed_video_ids"] == []  # kuch consume nahi hua


def test_automation_api_roundtrip(tmp_store):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from backend.main import app

    c = TestClient(app)
    r = c.get("/api/automation")
    assert r.status_code == 200 and r.json()["enabled"] is False
    r = c.post("/api/automation", json={
        "enabled": True, "daily_time": "10:30", "uploads_per_day": 2,
        "sources": ["https://www.youtube.com/@chan"]})
    assert r.status_code == 200 and r.json()["daily_time"] == "10:30"
    r = c.post("/api/automation", json={"daily_time": "25:99"})
    assert r.status_code == 400  # galat time reject
    r = c.post("/api/automation", json={"sources": ["https://vimeo.com/123"]})
    assert r.status_code == 400  # YouTube ke bahar ka URL reject
