# AGENTS.md — repository guide for AI agents and contributors

## What this project is

MAHI AI is a zero-budget, local-first video-production assistant. It uses Python 3.12,
Ollama (local HTTP), SQLite, and FFmpeg. There are no third-party runtime dependencies
and no paid services.

Read `PROJECT_AUDIT.md` and `docs/PHASES.md` before changing behaviour. The PDF in the
repository root is the authoritative specification.

## Commands

```bash
python -m app doctor          # environment checks
python -m app status
python -m app agents list
python -m app task "Create a reel" --footage input/clip.mp4 --yes
python -m app factory "30 second reel about AI jobs" --yes
python -m app assets status
python -m app video probe input/clip.mp4
python -m pytest              # full suite
python -m ruff check .        # lint
```

On Windows use `run_mahi.bat` or the `mahi` console script after `pip install -e .`.

## Architecture

- `app/core/orchestrator.py` wires everything. It is the only composition root.
- `app/workflows/content_pipeline.py` owns the footage workflow and resume logic.
- `app/workflows/factory_pipeline.py` owns story-to-reel: script, scenes, assets, TTS,
  captions, render, approval, export.
- `app/assets/` holds free stock providers, the local library, deterministic ranking,
  and downloads. Providers must degrade to "disabled" when a key is missing.
- `app/video/scenes.py` renders image motion, clips, and text cards, then concatenates
  and adds voiceover. It must never claim generated footage.
- `app/ui/dashboard.py` serves a localhost-only JSON API and `dashboard.html`. It must
  stay bound to `127.0.0.1` by default and must not add authentication-free remote access.
- `app/agents/registry.py` loads `config/agents/*.json`. Every role must keep a valid
  contract: id, name, purpose, instructions, input/output schemas, tools, forbidden
  actions, timeout, retry, tests, and sample IO.
- `app/agents/runner.py` validates model output against JSON Schema and retries a bounded
  number of times. Never bypass schema validation.
- `app/video/ffmpeg.py` and `editor.py` build argument lists only. Never use a shell
  string and never write over a source file.
- `app/security/paths.py` is the only place that resolves user paths. All file access
  must go through it.
- `app/memory/tasks.py` owns task states and transitions. Terminal states are final.

## Non-negotiable rules

1. Do not claim a feature works unless a test ran it. Wake word, STT, live browsing,
   generative video/image models, a dashboard, and social publishing are absent.
2. Keep one model request and one render at a time. The locks are deliberate.
3. Never auto-execute model-generated commands.
4. Publishing requires an approved approval record. Packages must stay `published: false`.
5. Do not add paid APIs, Docker, Redis, PostgreSQL, or cloud requirements to the core.
6. Do not store secrets in code, logs, prompts, or fixtures.

## Tests

`tests/conftest.py` provides a real local HTTP server that implements Ollama's endpoints,
so adapter and workflow tests exercise real sockets, not mocks. `tests/test_assets.py`
runs its own HTTP server for Pexels/Pixabay/Unsplash responses and media downloads. Video
tests generate real media with FFmpeg. `tests/test_tts.py` runs a real executable that
writes a WAV. CLI tests run `python -m app` as subprocesses against a temporary
`MAHI_HOME`.

Run the suite before finishing any change. Keep `ruff` clean.
