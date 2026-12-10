# Phase plan and verification evidence

The specification (section 13) defines nine phases with acceptance gates. This file
records what was built, how it was verified, and what is deliberately left out.

Status legend: **done** (implemented and tested here), **partial** (implemented; target
machine verification outstanding), **not implemented** (honest gap).

## Phase 0 — Audit

Deliverable: folder inspection, backup, environment report, `PROJECT_AUDIT.md`.

| Gate | Evidence |
|---|---|
| No user files overwritten | Workspace held only the specification PDF; it was copied to `data/backups/<timestamp>/` with a SHA-256 manifest |
| Paths and Python version verified | `PROJECT_AUDIT.md` sections 2 and 4 |

Status: **done**.

## Phase 1 — Foundation

Deliverable: Python 3.12 environment, config, logging, CLI skeleton, `mahi doctor`.

| Gate | Evidence |
|---|---|
| CLI starts | `tests/test_cli.py::test_help`, `test_doctor_and_status` |
| Missing dependencies produce clear instructions | `mahi doctor` check hints; `tests/test_video.py::test_discover_tools_missing_binary` |
| Config precedence (TOML then env) | `tests/test_config_security.py::test_toml_overrides_are_applied`, `test_environment_overrides_toml` |
| Logs are readable and redacted | `app/core/logging_setup.py`; `tests/test_config_security.py::test_redaction_removes_credentials` |

Status: **partial** — verified on Linux; run `mahi doctor` on the target PC.

## Phase 2 — Local LLM

Deliverable: Ollama adapter, model check, timeout and error handling.

| Gate | Evidence |
|---|---|
| `mahi ask` returns a real local response | `tests/test_orchestrator_voice.py::test_status_and_ask` over a real HTTP server |
| Failure handled gracefully | `tests/test_ollama.py`: refused connection, timeout, HTTP 404, malformed body, retry |
| One active model call | `tests/test_ollama.py::test_one_request_at_a_time` |

Status: **partial** — a real Ollama install and model must be checked on the target PC.

## Phase 3 — Memory and tasks

Deliverable: SQLite schema, task states, task history.

| Gate | Evidence |
|---|---|
| Tasks persist across restarts | `tests/test_memory.py::test_task_persists_across_reopen` |
| States: queued, running, waiting_for_approval, completed, failed, cancelled | `app/memory/tasks.py`; `tests/test_memory.py` |
| Migrations and tests pass | `test_migrations_are_idempotent`; schema version 1 |
| Logs link events to a task ID | `events` table plus `mahi logs`; `tests/test_cli.py::test_full_task_lifecycle_through_cli` |

Status: **done**.

## Phase 4 — Agent framework

Deliverable: registry, schemas, sequential orchestration, first six roles.

| Gate | Evidence |
|---|---|
| All roles contract-valid | `tests/test_agents.py::test_all_contracts_valid`, `test_role_contract_details` |
| Sample input/output per role valid | `tests/test_agents.py::test_sample_io_valid[A01..A20]` |
| Structured handoffs and traceable logs | `task_steps`, `agent_runs`, `events`; `tests/test_workflow.py` |
| Bounded retry then clear failure | `tests/test_runner.py::test_schema_failure_retries_once_then_succeeds`, `test_invalid_output_fails_after_bounded_retries` |

Status: **done**.

## Phase 5 — Video MVP

Deliverable: FFmpeg wrapper, probe, trim, vertical conversion, output validation.

| Gate | Evidence |
|---|---|
| Sample user clip processed and verified | `tests/test_video.py` with real generated media |
| Source media unchanged | `test_trim_writes_new_file_and_keeps_source`, `test_trim_refuses_to_write_over_source` |
| Invalid path rejected safely | `tests/test_cli.py::test_video_rejects_path_traversal`; `tests/test_config_security.py::test_path_guard_allows_inside_and_rejects_outside` |
| FFmpeg failure surfaced clearly | Failure log path in `app/video/ffmpeg.py`; `test_trim_rejects_invalid_range` |
| Output MP4 validated | `test_vertical_profile_dimensions`, `test_validate_rejects_wrong_profile` |

Status: **done** (FFmpeg 7.1.6 used for verification).

## Phase 6 — Full roles

Deliverable: all remaining roles registered, useful workflows implemented, no forced
parallelism.

| Gate | Evidence |
|---|---|
| All 20 roles defined | `config/agents/A01.json` … `A20.json` |
| All roles have tests | `tests/test_agents.py` (contract + sample IO for every ID) |
| Sequential by default | `app/workflows/content_pipeline.py`; single-flight LLM lock; render lock |

Status: **done**. Roles not used by the MVP workflow (A01, A04, A05, A07, A08, A12, A13,
A14, A17) are registered, contract-tested, and callable, but the default 12-step pipeline
does not need them.

## Phase 7 — Voice

Deliverable: push-to-talk, STT, TTS, optional wake word.

Status: **not implemented**. The specification makes voice optional and later. The tools
(whisper.cpp, Piper, openWakeWord, sounddevice) are not installed here, so no voice code
could be tested. `mahi voice status` reports exactly what is missing and never claims a
working microphone path. This is the correct zero-budget outcome until those tools are
installed and a push-to-talk test passes on the target PC.

## Phase 8 — Scheduler and analytics

Deliverable: local scheduler, task reports, user-supplied metrics analysis.

| Gate | Evidence |
|---|---|
| Scheduled task runs only while PC is on | `tests/test_scheduler.py`; `mahi schedule run` blocks while the window is open |
| Clear logs and cancellation | Job status and task ID stored per run; Ctrl+C stops the loop |
| No fabricated metrics | A20 instructions and schema; `tests/test_orchestrator_voice.py::test_analytics_uses_only_supplied_metrics` |

Status: **done**.

## Phase 9 — Hardening

Deliverable: security review, low-memory tests, docs, recovery tests.

| Gate | Evidence |
|---|---|
| Critical tests pass | Full pytest suite |
| Limitations documented | `README.md`, `docs/SECURITY.md`, this file |
| Clean setup works from README | Documented steps; Windows run outstanding |
| Delete/overwrite requires confirmation | No delete operation exists; overwrite is refused (`test_trim_refuses_to_overwrite`) |
| Generated shell commands never auto-run | `app/security/shell.py`; no shell execution path in the codebase |
| Publishing requires approval | `tests/test_export.py::test_export_requires_approval`, `test_workflow.py` |

Status: **partial** — Windows-specific and long-run soak tests remain.

## Low-memory behaviour

- One LLM request at a time (`_LLM_LOCK`), one render at a time (`_RENDER_LOCK`).
- Workflow is sequential; rendering starts only after all model steps finish.
- Low-memory mode caps output at 384 tokens and context at 4096 (enforced in
  `Orchestrator.__init__`, covered by `test_low_memory_mode_caps_model_budget`).
- GPU presence is reported by `mahi doctor`; CPU fallback is automatic and labelled.
- Default profile `vertical_720` (720×1280) instead of 1080×1920.
- `low_memory` is reported by `mahi status` and `mahi doctor`.

## What must still be verified on the target PC

1. `mahi doctor` with real Ollama and a pulled model.
2. `mahi ask` latency and quality on 6–8 GB VRAM.
3. One full task with real user footage and a real model.
4. PowerShell quoting of paths with spaces.
5. `winget` FFmpeg installation and PATH refresh.

## Phase 10 — MAHI 2.0 content factory

Deliverable: story prompt to a complete reel, optional stock assets, optional local
voiceover, captions, approval, and export.

| Gate | Evidence |
|---|---|
| Story prompt produces a validated reel | `tests/test_factory.py::test_factory_renders_pauses_and_exports` |
| Local library is preferred | `tests/test_assets.py::test_local_library_is_used_without_network` |
| Providers work without network in tests | `tests/test_assets.py` real local HTTP server |
| Missing assets fall back to text cards | `tests/test_factory.py::test_factory_uses_cards_when_no_asset_exists` |
| Voiceover is real or honestly absent | `tests/test_tts.py`; silent path covered in factory tests |
| Export includes attribution | Factory export test checks `attribution.txt` |
| Approval still gates publishing | Factory pauses at step 11; export requires approval |
| Dashboard plus button opens and starts a task | `tests/test_dashboard.py` |

Status: **done for the core factory**. Wake word, STT, generative image models, and a
native desktop shell remain future phases.

