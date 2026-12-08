# CLAUDE.md — HomeWatch

Notes for Claude (and any developer) working on this repository. Read this first,
then `README.md` (features, setup, Home Assistant, camera sizing).

## What this is

HomeWatch is the user's own self-hosted CCTV: IP cameras over RTSP, object detection
(YOLOX), face recognition (YuNet + SFace) with alerts on unknown faces, event clips,
a searchable history and timeline, live view walls of 1–16 cameras, and Home
Assistant over MQTT (plus webhooks and email alerts). Everything runs locally: no
cloud, no subscription.

- **Server**: Python package `homewatch/` with a login-protected web UI (works on
  phones). Runs in Docker, plain Python, or as a **Windows app** (installer bundles
  Python, models and ffmpeg; data in `%LOCALAPPDATA%\HomeWatch`; web UI at
  `http://127.0.0.1:8080`).
- **Android client**: native app in `android/` (`com.gruntoneer.homewatch`, Android
  8+). Live, Events, Alerts; reaches home away from Wi-Fi through **Tailscale**
  (nothing opened to the internet). Each phone gets its own key.
- The user's own machine: Windows 11, Intel i5, 24 GB RAM, **NVIDIA Quadro P400**.
  GPU work goes through ONNX Runtime **DirectML** on Windows (CUDA on Linux), with a
  CPU fallback; video decode/encode on the card where possible.

## Decisions (don't undo without asking)

- **Public repo, MIT licence** (© gruntoneer-maba). The README must say the code is
  provided as is and to use it with care. Never commit real camera addresses,
  passwords, faces, recordings or `config.yaml` / `.env`.
- Look and feel should be professional: comprehensive settings in the web UI (no
  file editing), timeline, rich dashboard, live grids of 2–16 cameras, folders and
  paths changeable from the UI.
- Kept the name HomeWatch; the Android app has its own logo.
- Camera discovery only touches private network addresses (max /22), never tries
  default or guessed passwords, one scan at a time, signed-in users only.
- The Android APK is signed with a key kept **in this repository** (fine for the
  user's own phones). Before giving it to anyone else, build with a private key
  (`HW_KEYSTORE_*` variables in `android/app/build.gradle.kts`).
- Models come from the OpenCV model zoo (Apache-2.0) and download automatically;
  no PyTorch.

## Layout

- `homewatch/` server: `camera.py`, `streams.py`, `detector.py`, `faces.py`,
  `recorder.py`, `events.py`, `notify.py` (MQTT/webhooks), `mailer.py`,
  `discovery.py`, `phones.py` (Android client keys), `web*.py` + `templates/` +
  `static/` (web UI), `desktop.py` (Windows app), `gpus.py`, `watchdog.py`.
- `android/` Android client · `packaging/` Windows installer · `tests/`.

## Commands

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest                       # tests
python -m homewatch -c config.yaml     # run (copy config.example.yaml first)
docker compose up -d --build           # or Docker
```

## CI

- `windows.yml` builds the Windows installer (and Android APK) on push and PRs.
- `security.yml` and `gitleaks.yml` run on push, PRs, a schedule and by hand;
  `dependency-review.yml` on PRs.

## Working with the user

- The user works mostly from a phone: short, plain replies and step-by-step
  instructions when they must act.
- Changes have landed through pull requests merged into `main`. Use the
  Co-Authored-By line the session provides.
- Related: their Home Assistant setup (wall-mounted Surface Pro dashboard).
