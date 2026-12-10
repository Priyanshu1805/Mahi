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
| Story-to-reel factory | Working | `mahi factory "story"`: script, scenes, assets, captions, render, approval |
| Stock assets (optional) | Working with free keys | Pexels, Pixabay, Unsplash; local library first, text cards as fallback |
| Local asset library | Working | Drop images/clips in `assets\library`; matched by filename keywords |
| Piper voiceover | Working when installed | Optional; otherwise the reel is silent with burned captions |
| Web dashboard | Working | `mahi dashboard`; local browser UI with a working **+ New Reel** button |
| FFmpeg editing | Working | probe, trim, vertical/square/landscape, merge, audio replace, subtitle burn-in |
| Output validation | Working | ffprobe checks size, duration, streams, dimensions |
| Captions | Working | SRT/VTT generated from the approved script |
| Quality report | Working | Technical checks plus factual and rights flags |
| Export package | Working | Manual-upload package, approval required, `published: false` |
| Local scheduler | Working | Interval or daily jobs, only while the PC is on |
| Metrics analysis | Working | Summarises numbers you supply; never invents metrics |
| Voice assistant | Not implemented | Piper TTS exists; wake word and STT do not |
| Social publishing | Not implemented | Manual upload package only |
| Live web research | Not implemented | Uses your source notes; ungrounded notes are discarded |

## Requirements

- Windows 10 or 11 (the code is cross-platform, but Windows is the target)
- Python 3.12
- [Ollama for Windows](https://ollama.com/download/windows) with a small model
- [FFmpeg](https://ffmpeg.org/download.html) with `ffmpeg` and `ffprobe` on `PATH`
- No paid APIs, no Docker, no Redis, no PostgreSQL, no cloud account
- Optional: free Pexels/Pixabay/Unsplash API keys for stock footage
- Optional: Piper plus a voice model for generated voiceover

## Install on Windows

No `D:` drive is required. The examples use `C:\Users\<you>\Desktop\Mahi`; any folder
you can write to works. On this machine the intended path is
`C:\Users\Priyanshu\Desktop\Mahi`.

```powershell
cd C:\Users\Priyanshu\Desktop\Mahi

py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install -e .

# FFmpeg (once), then reopen PowerShell so PATH refreshes
winget install --id Gyan.FFmpeg -e

# Ollama (once), then pull a small model
ollama pull qwen2.5:3b

mahi doctor
```

`mahi doctor` prints one line per check and an actionable hint for anything that is
missing. It exits with `0` only when no required check fails.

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
| `mahi schedule add NAME --command "..." --daily 18:30` | Daily job |
| `mahi schedule list` / `remove NAME` / `run` | Manage and run jobs |
| `mahi export <ID> --video F --caption "..."` | Build a package for an approved task |
| `mahi analytics --metrics metrics.txt` | Summarise metrics you supply |
| `mahi voice status` | Honest voice readiness report |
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
| 5 | assets | Local library first, then free stock providers, then a text card |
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

### Voiceover

Piper is optional. Install it and point MAHI at the binary and model:

```powershell
python -m pip install piper-tts
$env:MAHI_PIPER_BIN = "C:\path\to\piper.exe"
$env:MAHI_PIPER_MODEL = "C:\path\to\en_US-lessac-medium.onnx"
mahi factory "..." --voice
```

Without Piper the reel is silent and the report says so. Captions are always generated
from the script, not from audio.

### Dashboard

```powershell
mahi dashboard --open
```

This starts a local page at `http://127.0.0.1:8765`. The **+ New Reel** button opens a
form; submitting it creates a factory task, shows each step live, and lets you approve or
reject the draft. It is a browser page served by Python, not a separate desktop app.

The server binds to `127.0.0.1` by default and has no login. Do not expose it to a
network you do not trust. `--host 0.0.0.0` is available but not recommended.

### What the factory still does not do

- No wake word, continuous listening, or speech-to-text.
- No generative video or AI image model. Text cards are local graphics, not AI images.
- No live web research. The story prompt is the source.
- No automatic upload. Approval builds a package; you upload it yourself.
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

Steps run sequentially: one model call at a time, then one render. If no footage is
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
keeps one request and one render active, and uses the 720p profile. Set it to `false` only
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
| Voice commands missing | Expected: wake word and STT are not implemented |
| No stock assets downloaded | `mahi assets status`; set a free API key or put files in `assets\library` |
| `No matching asset` | Use a more specific scene, add a local file, or accept text cards |
| Reel is silent | Install Piper and set `MAHI_PIPER_BIN` / `MAHI_PIPER_MODEL` |
| Text cards have no text | Set `MAHI_FONT_FILE` to a `.ttf` file, e.g. `C:\Windows\Fonts\arialbd.ttf` |

## Zero-budget honesty

Free software does not mean free compute, disk, or internet. MAHI works without any paid
dependency, but model downloads use hotspot data, rendering uses your CPU/GPU, and
scheduled jobs stop when the PC is off. Optional online features are labelled as such.
