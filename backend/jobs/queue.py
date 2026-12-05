"""The processing pipeline — one job, staged, checkpointed, cancellable.

Stage order enforces the VRAM rule on a 4GB RTX 3050:
  Whisper (GPU) → unload → video analysis (CPU/OpenCV) → Laya (GPU/CPU) →
  unload → Ollama qwen3:4b (GPU, keep_alive=0) → FFmpeg renders (CPU/GPU enc).
Heavy models are never resident together (see models/manager.py).
"""
from __future__ import annotations

import json
import threading
import time
import traceback
from pathlib import Path

from ..config import settings
from ..storage import project_manager as pm
from . import progress


def _cb(job_id: str, stage: str):
    def cb(pct: float, msg: str = ""):
        if progress.is_cancelled(job_id):
            raise InterruptedError("Cancelled by user")
        progress.update_job(job_id, stage=stage, progress=pct, message=msg)
    return cb


def run_pipeline(job_id: str, project_id: str, opts: dict | None = None) -> None:
    opts = opts or {}
    project = pm.get_project(project_id)
    if not project:
        progress.update_job(job_id, stage="failed", error="Project not found")
        return
    pdir = pm.project_dir(project_id)
    job = progress.get_job(job_id) or {}
    ckpt: dict = job.get("checkpoint") or {}

    try:
        # ---- transcript: captions pehle, phir audio-first Whisper ---------
        # YouTube captions ke liye video file ki zaroorat hi nahi, isliye
        # wo check download se PEHLE hota hai. Captions na milein to purana
        # flow pehle poora video (100-500 MB) download karke PHIR Whisper
        # chalata tha — download aur transcribe ek ke baad ek. Ab sirf
        # AUDIO (~1 MB/min) download karke Whisper chalao, aur video usi
        # beech background thread me download karo: network aur GPU alag
        # resources hain, dono ka kaam overlap ho jata hai. Accuracy par
        # koi farak nahi — Whisper ko hamesha sirf audio hi sunna hota
        # hai. (user demand 2026-12-05: bina-captions videos me
        # transcript bahut slow tha, downloading samet.)
        video_path = project.get("video_path")
        transcript = None
        tpath = pdir / "transcript.json"
        _restored = bool(ckpt.get("transcript_done") and tpath.exists())
        if _restored:
            transcript = json.loads(tpath.read_text(encoding="utf-8"))
            progress.update_job(job_id, stage="transcribing", progress=100, message="Transcript restored from checkpoint")
        else:
            _t0 = time.perf_counter()
            # YouTube ke apne captions pehle (seconds me mil jate hain) —
            # Whisper sirf tab, jab captions na milein ya source local file ho.
            if (settings.transcript_source != "whisper"
                    and project["source_type"] == "youtube" and project.get("source_ref")):
                progress.update_job(job_id, stage="transcribing", progress=5,
                                    message="YouTube captions check kar raha hoon…")
                from ..transcription.youtube_captions import fetch_youtube_captions

                transcript = fetch_youtube_captions(
                    project["source_ref"], pdir,
                    preferred_language=opts.get("language") or settings.default_language,
                    progress_cb=_cb(job_id, "transcribing"))
                if transcript:
                    _el = time.perf_counter() - _t0
                    print(f"[pipeline] transcript via YouTube captions in {_el:.1f}s "
                          f"({transcript.get('caption_kind')}, {transcript.get('caption_lang')})", flush=True)
                    progress.update_job(job_id, stage="transcribing", progress=100,
                                        message=f"YouTube captions se transcript mila — {_el:.0f}s me, "
                                                f"Whisper skip (bahut time bacha)")
            if transcript is None and project["source_type"] == "youtube" and not video_path:
                # Captions nahi mile: audio-first + video background me.
                from ..video.downloader import download_youtube, download_youtube_audio

                progress.update_job(job_id, stage="downloading", progress=0,
                                    message="Sirf audio download kar raha hoon (transcript ke liye) — "
                                            "video background me ayega…")
                audio_path = download_youtube_audio(project["source_ref"], project_id,
                                                    progress_cb=_cb(job_id, "downloading"))
                _dl: dict = {}

                def _video_bg():
                    try:
                        _dl["path"] = str(download_youtube(project["source_ref"], project_id))
                    except Exception as e:  # join ke baad uthaya jayega
                        _dl["error"] = e

                _th = threading.Thread(target=_video_bg, daemon=True)
                _th.start()
                progress.update_job(job_id, stage="transcribing", progress=0,
                                    message="Faster-Whisper se transcribe kar raha hoon "
                                            "(video background me download ho raha hai)…")
                from ..transcription.whisper_engine import WhisperEngine

                transcript = WhisperEngine().transcribe(
                    audio_path, pdir, language=opts.get("language") or settings.default_language,
                    progress_cb=_cb(job_id, "transcribing"))
                _el = time.perf_counter() - _t0
                print(f"[pipeline] transcribe (audio-first) took {_el:.1f}s "
                      f"(device={transcript.get('device')})", flush=True)
                progress.update_job(job_id,
                                    message=f"Transcribed in {_el:.0f}s on {transcript.get('device', 'cpu')}")
                while _th.is_alive():
                    if progress.is_cancelled(job_id):
                        raise InterruptedError("Cancelled by user")
                    progress.update_job(job_id, stage="downloading", progress=95,
                                        message="Transcript ready hai — video download ka wait kar raha hoon…")
                    _th.join(timeout=1.0)
                if "error" in _dl:
                    raise RuntimeError(f"Video download fail ho gaya: {_dl['error']}")
                video_path = _dl["path"]
                pm.update_project(project_id, video_path=video_path)
                try:
                    audio_path.unlink(missing_ok=True)  # audio sirf transcript ke liye tha
                except Exception:
                    pass
            if project["source_type"] == "youtube" and not video_path:
                # Transcript pehle se hai (checkpoint/captions) — ab video lao.
                progress.update_job(job_id, stage="downloading", progress=0, message="Downloading from YouTube…")
                from ..video.downloader import download_youtube

                video_path = str(download_youtube(project["source_ref"], project_id,
                                                  progress_cb=_cb(job_id, "downloading")))
                pm.update_project(project_id, video_path=video_path)

        # ---- source pakka + probe -------------------------------------------
        if not video_path or not Path(video_path).exists():
            raise RuntimeError("Source video missing — upload a file or provide a YouTube URL")
        progress.update_job(job_id, stage="probing", progress=2, message="Reading video metadata…")
        from ..video.metadata import probe

        meta = probe(video_path)
        if not meta.get("valid"):
            raise RuntimeError(f"Invalid/corrupted video: {meta.get('error') or 'no video stream'}")
        if not meta.get("has_audio"):
            raise RuntimeError("Video has no audio stream — nothing to transcribe")
        duration = float(meta["duration"])
        pm.update_project(project_id, duration=duration, status="processing",
                          meta={**(project.get("meta") or {}), "video": meta})

        # ---- Whisper: local file / forced-whisper bacha hua case ------------
        if transcript is None:
            _t0 = time.perf_counter()
            progress.update_job(job_id, stage="transcribing", progress=0,
                                message="Faster-Whisper se transcribe kar raha hoon…")
            from ..transcription.whisper_engine import WhisperEngine

            transcript = WhisperEngine().transcribe(
                video_path, pdir, language=opts.get("language") or settings.default_language,
                progress_cb=_cb(job_id, "transcribing"))
            _el = time.perf_counter() - _t0
            print(f"[pipeline] transcribe took {_el:.1f}s (device={transcript.get('device')})", flush=True)
            progress.update_job(job_id,
                                message=f"Transcribed in {_el:.0f}s on {transcript.get('device', 'cpu')}")
        if not _restored:
            pm.save_transcript_ref(project_id, str(tpath), str(pdir / "transcript.srt"), transcript["language"])
            pm.update_project(project_id, language=transcript["language"])
            progress.update_job(job_id, checkpoint={"transcript_done": True})

        # ---- video understanding -------------------------------------------
        analysis_path = pdir / "analysis.json"
        if ckpt.get("analysis_done") and analysis_path.exists():
            analysis = json.loads(analysis_path.read_text(encoding="utf-8"))
        else:
            progress.update_job(job_id, stage="analysing_video", progress=5, message="Detecting scenes, faces, audio energy…")
            _t0 = time.perf_counter()
            from ..video.face_tracker import track_faces
            from ..video.frame_extractor import audio_energy_profile, extract_frames
            from ..video.proxy import analysis_proxy
            from ..video.scene_detector import detect_scenes

            # Teeno video passes (scenes/frames/faces) ek chhote 480p
            # proxy par chalao — original 1080p par yehi kaam 1-ghante
            # ke video ko ghanton me badal deta tha (user report
            # 2026-12-05: 1-2 ghante atka raha). In teeno ko sirf
            # timestamps aur normalized face-centres chahiye, isliye
            # results par koi farak nahi padta. Har step par progress
            # bhi update karo — pehle poori stage 5% par atki dikhti
            # thi, chaahe kaam chal raha ho.
            proxy = analysis_proxy(video_path, pdir)
            av = str(proxy) if proxy else video_path
            if proxy:
                progress.update_job(job_id, stage="analysing_video", progress=8,
                                    message="Chhota analysis copy (proxy) ready — scenes dhoondh raha hoon…")
            scenes = detect_scenes(av)
            progress.update_job(job_id, stage="analysing_video", progress=35,
                                message=f"{len(scenes)} scenes mile — frames nikaal raha hoon…")
            frames = extract_frames(av, pdir / "frames",
                                    scene_times=[s["start"] for s in scenes])
            progress.update_job(job_id, stage="analysing_video", progress=60,
                                message="Audio energy profile bana raha hoon…")
            energy = audio_energy_profile(video_path)
            progress.update_job(job_id, stage="analysing_video", progress=75,
                                message="Faces track kar raha hoon…")
            faces = track_faces(av, duration=duration,
                                progress_cb=lambda p, m: progress.update_job(
                                    job_id, stage="analysing_video",
                                    progress=75 + p * 0.25, message=m))
            analysis = {"scenes": scenes, "frames": frames, "audio_energy": energy, "face_track": faces}
            _el = time.perf_counter() - _t0
            print(f"[pipeline] video analysis took {_el:.1f}s", flush=True)
            analysis_path.write_text(json.dumps(analysis), encoding="utf-8")
            progress.update_job(job_id, checkpoint={"analysis_done": True},
                                stage="analysing_video", progress=100,
                                message=f"{len(scenes)} scenes, {len(frames)} frames analysed in {_el:.0f}s")

        # ---- Laya candidates (checkpointed) ---------------------------------
        clips_path = pdir / "candidates.json"
        clips: list[dict] = []
        if ckpt.get("candidates_done") and clips_path.exists():
            clips = json.loads(clips_path.read_text(encoding="utf-8"))
        else:
            progress.update_job(job_id, stage="laya_analysis", progress=0, message="Laya is scoring candidate moments…")
            _t0 = time.perf_counter()
            from ..analysis.candidate_detector import detect_candidates
            from ..models.laya_engine import LayaEngine

            laya = LayaEngine()
            clips = detect_candidates(
                transcript, duration, audio_energy=analysis.get("audio_energy"),
                face_track=analysis.get("face_track"), laya=laya,
                progress_cb=_cb(job_id, "laya_analysis"),
                max_clips=opts.get("max_clips"), min_score=opts.get("min_score"))
            laya.unload()
            for c in clips:
                c["project_id"] = project_id
                c["status"] = "pending"
                pm.save_clip(c)
            clips_path.write_text(json.dumps(clips, ensure_ascii=False, indent=2), encoding="utf-8")
            _el = time.perf_counter() - _t0
            print(f"[pipeline] laya analysis took {_el:.1f}s", flush=True)
            progress.update_job(job_id, checkpoint={"candidates_done": True},
                                stage="laya_analysis", progress=100,
                                message=f"{len(clips)} clips selected in {_el:.0f}s")

        # ---- Ollama metadata --------------------------------------------------
        if not ckpt.get("metadata_done"):
            progress.update_job(job_id, stage="ollama_generation", progress=0, message="Ollama is writing titles & hooks…")
            from ..models.ollama_engine import OllamaEngine

            ollama = OllamaEngine(model=opts.get("ollama_model") or settings.ollama_model)
            total = max(1, len(clips))
            _t0 = time.perf_counter()
            _via_ollama = 0
            _fb_reason = ""
            for i, c in enumerate(clips):
                if progress.is_cancelled(job_id):
                    raise InterruptedError("Cancelled by user")
                # keep_alive="5m": keep the model loaded across clips in this
                # stage (reload per clip cost 10-20s each); queue unloads it
                # once at stage end via ollama.unload().
                # Short ki text language: user's caption-language setting wins
                # over the speech-recognition language when set (title/hook/
                # description usi bhasha me jayenge jo captions ki hai).
                from ..generation.caption_translator import metadata_language

                _md_lang = (opts.get("language") or metadata_language(settings.caption_language)
                            or settings.default_language)
                md = ollama.generate_metadata(c, language=_md_lang, keep_alive="5m")
                c["metadata"] = md
                if str(md.get("source", "")).startswith("ollama"):
                    _via_ollama += 1
                else:
                    _fb_reason = md.get("fallback_reason") or _fb_reason
                pm.update_clip(c["id"], metadata=md)
                progress.update_job(job_id, stage="ollama_generation",
                                    progress=(i + 1) / total * 100.0,
                                    message=f"Metadata {i + 1}/{total}")
            ollama.unload()
            _el = time.perf_counter() - _t0
            print(f"[pipeline] metadata took {_el:.1f}s ({_via_ollama}/{total} via Ollama)", flush=True)
            _msg = f"Metadata done in {_el:.0f}s — {_via_ollama}/{total} via Ollama"
            if _via_ollama < total:
                _msg += f"; fallback used ({_fb_reason})"
            clips_path.write_text(json.dumps(clips, ensure_ascii=False, indent=2), encoding="utf-8")
            progress.update_job(job_id, checkpoint={"metadata_done": True}, message=_msg)

        pm.update_project(project_id, status="ready")
        progress.update_job(job_id, stage="done", progress=100,
                            message=f"Done — {len(clips)} Shorts ready in the Editor")
    except InterruptedError:
        progress.update_job(job_id, stage="cancelled", message="Cancelled — progress checkpointed, Resume anytime")
        pm.update_project(project_id, status="created")
    except Exception as e:
        traceback.print_exc()
        progress.update_job(job_id, stage="failed", error=str(e)[:800])
        pm.update_project(project_id, status="failed")


def start_job(project_id: str, opts: dict | None = None) -> dict:
    job = progress.create_job(project_id)
    t = threading.Thread(target=run_pipeline, args=(job["id"], project_id, opts), daemon=True)
    t.start()
    return job


def _cleanup_source_after_render(project: dict, project_id: str) -> str:
    """Render safal hone ke baad source video delete karo — disk par
    sirf Shorts/Reels rahen (user demand 2026-12-05). Local import ki
    file ka sirf project-folder wala COPY delete hota hai; user ki
    original file hamesha safe rehti hai (save_upload copy banata
    hai). Delete fail ho jaye to render ko fail mat karo — khaali
    note lauta do."""
    if not settings.delete_source_after_render:
        return ""
    src = project.get("video_path")
    if not src:
        return ""
    p = Path(src)
    if not p.exists():
        return ""
    try:
        mb = p.stat().st_size / 1048576
        p.unlink()
        try:  # analysis proxy bhi ab bekaar hai — saath saaf karo
            (pm.project_dir(project_id) / "proxy_480.mp4").unlink(missing_ok=True)
        except Exception:
            pass
        meta = dict(project.get("meta") or {})
        meta["source_deleted"] = True
        pm.update_project(project_id, video_path=None, meta=meta)
        return f" Source video delete kar diya ({mb:.0f} MB bacha) — ab disk par sirf Shorts hain."
    except Exception:
        return ""


def render_all_approved(job_id: str, project_id: str) -> None:
    """Render stage for approved clips (separate job action from the Editor)."""
    from ..rendering.ffmpeg_engine import render_clip
    from ..transcription.whisper_engine import load_transcript
    from ..video.face_tracker import dominant_face_center

    project = pm.get_project(project_id)
    pdir = pm.project_dir(project_id)
    if not project.get("video_path") or not Path(project["video_path"]).exists():
        if (project.get("meta") or {}).get("source_deleted"):
            progress.update_job(job_id, stage="failed",
                                error="Source video render ke baad auto-delete ho chuka hai — dobara "
                                      "render chahiye to naya project bana kar video phir se process "
                                      "karo. (Disk par sirf Shorts save rehte hain — yahi setting hai.)")
        else:
            progress.update_job(job_id, stage="failed",
                                error="Source video missing hai — project ko phir se process karo.")
        return
    transcript = load_transcript(pdir) or {"segments": []}
    analysis_path = pdir / "analysis.json"
    analysis = json.loads(analysis_path.read_text(encoding="utf-8")) if analysis_path.exists() else {}
    vmeta = (project.get("meta") or {}).get("video", {})
    clips = [c for c in pm.list_clips(project_id) if c["status"] in ("approved", "rendered")]
    if not clips:
        progress.update_job(job_id, stage="failed",
                            error="Koi approved clip nahi hai — pehle Editor me clip ko ✓ Approve karo, phir Render dabao.")
        return
    # Caption language: user ne alag bhasha chuni ho to captions usi me
    # translate honge (Ollama, ek baar karke cache) — warna original.
    segments = transcript["segments"]
    _cap_target = (settings.caption_language or "auto").strip().lower()
    if _cap_target != "auto":
        from ..generation.caption_translator import needs_translation, translate_segments

        if needs_translation(segments, transcript.get("language"), _cap_target):
            cache = pdir / f"captions_{_cap_target}.json"
            if cache.exists():
                segments = json.loads(cache.read_text(encoding="utf-8"))
            else:
                progress.update_job(job_id, stage="rendering", progress=0,
                                    message=f"Captions {_cap_target} me translate ho rahe hain (Ollama)…")
                segments, _note = translate_segments(segments, _cap_target)
                if segments is not transcript["segments"]:
                    cache.write_text(json.dumps(segments, ensure_ascii=False), encoding="utf-8")
                progress.update_job(job_id, stage="rendering", progress=0, message=_note)
    total = max(1, len(clips))
    try:
        for i, c in enumerate(clips):
            if progress.is_cancelled(job_id):
                raise InterruptedError("Cancelled by user")
            cx, cy, _ = dominant_face_center(analysis.get("face_track") or [], c["start"], c["end"])
            out = pdir / "renders" / f"{c.get('display_id') or c['id']}.mp4"
            theme = (c.get("metadata") or {}).get("caption_style") or settings.subtitle_theme
            render_clip(project["video_path"], c["start"], c["end"], segments,
                        out, theme=theme, face_center=(cx, cy),
                        src_w=vmeta.get("width"), src_h=vmeta.get("height"))
            pm.update_clip(c["id"], status="rendered", output_path=str(out))
            progress.update_job(job_id, stage="rendering", progress=(i + 1) / total * 100.0,
                                message=f"Rendered {i + 1}/{total}")
        _note = _cleanup_source_after_render(project, project_id)
        progress.update_job(job_id, stage="done", progress=100,
                            message=f"{len(clips)} Short(s) rendered — Editor/Export page par preview + download milega. Files: {pdir / 'renders'}{_note}")
    except InterruptedError:
        progress.update_job(job_id, stage="cancelled", message="Render cancelled")
    except Exception as e:
        progress.update_job(job_id, stage="failed", error=str(e)[:800])
