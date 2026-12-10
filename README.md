# MAHI AI

MAHI is a zero-budget, local-first personal AI assistant for video production. It runs on
your own Windows PC, talks to a local Ollama model, stores tasks in SQLite, and edits
user-provided footage with FFmpeg.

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
| FFmpeg editing | Working | probe, trim, vertical/square/landscape, merge, audio replace, subtitle burn-in |
| Output validation | Working | ffprobe checks size, duration, streams, dimensions |
| Captions | Working | SRT/VTT generated from the approved script |
| Quality report | Working | Technical checks plus factual and rights flags |
| Export package | Working | Manual-upload package, approval required, `published: false` |
| Local scheduler | Working | Interval or daily jobs, only while the PC is on |
| Metrics analysis | Working | Summarises numbers you supply; never invents metrics |
| Voice | Not implemented | Readiness report only; optional phase 7 |
| Social publishing | Not implemented | Manual upload package only |
| Live web research | Not implemented | Uses your source notes; ungrounded notes are discarded |

## Requirements

- Windows 10 or 11 (the code is cross-platform, but Windows is the target)
- Python 3.12
- [Ollama for Windows](https://ollama.com/download/windows) with a small model
- [FFmpeg](https://ffmpeg.org/download.html) with `ffmpeg` and `ffprobe` on `PATH`
- No paid APIs, no Docker, no Redis, no PostgreSQL, no cloud account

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

## Commands

| Command | Purpose |
|---|---|
| `mahi help` | Full help and exit codes |
| `mahi doctor` | Environment and dependency checks |
| `mahi status` | Config, database, model, task counts |
| `mahi ask "..."` | One local model reply |
| `mahi agents list [--group]` | List the 20 roles |
| `mahi agents show A03` | Full contract for one role |
| `mahi task "..." [--footage F] [--sources F] [--url U]` | Create and run the workflow |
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

Exit codes: `0` ok, `1` error, `2` usage, `3` missing dependency, `4` approval required,
`5` path rejected.

Add `--json` to most commands for machine-readable output.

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

[safety]
require_publish_approval = true
```

`low_memory = true` (the default) caps model output at 384 tokens and context at 4096,
keeps one request and one render active, and uses the 720p profile. Set it to `false` only
if the machine has headroom.

Optional environment overrides: `MAHI_HOME`, `MAHI_CONFIG`, `MAHI_OLLAMA_URL`,
`MAHI_OLLAMA_MODEL`, `MAHI_VIDEO_PROFILE`, `MAHI_LOW_MEMORY`, `MAHI_DEBUG`.
See `.env.example`. Never put secrets in a committed `.env`.

## Outputs

```text
output\<TASK_ID>\
  draft.mp4              rendered video (when footage was supplied)
  trimmed.mp4            intermediate trim, if requested
  captions.srt           captions from the approved script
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
    workflows/      sequential content pipeline
    llm/            Ollama adapter
    memory/         SQLite migrations and stores
    video/          FFmpeg engine, editor, probe, subtitles, profiles
    voice/          readiness checks only
    scheduler/      local SQLite scheduler
    security/       path sandbox, redaction, command confirmation
    integrations/   export package builder
  config/
    config.toml
    agents/A01.json ... A20.json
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
FFmpeg renders with real media, the full workflow, export approval, the scheduler, voice
readiness, and the CLI as real subprocesses.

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
| Voice commands missing | Expected: voice is an optional later phase |

## Zero-budget honesty

Free software does not mean free compute, disk, or internet. MAHI works without any paid
dependency, but model downloads use hotspot data, rendering uses your CPU/GPU, and
scheduled jobs stop when the PC is off. Optional online features are labelled as such.
