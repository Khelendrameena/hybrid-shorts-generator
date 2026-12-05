"""Analysis proxy ke tests (2026-12-05): 1-ghante ke video par
analysis stage ghanton atak raha tha kyunki scenes/frames/faces
teeno passes full-res original par ghoomte the. Proxy chhota
(480p) hota hai, ek baar banta hai, fail ho to None (caller
original par gir jata hai)."""
import subprocess

from backend.video import proxy as proxy_mod


def _fake_run_ok(cmd, **kw):
    out = cmd[-1]
    with open(out, "wb") as f:
        f.write(b"proxy-bytes")
    return subprocess.CompletedProcess(cmd, 0, "", "")


def test_proxy_created_then_cached(tmp_path, monkeypatch):
    calls = {"n": 0}

    def run(cmd, **kw):
        calls["n"] += 1
        return _fake_run_ok(cmd, **kw)

    monkeypatch.setattr(proxy_mod.subprocess, "run", run)
    src = tmp_path / "source.mp4"
    src.write_bytes(b"video")
    p1 = proxy_mod.analysis_proxy(src, tmp_path)
    assert p1 is not None and p1.exists()
    p2 = proxy_mod.analysis_proxy(src, tmp_path)
    assert p2 == p1 and calls["n"] == 1  # dusri baar cache se


def test_proxy_failure_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(proxy_mod.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "err"))
    src = tmp_path / "source.mp4"
    src.write_bytes(b"video")
    assert proxy_mod.analysis_proxy(src, tmp_path) is None
