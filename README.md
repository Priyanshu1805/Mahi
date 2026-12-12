# MAHI AI

MAHI is a zero-budget, local-first personal AI assistant for video production. It runs on
your own Windows PC, talks to a local Ollama model, stores tasks in SQLite, and either
edits user-provided footage or builds a complete reel from a story prompt with FFmpeg.

It is a working command-line tool, not a mockup. It also refuses to pretend: it will not
claim live research, generated footage, audio transcription, or social publishing that did
not actually happen.

- Specification: `MAHI_AI_Zero_Budget_Local_First_Build_Specification.pdf`
- Phase 0 audit: `PROJECT_AUDIT.md`
- Phase gates and evidence: `docs/PHASES.md`
- Security model: `docs/SECURITY.md`

## What works

| Capability | Status | Notes |
|---|---|---|
| `mahi` CLI on PowerShell | Working | `argparse`, no third-party runtime dependency |
| Local model chat | Working | Ollama `/api/chat`, one request at a time |
| Task memory | Working | SQLite: tasks, steps, agent runs, approvals, notes, audit events |
| 20 agent roles | Working | Version-controlled definitions, JSON Schema contracts, sample IO tests |
| Sequential content workflow | Working | 12 steps, persisted handoffs, resume after approval |
| Story-to-reel factory | Working | `mahi factory "story"`: script, up to 20 scenes, assets, kinetic captions, transitions, progress bar, approval |
| Reference reel analysis | Working | `mahi reference analyze ref.mp4` or a URL; MP4 + JSON style profile (shots, pacing, hook, captions, motion, colors, transitions) |
| Stock assets (optional) | Working with free keys | Pexels, Pixabay, Unsplash; local library first, text cards as fallback |
| Local asset library | Working | Drop images/clips in `assets\library`; matched by filename keywords |
| Piper voiceover | Working when installed | Optional; otherwise the reel is silent with burned captions |
| Web dashboard | Working | `mahi dashboard`; local browser UI with a working **+ New Reel** button |
| FFmpeg editing | Working | probe, trim, vertical/square/landscape, merge, audio replace, subtitle burn-in |
| Output validation | Working | ffprobe checks size, duration, streams, dimensions |
| Captions | Working | SRT plus ASS kinetic captions generated from the approved script |
| Quality report | Working | Technical checks plus factual and rights flags |
| Export package | Working | Manual-upload package, approval required, `published: false` |
| Local scheduler | Working | Interval or daily jobs, only while the PC is on |
| Metrics analysis | Working | Summarises numbers you supply; never invents metrics |
| Voice assistant | Working with optional local tools | Wake words “Hey MAHI”, “MAHI”, “FRIDAY”; Vosk + whisper.cpp fallback; always-on runtime with Windows startup |
| Hindi + English voice | Working when Piper models exist | Script-based language selection; separate `en`/`hi` Piper models |
| Local AI images | Optional | ComfyUI or diffusers FLUX/SDXL for scenes with no stock asset |
| Windows automation | Working, allow-listed | Open apps, run allow-listed commands, copy/move/delete with explicit confirmation |
| Browser automation | Optional | Playwright; HTTPS/HTTP only, local screenshots |
| Social publishing | Working with credentials | Direct YouTube resumable upload and Instagram Reels Graph API, plus the existing webhook; approval is always required |
| Live web research | Not implemented | Uses your source notes; ungrounded notes are discarded |
| Icons8 / YouTube Search APIs | Not implemented | They need keys, quotas, or paid access; Pexels, Pixabay, Unsplash, and the local library are the supported free paths |
| Coqui TTS / openWakeWord | Not implemented | Piper TTS and a transcript-based wake-word gate are used instead |

## Requirements

- Windows 10 or 11 (the code is cross-platform, but Windows is the target)
- Python 3.12
- [Ollama for Windows](https://ollama.com/download/windows) with a small model
- [FFmpeg](https://ffmpeg.org/download.html) with `ffmpeg` and `ffprobe` on `PATH`
- No paid APIs, no Docker, no Redis, no PostgreSQL, no cloud account
- Optional: free Pexels/Pixabay/Unsplash API keys for stock footage
- Optional: Piper plus voice models for generated voiceover
- Optional: Vosk or whisper.cpp plus `sounddevice` for speech-to-text and wake words
- Optional: ComfyUI (or diffusers + PyTorch) for local AI images
- Optional: Playwright for browser screenshots/automation

## Install on Windows

No `D:` drive is required. The examples use `C:\Users\<you>\Desktop\Mahi`; any folder
you can write to works. On this machine the intended path is
`C:\Users\Priyanshu\Desktop\Mahi`.

```powershell
cd C:\Users\Priyanshu\Desktop
git clone https://github.com/Priyanshu1805/Mahi.git Mahi
cd Mahi

py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install -e .

# One command installs free voice packages, downloads Vosk/Whisper/Piper models,
# configures config.toml, and uses winget for FFmpeg/Ollama when missing.
mahi setup --yes

mahi doctor
```

`mahi setup --yes` is the only download/install confirmation. It never uses a paid API.
Open the setup wizard at <http://127.0.0.1:8765/setup> after `mahi dashboard` for the same
actions, free API-key entry, readiness checks, and a browser microphone test.

For GitHub-based updates, install from a clone instead of a ZIP and use
`mahi check-update` / `mahi update`. See [INSTALL-GITHUB.md](INSTALL-GITHUB.md).

`mahi doctor` prints one line per check and an actionable hint for anything that is
missing. It exits with `0` only when no required check fails. The only manual Windows
step is allowing microphone access in Settings > Privacy > Microphone.

If you prefer not to install the package, every command also works as
`python -m app ...`, and `run_mahi.bat` wraps that for you.

## First run

```powershell
mahi status
mahi ask "Explain what you can do"

# Story to a complete reel (no footage needed)
mahi factory "30 second reel about the future of AI jobs"

# Put your footage in input\
mahi video probe input\clip.mp4
mahi video vertical input\clip.mp4 --profile vertical_720

# A full workflow. --sources points at a text file with your notes.
mahi task "Create a 30 second reel about grind size" --footage input\clip.mp4 --sources notes.txt

mahi tasks list
mahi task status <TASK_ID>
mahi task approve <TASK_ID>     # exports the package
```

`mahi task` without `--yes` shows the plan and asks for confirmation before running a
model or rendering video.

You can also type a request directly:

```powershell
mahi "create a reel from this folder"
```

If `input\` contains exactly one media file, MAHI uses it and shows that in the plan.
If there is no clip and the request asks for a reel/video, MAHI routes it to the factory.

## Commands

| Command | Purpose |
|---|---|
| `mahi help` | Full help and exit codes |
| `mahi doctor` | Environment and dependency checks |
| `mahi status` | Config, database, model, task counts |
| `mahi ask "..."` | One local model reply |
| `mahi agents list [--group]` | List the 20 roles |
| `mahi agents show A03` | Full contract for one role |
| `mahi factory "story" [--duration S] [--no-voice] [--no-remote]` | Story to a complete reel |
| `mahi task "..." [--footage F] [--sources F] [--url U]` | Create and run the footage workflow |
| `mahi tasks list [--status S] [--limit N]` | Recent tasks |
| `mahi task status <ID>` | Task, steps, approval, events |
| `mahi task approve <ID>` | Approve and export the package |
| `mahi task reject <ID> --note "..."` | Reject and cancel |
| `mahi task cancel <ID>` | Cancel a task |
| `mahi task resume <ID>` | Continue after approval |
| `mahi video probe <FILE>` | Streams, duration, dimensions |
| `mahi video trim <FILE> --start 00:00:05 --end 00:00:20` | Cut to a new file |
| `mahi video vertical <FILE> [--profile NAME]` | 9:16, 16:9, or 1:1 conversion |
| `mahi video merge <F1> <F2> --out out.mp4` | Concatenate matching clips |
| `mahi video burn-subs <VIDEO> <SRT>` | Burn captions into the picture |
| `mahi memory show [--task ID]` | Notes and audit events |
| `mahi logs [--lines N]` | Tail `logs/mahi.log` |
| `mahi schedule add NAME --command "..." --every 60` | Local recurring job |
| `mahi schedule add NAME --command "..." --daily 18:30` | Daily job at local time |
| `mahi schedule list` / `remove NAME` / `run` | Manage and run jobs |
| `mahi export <ID> --video F --caption "..."` | Build a package for an approved task |
| `mahi analytics --metrics metrics.txt` | Summarise metrics you supply |
| `mahi setup [--yes] [--dry-run]` | Install free local dependencies, download/configure models, and run checks |
| `mahi check-update [--json]` | Fetch the configured Git remote and report available updates |
| `mahi update [--yes] [--force] [--no-deps]` | Back up, fast-forward from Git, and upgrade dependencies |
| `mahi model setup [--yes]` / `mahi model list` | Download and configure Vosk, whisper.cpp, and Piper files |
| `mahi voice status` | STT, TTS, microphone, wake-word, and listener readiness |
| `mahi voice setup [--yes] [--test]` | Install voice packages, download EN/HI models, and optionally test the mic |
| `mahi voice test [--seconds 5]` | Full turn: microphone -> Vosk/Whisper -> wake word -> Ollama -> Piper |
| `mahi voice say "..." [--language en|hi]` | Piper voiceover to a WAV file |
| `mahi voice transcribe audio.wav` | Local Vosk or whisper.cpp transcript |
| `mahi voice listen [--turns N] [--continuous] [--keep-audio]` | Record, detect a wake word, return the command; `--continuous` loops until Ctrl+C; audio is deleted after transcription unless `--keep-audio` is set |
| `mahi images status` / `verify` / `generate "prompt"` | Local ComfyUI/diffusers image generation and a small backend test |
| `mahi memory remember "..."` / `recall "..."` / `list` / `forget ID` | Long-term memory |
| `mahi system status` / `open-app` / `run` / `file` | Allow-listed Windows automation |
| `mahi browser status` / `screenshot URL --out F` | Optional Playwright browser control |
| `mahi reference analyze <FILE|URL>` | Analyze a reference reel into `reference_profile.json` |
| `mahi factory "..." --reference ref.mp4` | Use measured pacing, captions, transitions, and progress-bar style |
| `mahi voice runtime [--status] [--install-startup] [--remove-startup]` | Always-on wake-word runtime; auto-registers Windows startup when `runtime_startup = true` |
| `mahi publish <ID> --yes` | Send an approved package to the configured webhook |
| `mahi publish youtube <ID> --authorize` | Local OAuth for YouTube, then upload with `mahi publish youtube <ID> --yes` |
| `mahi publish instagram <ID> --public-url https://...` | Publish an approved Reel through the Instagram Graph API |
| `mahi publish status` | Show YouTube/Instagram configuration and token state |
| `mahi gpu status` / `profile` | NVIDIA detection, NVENC, RTX 3050 profile |
| `mahi assets status` | Provider keys, local library, cache |
| `mahi assets search "query" [--kind video|image] [--local-only]` | Search assets without downloading |
| `mahi assets list` | Files in the local asset library |
| `mahi dashboard [--open] [--port 8765]` | Local browser dashboard with **+ New Reel** |

Exit codes: `0` ok, `1` error, `2` usage, `3` missing dependency, `4` approval required,
`5` path rejected.

Add `--json` to most commands for machine-readable output.

## Story-to-reel factory

`mahi factory` turns one story prompt into a finished vertical reel. It does not need
footage. It runs these steps, one at a time:

| # | Step | What actually happens |
|---|---|---|
| 1 | plan | Saves options, providers, TTS and font limitations |
| 2 | script | A09 writes narration from your story |
| 3 | scenes | A11 splits the script into timed scenes; one scene is split into cards |
| 4 | asset plan | A12 describes the footage or image each scene needs |
| 5 | assets | Local library first, then free stock providers, optional local AI image, then a text card |
| 6 | voiceover | Piper TTS if installed; otherwise silent |
| 7 | captions | SRT/VTT from the script; no audio transcription |
| 8 | render | FFmpeg: image motion, clip trim/loop, cards, concat, voiceover, caption burn |
| 9 | SEO | A17 suggests title, description, hashtags, checklist |
| 10 | quality | ffprobe, audio, captions, card count, rights notice |
| 11 | approval | Pauses; nothing is exported yet |
| 12 | export | Manual-upload package with `attribution.txt` |

```powershell
mahi factory "A poor student learns AI, starts freelancing, and earns money"
mahi factory "30 second reel about espresso grind size" --duration 30
mahi factory "..." --no-voice --no-remote          # fully offline, text cards allowed
mahi task status <TASK_ID>
mahi task approve <TASK_ID>
```

### Assets

1. Put your own images or clips in `assets\library`. MAHI matches keywords from the
   scene description against the filename and folder name. This is the only path that
   works with no internet and no keys.
2. To allow stock assets, get a free key and set it in PowerShell before running:

```powershell
$env:PEXELS_API_KEY = "..."
$env:PIXABAY_API_KEY = "..."
$env:UNSPLASH_API_KEY = "..."
mahi assets status
```

You can also put keys in `config\config.toml` under `[assets]`, but environment variables
are safer. Downloads go to `cache\assets`, are reused across tasks, and are capped by
`max_download_mb` and `downloads_per_task`. Every downloaded asset is listed in
`attribution.txt` with provider, author, page URL, and license.

If no local asset matches and no provider returns a usable file, MAHI renders a text card
with the scene text. It never invents footage.

### Voiceover and voice input

Piper is optional. Install it into the same Python environment that runs MAHI, then
download one or two voice models:

```powershell
python -m pip install piper-tts
mahi voice setup --yes
mahi voice say "Welcome to MAHI" --out output\hello.wav
```

MAHI prefers the installed Piper Python package and uses its `PiperVoice` API directly,
so it does not launch `piper.exe` when the module is available. If the library path
fails, MAHI tries `python -m piper_tts` (or `python -m piper` for older installs),
then `piper.exe` as a last resort. A blocked `piper.exe` (Windows Application Control /
`WinError 4551`) is detected and skipped. Use `mahi voice status --json` to see the
selected `tts.backend` (`piper_tts`, `python -m piper_tts`, or `piper.exe`).

For Hindi and English, set both models in `config/config.toml`:

```toml
[voice.models]
en = "models/piper/en_US-lessac-medium.onnx"
hi = "models/piper/hi_IN-pratham-medium.onnx"
```

MAHI picks the model from Devanagari characters in the script. Without the needed model
it reports the gap instead of speaking the wrong language.

Speech-to-text and text-to-speech are local and optional. The setup command installs
the free packages, downloads pinned Vosk English/Hindi models, the whisper.cpp fallback
and model, and Piper English/Hindi voices, then writes every path into `config.toml`:

```powershell
mahi voice setup --yes
mahi voice status
mahi voice test --seconds 6
```

`mahi voice test` is a real end-to-end check: microphone -> local STT -> wake word ->
local Ollama answer -> Piper WAV. It fails honestly if any stage is missing. The dashboard
setup page has the same browser microphone test. The only manual step is Windows
microphone permission.

Run `mahi doctor` and `mahi voice status` with the same command or the same active
virtual environment. If `python -m app doctor` reports packages missing while `mahi`
works, `python` and `mahi` are using different interpreters. The doctor now prints
`python=...`, `root=...`, and `config=...` so the mismatch is visible.

MAHI also discovers downloaded model folders automatically: Vosk under
`models\vosk-model-*`, whisper.cpp `ggml-*.bin` files, and Piper `.onnx` voices under
`models\piper`. A stale or partial `config.toml` therefore no longer hides models that
were downloaded successfully.

When `voice.runtime_startup = true` (the default), the next MAHI command registers the
Windows login entry automatically. The daemon starts at login with `pythonw -m app voice
runtime --daemon`. `mahi voice runtime --status` detects that daemon from
`data\voice-runtime.json`, so it reports `running: true` even from a new terminal. Set
`runtime_startup = false` to disable automatic startup, or remove an existing entry with
`mahi voice runtime --remove-startup`.

Vosk needs an explicit `--language hi` (or `voice.language = "hi"`) for Hindi because
Vosk models are single-language; whisper.cpp and faster-whisper can auto-detect. MAHI
tries the configured backend first and falls back to the next installed local backend
when it fails.

Wake words are `Hey MAHI`, `MAHI`, and `FRIDAY`. The detector is a transcript gate: it
runs after local STT and strips the wake word before returning the command. It does not
pretend to be an always-on neural wake-word engine. Continuous listening is a loop of
fixed recordings, one at a time, so it fits an 8 GB machine.

### Local AI images

Image generation is disabled by default because it competes with Ollama for VRAM. Enable
ComfyUI (recommended) or diffusers:

```toml
[images]
enabled = true
backend = "comfyui"
model = "sd_xl_base_1.0.safetensors"
comfyui_url = "http://127.0.0.1:8188"
comfyui_workflow = "config/comfyui_workflow.json"
```

```powershell
mahi images status
mahi images verify
mahi images generate "a warm espresso close-up" --out output\shot.png
mahi factory "..." --generate-images
```

The shipped workflow is a normal SDXL ComfyUI API graph with `{{prompt}}`, `{{model}}`,
`{{width}}`, `{{height}}`, `{{steps}}`, and `{{seed}}` placeholders. Set `model` to the
exact checkpoint filename shown in ComfyUI. If the backend is down, the factory keeps its
text card and records the failure in the report.

### Publishing

MAHI supports three paths. All of them require an approved task. YouTube and Instagram
use your own OAuth app credentials; tokens stay in `data/oauth/` and are never uploaded.

#### YouTube

```powershell
mahi publish youtube --authorize
mahi publish youtube <TASK_ID> --yes
```

Create a Google Cloud OAuth **Desktop app** and set `[publishing.youtube]` in
`config/config.toml`, or use `YOUTUBE_CLIENT_ID` / `YOUTUBE_CLIENT_SECRET`. The default
privacy is `private`; change `youtube.privacy` or pass `--privacy unlisted`.

#### Instagram Reels

```powershell
mahi publish instagram --authorize
mahi publish instagram <TASK_ID> --public-url https://example.com/final.mp4 --yes
```

Instagram requires a **public HTTPS URL** for the MP4. Set
`publishing.public_base_url`, or pass `--public-url`. Use a Meta app with
`instagram_content_publish` and an Instagram Business/Creator account linked to a Page.

#### Webhook

If you already run a local automation (n8n, Make, a custom bot), point MAHI at its webhook:

```toml
[publishing]
enabled = true
webhook_url = "http://127.0.0.1:5678/webhook/mahi"
token = ""
```

```powershell
mahi task approve <TASK_ID>
mahi publish <TASK_ID> --yes
mahi schedule add nightly-publish --publish <TASK_ID> --daily 20:00
```

The webhook receives multipart form data: `video` (`final.mp4`), `caption`, `platform`,
and `metadata` JSON. Publishing still requires an approved task. The package metadata is
updated to `published: true` only after a 2xx response.

### Windows automation and browser

Automation is allow-listed and never uses a shell string:

```powershell
mahi system status
mahi system open-app notepad
mahi system run --yes python -c "print('hello')"
mahi system file copy input\a.txt output\a.txt --yes
```

Commands and file mutations require explicit `--yes` (or the interactive prompt). Apps
and programs must be in `[automation]` allow-lists. Browser automation is optional:

```powershell
python -m pip install playwright
python -m playwright install chromium
mahi browser status
mahi browser screenshot https://example.com --out output\page.png
```

Only `http://` and `https://` URLs are accepted. The browser is never used to bypass a
login or a CAPTCHA.

### Dashboard

The dashboard adds voice recording (browser microphone), a setup wizard at `/setup`,
long-term memory, asset search,
a render queue, and a publish button for completed tasks. The `+ New Reel` form includes
an optional local-AI-images checkbox.

```powershell
mahi dashboard --open
```

This starts a local page at `http://127.0.0.1:8765`. The **+ New Reel** button opens a
form; submitting it creates a factory task, shows each step live, and lets you approve or
reject the draft. It is a browser page served by Python, not a separate desktop app.

The server binds to `127.0.0.1` by default and has no login. Do not expose it to a
network you do not trust. `--host 0.0.0.0` is available but not recommended.

### What the factory still does not do

- The factory does not listen for wake words; use `mahi voice listen` separately.
- No generative video. AI scene images are optional through ComfyUI/diffusers; otherwise
  text cards are local graphics, not AI images.
- No live web research. The story prompt is the source.
- No direct social upload. Approval builds a package; an optional webhook can receive it.
- No separate desktop app; the dashboard is a local browser page.

## The 12-step workflow

| # | Step | Role | What actually happens |
|---|---|---|---|
| 1 | plan | orchestrator | Validates the request, resolves footage safely, saves the plan |
| 2 | research | A02 | Uses only your source notes; ungrounded notes are discarded |
| 3 | verify sources | A03 | Classifies claims as supported, unsupported, or uncertain |
| 4 | strategy | A06 | Picks an angle grounded in verified notes |
| 5 | script | A09 | Writes narration and on-screen text |
| 6 | fact check | A10 | Reviews the script claim by claim |
| 7 | storyboard | A11 | Scene list and visual instructions |
| 8 | video edit | A15 | Real FFmpeg trim and/or profile conversion, then ffprobe validation |
| 9 | subtitles | A16 | SRT from the script; no audio transcription |
| 10 | quality check | A18 | ffprobe checks, factual flags, rights notice |
| 11 | approval | A19 | Task pauses; you approve or reject |
| 12 | export | A19 | Package with MP4, captions, metadata, checklist |

Steps run sequentially: one heavy model call at a time, then one render. If no footage is
supplied, steps 8 and 12 are skipped and the report says so.

## Configuration

Edit `config/config.toml`. Every value has a working default.

```toml
[llm]
base_url = "http://127.0.0.1:11434"
model = "qwen2.5:3b"
timeout_seconds = 120
retries = 1
context_length = 4096
max_concurrent_requests = 1

[video]
profile = "vertical_720"      # vertical_720, vertical_1080, landscape_1080, square_1080
render_timeout_seconds = 1800
crf = 23
preset = "veryfast"

[assets]
providers = ["pexels", "pixabay", "unsplash"]
library_dir = "assets/library"
cache_dir = "cache/assets"
max_download_mb = 25
per_page = 5
downloads_per_task = 8
pexels_api_key = ""
pixabay_api_key = ""
unsplash_api_key = ""

[voice]
tts_enabled = true
piper_bin = ""
piper_model = ""

[factory]
duration_seconds = 30
max_scenes = 8

[safety]
require_publish_approval = true
```

`low_memory = true` (the default) caps model output at 384 tokens and context at 4096,
keeps one heavy model/render job active, and uses the 720p profile. Set it to `false` only
if the machine has headroom.

Optional environment overrides: `MAHI_HOME`, `MAHI_CONFIG`, `MAHI_OLLAMA_URL`,
`MAHI_OLLAMA_MODEL`, `MAHI_VIDEO_PROFILE`, `MAHI_LOW_MEMORY`, `MAHI_DEBUG`,
`PEXELS_API_KEY`, `PIXABAY_API_KEY`, `UNSPLASH_API_KEY`, `MAHI_PIPER_BIN`,
`MAHI_PIPER_MODEL`, `MAHI_FONT_FILE`.
See `.env.example`. Never put secrets in a committed `.env`.

## Outputs

```text
output\<TASK_ID>\
  draft.mp4              rendered video
  trimmed.mp4            intermediate trim, if requested
  scenes\scene-01.mp4    one rendered clip per scene (factory)
  voiceover.wav          Piper audio, when generated
  reel-silent.mp4        factory concat before voiceover
  reel-voiced.mp4        factory concat with voiceover
  captions.srt           captions from the script
  attribution.txt        stock-asset credits and licenses (factory)
  qa_report.md           technical and editorial findings
  report.md              full truthful task report
  package\               created after approval
    final.mp4
    caption.txt
    hashtags.txt
    captions.srt
    metadata.json        includes "published": false
    publishing_checklist.md
    qa_report.md
```

Source media in `input\` is never modified or overwritten. Every render writes a new
unique file.

## Project layout

```text
MAHI/
  app/
    cli/            argparse commands
    core/           config, logging, errors, orchestrator
    agents/         registry, schemas, runner
    workflows/      content pipeline and story-to-reel factory
    assets/         providers, local library, ranking, downloads
    factory/        reserved for factory helpers
    llm/            Ollama adapter
    memory/         SQLite migrations and stores
    video/          FFmpeg engine, editor, probe, subtitles, profiles
    voice/          readiness checks and Piper TTS adapter
    ui/             local browser dashboard and HTML
    scheduler/      local SQLite scheduler
    security/       path sandbox, redaction, command confirmation
    integrations/   export package builder
  config/
    config.toml
    agents/A01.json ... A20.json
  assets/library/   your local images and clips
  cache/assets/     downloaded stock assets (git-ignored)
  data/             mahi.db and backups
  input/            your footage and notes
  output/           rendered artifacts
  logs/             mahi.log and FFmpeg failure logs
  tests/            pytest suite
  scripts/          Windows setup helper
  docs/             phases and security notes
```

## Tests

```powershell
python -m pip install pytest
python -m pytest
```

The suite covers configuration, path traversal, redaction, SQLite lifecycle, all 20 agent
contracts, schema validation and retries, the Ollama adapter (real local HTTP server),
FFmpeg renders with real media, the full workflow, the factory pipeline, stock providers
against a real local HTTP server, scene rendering, Piper via a real executable, the
dashboard API and plus-button flow, export approval, the scheduler, voice readiness, and
the CLI as real subprocesses.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Cannot reach Ollama` | Start Ollama, then `mahi doctor` |
| `Model 'x' is not installed` | `ollama pull qwen2.5:3b` |
| `Missing required tool(s): ffmpeg` | `winget install --id Gyan.FFmpeg -e`, reopen PowerShell |
| Model replies slowly | Use a smaller model or lower `context_length` |
| FFmpeg render failed | Open the log path printed in the error (`logs\ffmpeg-*.log`) |
| `outside the allowed MAHI folders` | Move the file into `input\` or add a root in config |
| Task stuck at `waiting_for_approval` | `mahi task approve <ID>` or `reject <ID>` |
| Voice commands missing | Run `mahi voice status`; install Vosk/whisper.cpp, `sounddevice`, and check the microphone |
| No stock assets downloaded | `mahi assets status`; set a free API key or put files in `assets\library` |
| `No matching asset` | Use a more specific scene, add a local file, or accept text cards |
| Reel is silent | Install Piper and set `MAHI_PIPER_BIN` / `MAHI_PIPER_MODEL` |
| Text cards have no text | Set `MAHI_FONT_FILE` to a `.ttf` file, e.g. `C:\Windows\Fonts\arialbd.ttf` |

## Zero-budget honesty

Free software does not mean free compute, disk, or internet. MAHI works without any paid
dependency, but model downloads use hotspot data, rendering uses your CPU/GPU, and
scheduled jobs stop when the PC is off. Optional online features are labelled as such.
