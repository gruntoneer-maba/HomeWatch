# HomeWatch

Self-hosted CCTV for IP cameras with **object detection**, **face recognition**, recorded event clips, a web UI that works on your phone, and **Home Assistant** integration. Everything runs locally on your own machine: no cloud and no subscription.

## Features

**In the web page**
- **Dashboard**: cameras online, today's events compared with yesterday, who was recognised, unknown faces waiting for a name, storage use, and an activity chart for the last 24 hours or 7 days
- **Live view wall** with grids of 1, 2, 3, 4, 6, 8, 10, 12, 14 or 16 cameras. You can drag cameras to swap them, double-click one to fill the wall, page or auto-cycle through more cameras than fit, go full screen, and save named views (for example "Outside" or "Night") that work on every device. Grids of up to 4 cameras get smooth live video. Bigger grids get small pictures refreshed up to 4 times a second.
- **Timeline**: one row per camera across the day, with events coloured by what was seen (people, vehicles, animals, unknown faces). Zoom from 24 hours to 1 hour, drag along the day, hover to preview, click to play, and step through events with the arrow keys
- **Events**: grouped by day and filtered by camera, object, person, date, unknown faces or starred. Events have previous/next buttons and a download button, and you can delete many at once. **Starred events are never deleted automatically.**
- **Settings for everything**, with no file editing: cameras (with a connection test and a **detection zone you draw on the camera's picture**), detection and face-matching strictness, recording length, how long recordings are kept and a **space limit**, **data and recordings folders** (recordings can go on a bigger drive, with your existing files moved for you), Home Assistant and webhooks, username and password, and access from your phone
- **Face gallery**: every face the cameras don't recognise is collected automatically, with look-alike faces grouped and a hint when one resembles someone you know. Tick the ones of a person and add them to known people in one go, and their past events get the name too
- **Add camera for recorders (NVR/DVR)**: check all of a recorder's channels (up to 64, sub-stream, main stream or both) on Dahua/Amcrest/Lorex, Hikvision/Annke, Reolink and Uniview, then add the ticked channels at once. A **default camera login** (Settings > Cameras) is used whenever the login boxes are left empty, and its password never leaves the computer
- **Email alerts** with the event picture: ready-made settings for Gmail, Outlook.com, Microsoft 365, Yahoo, iCloud, Zoho, SendGrid, Mailgun, Brevo and Amazon SES (or any SMTP server). Choose unknown people, people you know, or any detection, with a cooldown per camera, a "see the event" link and a test button
- **System page**: health of each camera, processor and memory use, a recent log, a password-free settings backup, and a **Restart** button
- Pop-up alerts on any page when something is seen, dark and light themes, and a layout that works on a phone

**Underneath**
- **Any RTSP camera** (Reolink, Hikvision, Dahua, Tapo, Amcrest, …) with auto-reconnect
- **Object detection** (YOLOX) for people, cars, animals and any of the 80 COCO classes, with optional detection zones
- **Face recognition** (YuNet + SFace). You enrol family members, and anyone else is flagged as **unknown**
- **Motion-gated**, so the neural networks only run when something moves. A mini PC or Raspberry Pi 5 can handle several cameras
- **Event clips** with pre-roll and post-roll, saved as H.264 MP4 that plays in any browser. Each event gets a snapshot
- **Searchable history** by camera, object, person, date or "unknown faces only"
- **One-tap enrolment**: name an unknown face from an event and that person is recognised from then on
- **Home Assistant over MQTT** with auto-discovery: motion, person, unknown-face, last-person and last-object sensors, plus a snapshot camera per CCTV camera. Webhooks are also supported
- **Graphics-card acceleration**: object detection can run on the GPU through ONNX Runtime. That means DirectML on Windows (any DirectX 12 card from NVIDIA, AMD or Intel, no CUDA install needed) or CUDA on Linux, and it falls back to the processor by itself
- **Video on the graphics card**: camera streams are decoded on the card (D3D11VA/DXVA on Windows) and clips are compressed by its own encoder (NVIDIA NVENC, AMD AMF, Intel Quick Sync or Windows Media Foundation, found automatically). Anything the card can't do drops back to the processor, and live pictures are only drawn while someone is watching
- Login-protected web UI with CSRF protection, automatic retention cleanup and a storage limit

All models come from the [OpenCV model zoo](https://github.com/opencv/opencv_zoo) under the Apache-2.0 licence and are downloaded automatically. No PyTorch is needed.

## Windows app

Download **HomeWatch-Setup-x.y.z.exe** from the [latest release](https://github.com/gruntoneer-maba/HomeWatch/releases/latest) and run it. It installs for your user only, so no administrator rights are needed, and it includes everything: Python, the detection models and ffmpeg.

- On first start HomeWatch shows your sign-in password once and opens `http://127.0.0.1:8080`. Only a hashed copy is stored. If you lose it, use **Reset HomeWatch password** in the Start menu.
- Uninstalling asks whether to keep your settings, and lists your data and recordings folders with their sizes before asking whether to delete them. A silent uninstall removes the settings and keeps the recordings.
- Add cameras with **Add camera** in the web page, which finds them on your network. Everything else is under **Settings**, and changes apply straight away. Folder, port and graphics-card changes take effect after **Settings > System > Restart HomeWatch**.
- It runs in the background, and the installer can start it when you sign in to Windows. Settings, recordings and the log live in `%LOCALAPPDATA%\HomeWatch`. Uninstalling keeps them.
- By default only the PC itself can open HomeWatch. To use it from your phone on the same Wi-Fi, choose **Settings > Sign-in & access > Phones and computers on my home network**, then restart HomeWatch.
- With a graphics card, leave **Settings > Detection > Processor** on *Automatic*. HomeWatch uses the card through DirectML, and the Detection page shows what it's running on.

The installer isn't code-signed yet, so Windows SmartScreen may warn about it: choose **More info**, then **Run anyway**.

## Android app

Each release also has **HomeWatch-Android-x.y.z.N.apk**, a native app for Android 8 and newer:

- **Live**: every camera in a grid of 1, 2 or 3 columns. Tap one for full screen, and pinch to zoom.
- **Events**: filter by people, unknown faces or starred. Each event plays its clip, can be starred or deleted, and shows any unknown faces.
- **Alerts**: notifications with a picture. You choose unknown faces only, any person, or everything.

To set it up:

1. On the HomeWatch computer, open **Settings > Sign-in & access**. Choose *Phones and computers on my home network* and restart HomeWatch.
2. To watch away from home, install [Tailscale](https://tailscale.com) on the computer and on the phone, signed in to the same account. Nothing is opened to the internet.
3. Install the APK on the phone and sign in. Use the address listed under **Phones** on that page, with your HomeWatch username and password.

Each phone gets its own key. You can remove a phone on the same page, and changing the HomeWatch password signs every phone out.

The APK is signed with a key kept in this repository, so new versions install over old ones. That is fine for your own phones. Before giving the app to anyone else, build it with your own key (the `HW_KEYSTORE_*` variables in `android/app/build.gradle.kts`).

## Quick start (Docker, recommended)

```bash
git clone <this repo> homewatch && cd homewatch
cp config.example.yaml config.yaml     # add your cameras
cp .env.example .env                   # set passwords
docker compose up -d --build
```

Then open `http://<server-ip>:8080`.

## Quick start (Python)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
sudo apt install ffmpeg               # needed for browser-playable clips
cp config.example.yaml config.yaml
export HOMEWATCH_PASSWORD='something-long'
python -m homewatch -c config.yaml
```

## Setup tips

1. **Use the camera's sub-stream** (for example 640×360). Detection works just as well on it and uses a fraction of the CPU.
2. **Enrol faces.** Go to **Faces** and upload 3–5 clear photos per person. You can also name unknown faces straight from an event. More samples taken in different light improve accuracy.
3. **Tune recognition.** If strangers get labelled as family, raise `face_match_threshold` (for example to 0.45). If family shows up as "unknown", add more photos.
4. **Draw a zone** to ignore the pavement or road: `zone: [[x,y], ...]` in fractions of the frame. An object counts when its *feet* are inside the zone.
5. **GPU:** under **Settings > Detection**, pick the processor. *Automatic* uses DirectML on Windows (any DirectX 12 graphics card) or CUDA on Linux if `onnxruntime-gpu` is installed (`detection: device: auto | directml | cuda | cpu` in the file). Small cards such as a Quadro P400 or GT 1030 still take much of the work off the processor.
6. **Recordings on another drive:** set **Settings > Recording & storage > Recordings folder** (for example `D:\HomeWatch`), keep *Move existing recordings* ticked, and restart. A **space limit** deletes the oldest unstarred clips first when the folder gets full.

## Finding and adding cameras

Open **Add camera** in the web page:

1. **Find cameras** asks ONVIF cameras on your network to announce themselves (WS-Discovery). With **Also scan** ticked, it also scans your home subnet (for example `192.168.1.0/24`) for devices with an RTSP port (554, 8554 or 10554) open.
2. Type the camera's own username and password and choose **Find video address**. For ONVIF cameras HomeWatch asks the camera for its exact stream addresses. For other cameras it tries the usual addresses for Hikvision, Dahua/Amcrest, Reolink, Tapo, Uniview, Axis, Foscam, Hanwha and generic models.
3. **Test** shows a picture from the stream, and **Add camera** saves it to your settings and starts it straight away, with no restart needed.

Limits, so this can't be misused:
- It only contacts private home-network addresses, and scans at most 1,024 addresses (a /22).
- It never tries default or guessed passwords, only the login you type, and it stops as soon as the camera rejects that login.
- Only one scan runs at a time, and only for someone signed in to HomeWatch.

Some cameras need ONVIF or RTSP switched on in their own app first. Reolink and Tapo cameras, for example, often have it off by default.

## How many cameras?

There's no fixed limit. What matters is the CPU and RAM, and above all the stream resolution, so use each camera's **sub-stream** (640×360 to 720p).

| | Example hardware | Cameras (sub-streams, rough guide) |
|---|---|---|
| Minimum | Raspberry Pi 5 (8 GB), Docker | 2–3 |
| Entry | Intel N100 mini PC, 8 GB RAM | 4–6 |
| Recommended | Intel Core i5 (8th gen+) or Ryzen 5, 16 GB RAM, SSD | 8–12 |
| Larger | The same with a graphics card (DirectML on Windows, CUDA on Linux) | 16+ |

- Every stream is decoded all the time. Object detection only runs while there's motion, and drops frames rather than falling behind.
- The 3-second pre-roll is kept in RAM, uncompressed: about 20 MB per camera on a sub-stream, about 190 MB at 1080p.
- Clips are only saved for events. Allow roughly 3–5 MB per minute of events on a sub-stream, or 15–20 MB at 1080p, kept for 14 days by default.
- The Live view wall shows smooth video for grids of up to 4 cameras. Bigger grids show small pictures sized to each tile and refreshed 1 to 4 times a second (**Settings > General**). Double-clicking a tile switches it to full live video. At most 8 live videos run at once, shared between everyone watching. Beyond that, a tile falls back to refreshed pictures.

## Home Assistant

Enable `mqtt:` in the config and point it at your Mosquitto broker (the Mosquitto add-on works). Each camera appears as a device with these entities:

| Entity | Meaning |
|---|---|
| `binary_sensor.homewatch_<cam>_motion` | Motion in view |
| `binary_sensor.homewatch_<cam>_person` | Person detected |
| `binary_sensor.homewatch_<cam>_unknown_face` | Unrecognised face during the current event |
| `sensor.homewatch_<cam>_last_person` | Name of the last recognised person |
| `sensor.homewatch_<cam>_last_object` | Last detected object type |
| `camera.homewatch_<cam>_snapshot` | Latest event snapshot |

Full event JSON (`event_start`, `known_person`, `unknown_face`, `event_end`) is published to `homewatch/<cam>/event`.

**Example automation:** send a phone alert with a picture when an unknown face is seen.

```yaml
automation:
  - alias: Unknown person at the front door
    trigger:
      - platform: state
        entity_id: binary_sensor.homewatch_front_door_unknown_face
        to: "on"
    action:
      - service: notify.mobile_app_your_phone
        data:
          message: "Unknown person at the front door"
          data:
            entity_id: camera.homewatch_front_door_snapshot
```

## Architecture

```
RTSP reader thread ─► motion gate ─► YOLOX objects ─► (person?) YuNet faces ─► SFace match
        │                                   │                                    │
   pre-roll buffer ──────────────► event (SQLite) ◄──────────── known / unknown ─┘
        │                                   │
   H.264 clip (ffmpeg)               Notifier ─► MQTT / webhook ─► Home Assistant
                                            │
                       Flask web UI (dashboard, live wall, timeline, events, faces, settings)
```

## Settings file

The web Settings pages write `config.yaml` for you. If you write the file by hand, the first save from the web page keeps your hand-written copy as `config.yaml.bak`. Values you set with `${ENVIRONMENT_VARIABLES}` stay as variables and are never written out as secrets. Camera and MQTT passwords are never sent back to the browser.

## Development

```bash
pip install -r requirements-dev.txt
pytest
```

The tests use fake detectors, so they don't need the models.

## Privacy and the law

Face recognition is biometric processing. In Ireland and across the EU, a camera that only covers your own property generally falls under GDPR's household exemption. If a camera captures a public footpath, a road or a neighbour's property, data-protection obligations can apply. Angle cameras or use `zone:` to keep public areas out, put up signage, and see the [Data Protection Commission's guidance on domestic CCTV](https://www.dataprotection.ie). Only enrol people who have agreed to it.

## Opening HomeWatch from your phone safely

HomeWatch serves plain HTTP. That's fine on the PC itself (`127.0.0.1`), but with `web: host: 0.0.0.0` your password and camera video cross your Wi-Fi unencrypted. Pick one of these:

- **VPN (recommended, also works away from home).** Install [Tailscale](https://tailscale.com) or WireGuard on the HomeWatch machine and on your phone, then open `http://<the machine's VPN address>:8080`. The VPN encrypts everything, and nothing is exposed to the internet.
- **HTTPS reverse proxy on your network.** Put [Caddy](https://caddyserver.com) in front of HomeWatch, for example with a `Caddyfile` of `homewatch.lan { tls internal; reverse_proxy 127.0.0.1:8080 }`, and keep HomeWatch itself on `127.0.0.1`. Install Caddy's local certificate on your phone once. If you use Home Assistant, its own reverse proxy or add-ons can do the same job.

Don't forward HomeWatch's port on your router.

Built-in protections: after 5 wrong passwords from one address, sign-in is locked for 30 seconds, and the lock doubles with each further miss up to 15 minutes. Changing or resetting the password signs out every existing session. Behind a reverse proxy all requests come from the proxy's address, so a lockout applies to everyone for that time.

## Security and disclaimer

HomeWatch is provided **as is**, without warranty of any kind, under the [MIT licence](LICENSE). Use it at your own risk.

Camera feeds and face data are sensitive. Don't expose HomeWatch directly to the internet: reach it from outside through a VPN such as WireGuard or Tailscale instead of forwarding a port, use a long password, and keep everything updated. To report a security problem, see [SECURITY.md](SECURITY.md).
