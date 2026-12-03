# HomeWatch

Self-hosted CCTV for IP cameras with **object detection**, **face recognition**, recorded event clips, a web UI that works on your phone, and **Home Assistant** integration. Everything runs locally on your own machine: no cloud and no subscription.

## Features

- **Any RTSP camera** (Reolink, Hikvision, Dahua, Tapo, Amcrest, …) with auto-reconnect
- **Object detection** (YOLOX) for people, cars, animals and any of the 80 COCO classes, with optional detection zones
- **Face recognition** (YuNet + SFace). You enrol family members, and anyone else is flagged as **unknown**
- **Motion-gated**, so the neural networks only run when something moves. A mini PC or Raspberry Pi 5 can handle several cameras
- **Event clips** with pre-roll and post-roll, saved as H.264 MP4 that plays in any browser. Each event gets a snapshot
- **Searchable history** by camera, object, person, date or "unknown faces only"
- **One-tap enrolment**: name an unknown face from an event and that person is recognised from then on
- **Home Assistant over MQTT** with auto-discovery: motion, person, unknown-face, last-person and last-object sensors, plus a snapshot camera per CCTV camera. Webhooks are also supported
- Login-protected web UI with CSRF protection and automatic retention cleanup

All models come from the [OpenCV model zoo](https://github.com/opencv/opencv_zoo) under the Apache-2.0 licence and are downloaded automatically. No PyTorch is needed.

## Windows app

Download **HomeWatch-Setup-x.y.z.exe** from the [latest release](https://github.com/gruntoneer-maba/HomeWatch/releases/latest) and run it. It installs for your user only, so no administrator rights are needed, and it includes everything: Python, the detection models and ffmpeg.

- On first start HomeWatch shows your sign-in password once and opens `http://127.0.0.1:8080`. Only a hashed copy is stored. If you lose it, use **Reset HomeWatch password** in the Start menu.
- Add your cameras with **HomeWatch settings** in the Start menu, save, then use **Stop HomeWatch** and start **HomeWatch** again.
- It runs in the background, and the installer can start it when you sign in to Windows. Settings, recordings and the log live in `%LOCALAPPDATA%\HomeWatch`. Uninstalling keeps them.
- By default only the PC itself can open HomeWatch. To use it from your phone on the same Wi-Fi, set `web: host: 0.0.0.0` in the settings.

The installer isn't code-signed yet, so Windows SmartScreen may warn about it: choose **More info**, then **Run anyway**.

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
5. **GPU:** set `use_cuda: true` if your OpenCV build has CUDA. Otherwise the CPU is fine for a few cameras.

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
| Larger | The same with an NVIDIA GPU (needs OpenCV built with CUDA; not in the Windows installer) | 16+ |

- Every stream is decoded all the time. Object detection only runs while there's motion, and drops frames rather than falling behind.
- The 3-second pre-roll is kept in RAM, uncompressed: about 20 MB per camera on a sub-stream, about 190 MB at 1080p.
- Clips are only saved for events. Allow roughly 3–5 MB per minute of events on a sub-stream, or 15–20 MB at 1080p, kept for 14 days by default.
- The Live page shows smooth video for up to 4 cameras. With more, the tiles refresh once a second, and clicking a camera opens full live video. At most 8 live videos run at once, shared between everyone watching. Beyond that, a camera page falls back to a picture every second.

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
                                   Flask web UI (live MJPEG, events, faces)
```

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
