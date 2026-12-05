"""Analysis ke liye chhota proxy video (max 854x480).

Scene detection, frame features aur face tracking ko sirf
TIMESTAMPS aur normalized (0..1) positions chahiye — unhe 1080p
original ki zaroorat hi nahi. Teeno passes original par ghumane se
1 ghante ka video ghanton atak jata tha (user report 2026-12-05);
chhote proxy par wahi kaam kai guna tez hota hai. Proxy ek hi baar
banta hai, project folder me rehta hai, aur render ke baad source
ke saath delete ho jata hai (jobs/queue ka cleanup)."""
from __future__ import annotations

import subprocess
from pathlib import Path


def analysis_proxy(video_path: str | Path, project_dir: str | Path) -> Path | None:
    """Proxy banao (ya cache se lauta do). Fail ho to None — caller
    original par hi analysis karega (purana behaviour, dheere sahi)."""
    out = Path(project_dir) / "proxy_480.mp4"
    if out.exists() and out.stat().st_size > 0:
        return out
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(video_path),
           "-vf", "scale=w='min(854,iw)':h='min(480,ih)':force_original_aspect_ratio=decrease",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
           "-g", "60", "-an", str(out)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if r.returncode == 0 and out.exists() and out.stat().st_size > 0:
            return out
    except Exception:
        pass
    return None
