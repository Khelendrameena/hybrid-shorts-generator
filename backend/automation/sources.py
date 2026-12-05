"""Auto mode ke liye agla source video chunna.

Sources teen tarah ke ho sakte hain (Settings me ek per line):
  - seedha video URL (watch / youtu.be / shorts) — wahi video, ek baar
  - playlist URL — playlist ka sabse pehla unprocessed video
  - channel URL (/@handle, /channel/UC.., /c/.., /user/..) — channel ke
    latest uploads me se sabse pehla unprocessed video

Jo video ek baar process ho gaya, uska id store me note ho jata hai —
dobara kabhi nahi uthaya jata."""
from __future__ import annotations

import re

_VIDEO_ID_RE = re.compile(r"(?:v=|youtu\.be/|/shorts/|/live/)([A-Za-z0-9_-]{6,})")


def video_id_from_any(url: str) -> str:
    m = _VIDEO_ID_RE.search(url or "")
    return m.group(1) if m else ""


def is_video_url(url: str) -> bool:
    return bool(video_id_from_any(url))


def channel_videos_url(url: str) -> str:
    """Channel ke URL ko uske /videos (uploads) page me badlo.
    Playlist aur pehle se /videos|/shorts|/streams wale URL waisi hi."""
    u = (url or "").rstrip("/")
    if "list=" in u or "/playlist" in u:
        return u
    if re.search(r"/(videos|shorts|streams)$", u):
        return u
    return u + "/videos"


def _entries(source: str) -> list[dict]:
    """Source ke candidate entries (newest pehle), bina download kiye —
    sirf metadata (flat playlist)."""
    import yt_dlp  # type: ignore

    single = is_video_url(source)
    url = source if single else channel_videos_url(source)
    opts = {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True,
            "playlistend": 15, "noplaylist": single}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        return []
    entries = info.get("entries")
    if entries:
        return [e for e in entries if e]
    return [info]


def pick_next_video(sources: list[str], processed_ids) -> dict | None:
    """Pehla unprocessed video: {id, url, title, source} ya None.
    Ek source fail ho (private/deleted) to baaki sources chalte rahen."""
    done = set(processed_ids or [])
    for src in sources or []:
        src = (src or "").strip()
        if not src:
            continue
        try:
            entries = _entries(src)
        except Exception:
            continue
        for e in entries:
            vid = e.get("id") or video_id_from_any(e.get("url") or "")
            if not vid or vid in done:
                continue
            url = e.get("url") or ""
            if not url.startswith("http"):
                url = f"https://www.youtube.com/watch?v={vid}"
            return {"id": vid, "url": url,
                    "title": e.get("title") or "YouTube video", "source": src}
    return None
