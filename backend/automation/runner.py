"""Roz ka auto run: best video → process → best clip(s) → render → upload.

Ye wahi pipeline hai jo dashboard se manually chalti hai
(queue.run_pipeline + render_all_approved + routes ka upload worker) —
automation sirf use schedule par, bina button dabaye chalata hai.

Note: render ke baad source video auto-delete wala rule (pichli
demand) yahan bhi lagu hai — render_all_approved khud saaf kar deta
hai. Processed video dobara nahi uthaya jata (store.processed_ids),
chahe upload fail hi kyon na ho — rendered Short project me pada
rahega, Editor se haath se upload ho sakta hai."""
from __future__ import annotations

import threading
from datetime import date

from ..jobs import progress, queue
from ..storage import project_manager as pm
from . import sources as src_mod
from . import store

_RUN_LOCK = threading.Lock()
_running = False


def is_running() -> bool:
    return _running


def _upload_clip_sync(cid: str) -> dict:
    """Ek rendered clip ko abhi, isi thread me upload karo aur
    metadata.upload ka aakhri status lauta do. Dashboard ke manual
    upload wala hi worker reuse hota hai (routes._upload_worker) —
    title/description/tags bhi wahi _shorts_package banata hai."""
    from ..api.routes import _shorts_package, _upload_worker
    from ..storage import database as db

    row = db.query_one("SELECT * FROM clips WHERE id=?", (cid,))
    if not row:
        return {"status": "failed", "error": "clip not found"}
    md = db.loads(row.get("metadata"), {})
    title, description, tags = _shorts_package(row, md)
    _upload_worker(cid, title, description, tags)
    row = db.query_one("SELECT * FROM clips WHERE id=?", (cid,))
    md = db.loads(row.get("metadata"), {}) if row else {}
    return md.get("upload") or {"status": "failed", "error": "upload status missing"}


def run_daily(force: bool = False) -> dict:
    """Aaj ka auto run chalao. Ek run pehle se chal raha ho to dusra
    nahi chalega (double upload ka risk). force scheduler ke due-check
    ko bypass karta hai (Run-now button ke liye)."""
    global _running
    if not _RUN_LOCK.acquire(blocking=False):
        return {"status": "already_running"}
    _running = True
    try:
        return _run_daily_inner()
    finally:
        _running = False
        _RUN_LOCK.release()


def _run_daily_inner() -> dict:
    cfg = store.load()
    today = date.today().isoformat()
    result: dict = {"date": today, "status": "started", "uploaded": [], "errors": []}

    def _finish(status: str) -> dict:
        result["status"] = status
        store.update(last_run_date=today, last_run=result)
        return result

    from ..upload.youtube import is_configured

    if not is_configured():
        result["errors"].append(
            "YouTube login nahi hai / token expire — pehle dobara login karo "
            "(scripts/youtube_auth.py), warna auto upload nahi hoga")
        return _finish("youtube_not_connected")

    pick = src_mod.pick_next_video(cfg.get("sources") or [],
                                   cfg.get("processed_video_ids") or [])
    if not pick:
        return _finish("no_new_video")
    result.update({"video_title": pick["title"], "video_url": pick["url"],
                   "source": pick["source"]})

    project = pm.create_project((pick["title"] or "YouTube video")[:120],
                                "youtube", pick["url"])
    pid = project["id"]
    result["project_id"] = pid
    job = progress.create_job(pid)
    queue.run_pipeline(job["id"], pid, {})
    job = progress.get_job(job["id"]) or {}
    if job.get("stage") != "done":
        result["errors"].append(
            f"Processing fail ho gayi: {job.get('error') or job.get('stage')}")
        return _finish("process_failed")
    # Video consume ho gaya — kal dobara yahi na uthe. Render/upload
    # fail ho to bhi Shorts project me rahenge (haath se upload hoga).
    store.mark_processed(pick["id"])

    clips = [c for c in pm.list_clips(pid) if c.get("status") == "pending"]
    n = max(1, int(cfg.get("uploads_per_day") or 1))
    chosen = clips[:n]  # list_clips score ke descending order me hai — best pehle
    if not chosen:
        result["errors"].append("Koi clip nahi bana (sab ke score kam honge)")
        return _finish("no_clips")
    for c in chosen:
        pm.update_clip(c["id"], status="approved")
    rjob = progress.create_job(pid)
    queue.render_all_approved(rjob["id"], pid)

    for c in chosen:
        fresh = next((x for x in pm.list_clips(pid) if x["id"] == c["id"]), {})
        if fresh.get("status") != "rendered" or not fresh.get("output_path"):
            result["errors"].append(f"Clip render nahi hua: {c['id']}")
            continue
        up = _upload_clip_sync(c["id"])
        if up.get("status") == "uploaded" and up.get("youtube_url"):
            result["uploaded"].append(up["youtube_url"])
        else:
            result["errors"].append(
                f"Upload fail: {up.get('error') or up.get('status')}")
    return _finish("done" if result["uploaded"] else "upload_failed")
