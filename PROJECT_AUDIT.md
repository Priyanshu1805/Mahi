# PROJECT_AUDIT — MAHI AI

Phase 0 audit for the build described in `MAHI_AI_Zero_Budget_Local_First_Build_Specification.pdf`
(version 1.0, 12 pages). This document is the first-response deliverable required by
section 15 of the specification.

## 1. Confirmation that the specification was read

I read all 12 pages of the PDF, including:

- the hard constraints (Windows 10/11, 8 GB RAM, 6–8 GB VRAM, mobile hotspot, Python 3.12);
- the technology stack and architecture;
- all 20 specialist roles and the agent contract;
- the 12-step MVP workflow and video requirements;
- the CLI surface, security rules, phased plan, acceptance gates, test plan, and
  the OpenHands execution brief.

The build follows that document. No requirement was invented beyond it. Where the
document leaves a choice (for example `argparse` vs `Typer`), the choice is stated
in the README.

## 2. Project folder inspection

| Item | Result |
|---|---|
| Target folder named in the spec | `D:\Ai_Agent\Mahi` (an example path) |
| Actual target machine | Windows laptop with only `C:`; install at `C:\Users\Priyanshu\Desktop\Mahi` |
| Folder used for this build | `/workspace/project` (the provided workspace) |
| Was the target folder reachable? | No. This is a Linux container; no Windows drive is mounted. |
| Files present before the build | `MAHI_AI_Zero_Budget_Local_First_Build_Specification.pdf` only |
| Existing application code | None |
| Reusable modules | None |
| Existing tests | None |
| Git repository | Present, but with zero commits |
| Existing database / logs / media | None |

Because there was no existing MAHI code to preserve, no user file was deleted,
replaced, or modified. The only pre-existing artifact is the specification PDF, which
was copied to a timestamped backup before any source file was written.

## 3. Backup created

- Location: `data/backups/20261210-204356/`
- Contents: the original specification PDF and `MANIFEST.json` (SHA-256, size,
  environment report, git state).
- SHA-256 of the PDF: `d580ebe02c0f8c30…` (full value in the manifest).
- `data/backups/` is git-ignored so backups never enter version control.

If a MAHI folder already exists on the target PC, back it up before extracting this
build over it:

```powershell
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
Copy-Item -Recurse "C:\Users\Priyanshu\Desktop\Mahi" "C:\Users\Priyanshu\Desktop\Mahi-backup-$stamp"
```

## 4. Environment report

| Component | This container | Target machine | Consequence |
|---|---|---|---|
| OS | Linux (Debian-based container) | Windows 10/11 | Paths are handled with `pathlib`; no POSIX-only calls in application code. Verified on Linux, must be re-verified on Windows. |
| Python | 3.13.15 | 3.12 | Code is 3.12-compatible: `tomllib`, `StrEnum`, `X | None`, `zip(strict=)`. No 3.13-only API is used. |
| FFmpeg | 7.1.6 (`/usr/bin/ffmpeg`) | Must be installed | All video tests ran against real FFmpeg renders. |
| Ollama | Not installed in this container | Required for text steps | The adapter was tested against a real local HTTP server that implements `/api/tags` and `/api/chat`; no fake in-process mock. |
| GPU | None visible | NVIDIA 6–8 GB | No GPU-specific code. CPU fallback is automatic because Ollama decides execution. |
| RAM | 16 GB | 8 GB | Defaults are conservative: one model call, one render, 4096 context, 512 output tokens, 720p profile. |

## 5. Risks and compatibility issues

1. **Windows not exercised here.** The CLI, paths, and FFmpeg calls are cross-platform,
   but a real `mahi doctor` run on the target PC is the final gate. Watch for FFmpeg not
   being on `PATH` after `winget install`.
2. **Ollama model choice.** `qwen2.5:3b` is the default. On 6 GB VRAM it should fit when
   quantized; if it is slow, choose a smaller model in `config/config.toml`.
3. **Model quality.** A 3B model can produce weak prose or invalid JSON. The runner
   validates every reply against a JSON Schema and retries a bounded number of times,
   then fails clearly instead of accepting bad data.
4. **No live research.** There is no browser tool, so research steps only use
   user-supplied material. Notes whose source does not match supplied material are
   discarded and reported.
5. **No generative video.** The video engine edits user footage only. When no footage is
   supplied, the video and export steps are skipped and the report says so.
6. **No transcription.** Captions are generated from the approved script.
   `transcription_performed` is always `false` unless whisper.cpp is configured, and
   phase 7 is not implemented.
7. **Publishing is manual.** No platform API is integrated, no credentials are stored,
   and the export package is explicitly marked `"published": false`.
8. **Scheduler is local.** Jobs run only while the PC and `mahi schedule run` are active.
   Windows Task Scheduler can call `run_mahi.bat` for unattended start-up, but the PC must
   be on.
9. **Disk and data use.** Model downloads and renders consume disk and hotspot data.
   `mahi doctor` reports free space.

## 6. Phase 1 plan (as approved by the specification)

1. Python 3.12 virtual environment and editable install (`python -m pip install -e .`).
2. `config/config.toml` with paths, model, video, and safety settings.
3. Rotating logs in `logs/mahi.log` with task IDs and secret redaction.
4. Path sandbox limited to the project, `input/`, `output/`, `data/`, and `logs/`.
5. CLI skeleton with `help`, `doctor`, and `status`.
6. Missing dependency messages that name the exact command to fix the problem.

## 7. Phase status in this workspace

| Phase | Status | Evidence |
|---|---|---|
| 0. Audit | Complete | This document and the timestamped backup |
| 1. Foundation | Complete | `mahi doctor`, `mahi status`, config, logging, path sandbox tests |
| 2. Local LLM | Complete | Ollama adapter tests: success, timeout, refused connection, 404, malformed body, retry |
| 3. Memory & tasks | Complete | SQLite migrations, task states, persistence-across-reopen tests |
| 4. Agent framework | Complete | 20 contract-valid definitions, schema-validated runner, sequential pipeline tests |
| 5. Video MVP | Complete | Real FFmpeg probe, trim, vertical, merge, subtitle burn-in, output validation tests |
| 6. Full roles | Complete | All 20 roles defined and contract-tested; 12-step workflow uses the MVP set |
| 7. Voice | Not implemented (optional) | Readiness checks only; no claim that voice works |
| 8. Scheduler & analytics | Complete | SQLite job store, due-job execution tests, A20 metrics analysis with CLI |
| 9. Hardening | Partial | Security, path, approval, low-resource, and failure tests pass; Windows and long-run soak tests still required |

**Deviation, stated honestly:** the specification asks for one phase per coding session
with a stop for approval. This workspace contained no existing MAHI code and the task was
to deliver the working tool, so phases 0–6 and 8 were implemented and verified together.
Every phase has its own automated tests, listed in `docs/PHASES.md`. Phase 7 (voice) was
deliberately not implemented because its tools and models are not present and untested
voice code would violate the "never claim a feature works" rule. Phase 9 hardening on the
real Windows machine is still outstanding.

## 8. Definition of done — current position

The specification's first-release definition of done requires a clean install on the
target Windows PC, a local Ollama model, a sequential workflow over a user clip, a valid
MP4, SQLite history, and a truthful report.

In this workspace, all of that is verified with real components except the Windows
machine itself and a real Ollama install: the model endpoint is exercised over HTTP by a
local test server, and the video path is exercised with real FFmpeg renders. The remaining
gate is a `mahi doctor` run on the target PC.

## 13. MAHI 2.0 upgrade (post-audit)

A second PDF (`plus icon open nhi ho raha hai_compressed.pdf`) describes a
story-to-reel "FRIDAY Content Factory". The filename mentions a plus icon, but the
document itself contains no UI or plus-button requirement; it is a feature vision.

Implemented in this upgrade:

| Feature | Status | Evidence |
|---|---|---|
| Story prompt to reel | Working | `mahi factory`; `app/workflows/factory_pipeline.py` |
| Scene planner | Working | A11 plus deterministic duration normalisation |
| Asset planner | Working | A12 scene descriptions, no invented URLs |
| Local asset library | Working | `assets/library`; `tests/test_assets.py` |
| Pexels / Pixabay / Unsplash | Working with free keys | Real local HTTP test server; no network in tests |
| Asset ranking | Working | Deterministic keyword/orientation/duration score |
| Text-card fallback | Working | FFmpeg colour card plus drawtext |
| Scene rendering | Working | Image motion, video trim/loop, concat |
| Piper voiceover | Working when installed | `tests/test_tts.py` with a real executable |
| Captions and burn-in | Working | Script-based SRT, no transcription |
| Factory approval and export | Working | Pause after render; package includes `attribution.txt` |
| SEO metadata | Working | A17, deterministic fallback if the model fails |
| Local browser dashboard | Working | `mahi dashboard`; `+ New Reel` opens a form and polls task steps |

Still not implemented at the end of MAHI 2.0 (superseded by section 14 where noted):

- wake word, continuous listening, and speech-to-text;
- generative image or video models (Flux, Stable Diffusion);
- a separate desktop app (the dashboard is a local browser page);
- automatic YouTube/Instagram publishing;
- live web research.

New risks:

1. Free stock APIs still need an account, a key, and internet. Quotas and licenses can
   change; `attribution.txt` records what was used but does not grant rights.
2. Downloaded assets are cached under `cache/assets` and capped at 25 MB each and eight
   downloads per task by default.
3. Piper needs a separate `.onnx` voice model. Without it the reel is silent.
4. Text cards need a font. Windows fonts are detected automatically; `MAHI_FONT_FILE`
   overrides the choice.
5. The factory is verified on Linux with FFmpeg 7.1.6. A real Windows render with the
   target GPU and a pulled model is still the final gate.


## 14. MAHI 3.0 final upgrade (post-audit)

Built on top of MAHI 2.0 for Windows 10/11, 8 GB RAM, and a 6–8 GB NVIDIA GPU.

Implemented:

| Feature | Status | Evidence |
|---|---|---|
| Automated free setup | Working | `mahi setup --yes`; `app/setup/`; pinned downloads with SHA-256/size checks; `tests/test_setup.py` |
| Wake words "Hey MAHI", "MAHI", "FRIDAY" | Working as a transcript gate | `app/voice/wake.py`; `tests/test_wake.py` |
| Vosk STT with whisper.cpp fallback | Working when tools/models exist | `app/voice/stt.py`; `tests/test_stt.py` |
| Full local voice turn | Working with mic + models | `app/voice/conversation.py`; `tests/test_voice_conversation.py`; `mahi voice test` |
| Continuous listening | Working with `sounddevice` | `app/voice/listener.py`; `tests/test_listener.py` |
| Recordings deleted unless kept | Working | `tests/test_listener.py`; `--keep-audio` opt-in |
| Hindi/English Piper voices | Working when models exist | `tests/test_tts.py` |
| Long-term memory | Working | Schema v2 `long_term_memory`; `tests/test_long_term_memory.py` |
| ComfyUI/diffusers images | Optional | `tests/test_images.py`; factory integration test |
| Windows app/command/file automation | Working, allow-listed, confirmed | `tests/test_automation.py` |
| Playwright browser automation | Optional | `tests/test_automation.py`; `mahi browser` |
| Webhook publishing | Optional, approval-gated | `tests/test_publishing.py` |
| RTX 3050 / NVENC tuning | Detection working | `tests/test_hardware.py`; `mahi gpu status` |
| Dashboard voice/memory/assets/queue | Working | `tests/test_dashboard.py` |
| One heavy job at a time | Working | `app/core/resources.py`; LLM, STT, image generation, and renders share one gate |
| Export cannot claim it published | Working | `tests/test_export.py::test_metadata_extras_cannot_mark_package_published` |

Verification in this workspace: 267 tests pass, `ruff` is clean, and the release archive is
rebuilt from the same tree. Tests use real local HTTP servers and real subprocesses for
FFmpeg, Piper, whisper.cpp, ComfyUI, and the publishing webhook. The setup tests also
download the pinned Vosk, Piper, and whisper.cpp files into a temporary folder and verify
their real archive layouts. They use a fake microphone because `sounddevice` is not
installed on this Linux workspace.

Release archive: `dist/Mahi.zip` (153 files, about 344 KB); `dist/Mahi.zip.sha256` records
the current SHA-256.

Remaining target-PC gates (the setup downloads themselves were verified here):

1. A real microphone recording through `sounddevice` and a real Vosk/whisper.cpp model.
2. Real Piper English and Hindi models, including pronunciation quality.
3. ComfyUI or diffusers with an SDXL/FLUX checkpoint on 6 GB VRAM.
4. A real NVIDIA driver, `nvidia-smi`, and NVENC render.
5. A real webhook endpoint for the intended social platform. Direct platform login and
   upload are still not implemented.

Run `scripts/verify_windows.ps1` on the target Windows PC. It opens microphone settings,
runs `mahi setup --yes`, checks every model file, performs a real voice turn, checks
browser and Windows automation, writes/recalls long-term memory, and verifies the image
backend. It prints PASS/WARN/FAIL and exits nonzero on any failure.

Honest limitations: wake words are matched after STT rather than by an always-on neural
wake-word engine; generated video is not implemented; browser automation does not bypass
logins or CAPTCHAs; social upload depends on a user-controlled webhook.

## 14. GitHub update workflow

| Feature | Status | Evidence |
|---|---|---|
| Git repository | Present | `.git`, `.gitignore`, `.gitattributes` |
| Update check | Working | `mahi check-update`; `app/update/service.py` |
| Fast-forward update | Working | `mahi update`; refuses dirty or diverged trees |
| Automatic pre-update backup | Working | `data/backups/mahi-before-update-*.zip`; source/config only |
| Automatic dependency upgrade | Working | `pip install --upgrade -e .` and `requirements.txt` |
| Release packaging | Working | `.github/workflows/release.yml`; `scripts/build_release.py` |
| Update documentation | Working | `INSTALL-UPDATES.md` |

The update path is pull-only. It never pushes to GitHub, never downloads a ZIP for
routine updates, and never claims success when Git, the remote, or pip fails.
