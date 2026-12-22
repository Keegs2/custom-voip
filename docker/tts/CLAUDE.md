# tts — internal text-to-speech sidecar (Visual IVR)

A small Piper text-to-speech server that turns IVR prompt text into a WAV for the API. It is never on the call path.

State: built 2026-10-25 with Visual IVR. Contract: `docs/IVR_INTERFACES.md` §8.1. Plan: `docs/IVR_PRODUCT_PLAN.md` §5.4.

## Start here

**What it does**

- Renders prompt text to WAV when a customer creates or previews an IVR prompt.
- Its only client is the API (`docker/api/src/services/ivr/tts.py`, `IVR_TTS_URL=http://tts:5000`).
- The API resamples the result to 8 kHz PCM16 and stores it in `ivr_prompt_audio`. FreeSWITCH plays that stored audio from its zone replica and local cache.
- Three baked-in voices, all public domain. Nothing is downloaded at run time.
- CPU only. No published port, no auth: it is reachable only on the compose network.

**Key files**

| Path | Purpose |
|---|---|
| `docker/tts/server.py` | The HTTP server (stdlib `ThreadingHTTPServer`) and the Piper calls |
| `docker/tts/voices.json` | The voice manifest: ids, labels, licences, pinned source revision, sha256 of every file |
| `docker/tts/fetch_voices.py` | Build step: downloads each voice file and verifies its sha256 |
| `docker/tts/Dockerfile` | `python:3.12-slim-bookworm`, `piper-tts` pinned by `PIPER_VERSION`, runs as user `tts` (uid 1001) |
| `docker/tts/.dockerignore` | Allows only the four files above into the build context |
| `docker-compose.services.yml` (service `tts`) | Production: services VM only, `services-network` |
| `docker-compose.yml` (service `tts`) | Local dev, `voip-network` |
| `docker/api/src/services/ivr/tts.py` | The client, and the render cache |

**Commands**

```bash
# Local build and run (needs network at build time to fetch voices)
docker compose up -d --build tts
docker compose exec tts python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:5000/health').read())"

# Production, run by the owner on the services VM after git pull
sudo docker compose -f docker-compose.services.yml up -d --no-deps --build tts
```

There is no test file for this directory. The API tests replace the sidecar with a monkeypatch (`fake_tts` in `tests/test_ivr_api.py`).

**Rules**

- **Only use a voice whose licence allows commercial use and that is not fine-tuned from a restricted base.** See [Voices](#voices) for what is excluded and why.
- **Every voice file is pinned by sha256.** A mismatch must fail the build. Never add a run-time download.
- **Never publish the port or add it to another network.** The server has no auth.
- **Never log prompt text.** The server logs the text length and a prefix of the output hash only.
- **Never put it on the call path.** A call must work with this container down.
- **Flag it before the image is ever shipped to a third party.** The engine is GPL-3.0-or-later (see [Licences](#licences)).

**Read next**

- Changing or adding a voice → [Add or change a voice](#add-or-change-a-voice)
- How the API caches renders and what happens when this is down → `docker/api/CLAUDE.md` (`IVR_TTS_URL`) and `docker/api/src/services/ivr/tts.py`
- The prompt audio format and storage → `docs/IVR_INTERFACES.md`
- The IVR call path that plays the audio → `docker/freeswitch/scripts/CLAUDE.md`

## HTTP API

Port 5000 (`TTS_PORT`). JSON bodies. Every response carries `Cache-Control: no-store`.

| Endpoint | Request | Response |
|---|---|---|
| `POST /synthesize` | `{"text": str, "voice": "<id>"}`. Body at most 16 KB | `200 audio/wav` at the voice's native rate (22.05 kHz, mono, 16-bit) |
| `GET /voices` | | `200 [{id, label, gender, license, version}]` |
| `GET /health` | | `200 {"status": "ok", "voices": n}`; `503 {"status": "loading"}` before the voices are loaded |

`POST /synthesize` errors:

| Status | When |
|---|---|
| `400` | Missing or oversized body, invalid JSON, text empty or longer than 1000 characters or containing control characters, unknown voice |
| `503 busy` | No render slot became free within `TTS_QUEUE_WAIT_S`. The API can retry |
| `503 synthesis failed` | Piper raised |

`version` in `/voices` is `piper-tts==<version>/<first 16 hex of the model sha256>`. The API uses it as part of its render-cache key and strips it before customers see the voice list.

## Environment

| Variable | Default | Range | Set in compose |
|---|---|---|---|
| `TTS_CONCURRENCY` | `2` | 1–8 | `docker-compose.services.yml` only |
| `TTS_QUEUE_WAIT_S` | `10` | 1–60 | No |
| `TTS_PORT` | `5000` | | No |
| `TTS_VOICE_DIR` | `/voices` | | No |
| `TTS_MANIFEST` | `/app/voices.json` | | No |

Piper serialises its phonemizer internally, so raising `TTS_CONCURRENCY` gives less than linear gain.

Compose limits: 1 CPU and 1 GB in both files. Production also reserves 256 MB.

## Voices

| Id | Label | Source data |
|---|---|---|
| `en_US-ljspeech-medium` | Linda (US English, female) | LJ Speech |
| `en_US-kristin-medium` | Kristin (US English, female) | LibriVox recordings |
| `en_US-norman-medium` | Norman (US English, male) | LibriVox recordings |

- All three are public domain and trained from scratch on public-domain recordings. The licence of each was checked on 2026-10-25 against the model card at the pinned revision and the author's page (recorded in `voices.json`).
- Downloaded at build time from the `rhasspy/piper-voices` repository on Hugging Face, at the `revision` in `voices.json`.
- **Deliberately not used:**
  - Voices fine-tuned from `lessac`: research-only licence.
  - Voices trained on CC BY-NC or BY-NC-SA data: `ryan`, `hfc_*`, `l2arctic`, and `kathleen` (derived from `ryan`).

## Licences

- `piper-tts` is GPL-3.0-or-later and bundles espeak-ng (GPL-3.0).
- It runs unmodified as an internal network service and is not distributed. GPL (unlike AGPL) places no obligation on that use.
- If the image is ever given to a third party, that changes. Raise it first.

## Determinism and the render cache

- Piper's model samples noise. Two renders of the same text differ by a few samples, so output is not bit-reproducible.
- The API's render cache is what makes repeated text reuse one audio row: key `sha256("<version>|<voice>|<text>")` → the stored audio's sha. It lives in Redis (`ivr:tts:<key>`, 30 days) and a small in-process cache.
- On a cache miss the same text produces a new, slightly different audio row.
- The API caches the voice list for 5 minutes.

## Add or change a voice

1. Pick a model whose model card states a dataset licence that allows commercial use, and that is not fine-tuned from a restricted base.
2. Add it to `voices.json`: `id`, `label`, `gender`, `license`, `path`, `onnx_sha256` (the Hugging Face LFS oid of the `.onnx`), `json_sha256` (sha256 of the `.onnx.json`).
3. If you move to a newer upstream revision, update `revision` and re-verify the hashes of every voice.
4. Rebuild the image. `fetch_voices.py` fails the build on any mismatch.
5. Changing a model changes its `version`, so new renders get new cache keys. Existing prompts keep their stored audio.

Upgrading the engine: bump `PIPER_VERSION` in the Dockerfile and rebuild. That also changes every voice's `version`.

## History

- 2026-10-25: built with Visual IVR; voice licences checked the same day.
- 2026-12-22: guide restructured; endpoint, environment and compose details verified against `server.py` and the compose files.
