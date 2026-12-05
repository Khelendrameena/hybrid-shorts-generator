# Auto Mode — background service + roz automatic Short upload

User ki demand (2026-12-05) par bana hai. Teen hisse hain:

## 1. Background service (run.sh baar-baar nahi)

```bash
bash scripts/install-autostart.sh   # ek baar — PC/WSL start par auto-start
bash scripts/service.sh status      # chal raha hai ya nahi
bash scripts/service.sh logs        # live logs
bash scripts/service.sh stop        # band karna ho to
```

`install-autostart.sh` pehle systemd user service lagata hai (WSL me
`/etc/wsl.conf` me systemd on ho to), warna cron `@reboot`, warna
Windows Task Scheduler ke steps print karta hai. Service crash ho to
5 second me apne aap restart hoti hai (supervisor loop).

**Sach baat:** app tumhare PC par hi chalta hai (local-only design).
PC/WSL band hai to kuch upload nahi hoga — lekin agle start par us
din ka run **catch-up** ho jayega (scheduler har 30s me dekhta hai:
waqt nikal gaya + aaj run nahi hua = abhi chalao).

## 2. Roz ka auto run (Settings → Auto Mode)

Settings page ke neeche **Auto Mode** panel hai:

- **ON/OFF** — master switch
- **Time** — roz kis baje (PC ki ghadi, IST)
- **Uploads per day** — roz kitne Shorts (best score wale pehle), default 1
- **Sources** — ek line = ek URL. Teen tarah ke chalte hain:
  - Channel: `https://www.youtube.com/@ChannelName` → roz uska sabse naya video
  - Playlist: `https://www.youtube.com/playlist?list=PL...` → agla unprocessed video
  - Seedha video URL → wahi video (ek baar)

Run ka flow wahi hai jo haath se hota hai: captions/Whisper →
analysis → Laya best clips → sabse achha clip approve → render →
YouTube upload (title/hook/hashtags Ollama wale hi). Jo video ek
baar process ho gaya wo **dobara kabhi nahi** uthaya jata.

Har run ka result Settings panel me dikhta hai (date, status, video,
uploaded link, errors) aur `data/automation.json` me save rehta hai.

## 3. Dhyaan rahe

- **YouTube login (token)** expire ho to run `youtube_not_connected`
  status ke saath ruk jayega — OAuth app ko "In production" publish
  karne se token lambe samay chalta hai (warna har ~7 din dobara
  login). Status panel me wajah saaf dikhti hai.
- Render ke baad **source video auto-delete** wala rule auto mode me
  bhi lagu hai — disk par sirf Shorts rahenge. Upload fail ho jaye
  to bhi rendered Short project me pada rahega; Editor se haath se
  upload ho sakta hai.
- Test karne ke liye Settings me **"▶ Abhi chalao"** button hai —
  schedule ka wait kiye bina aaj ka run turant chal jata hai.
- Auto mode band karna ho to Settings me switch OFF — ya service hi
  band kar do (`scripts/service.sh stop`). Manual tareeka (Editor se
  upload) hamesha ki tarah chalta rahega.
