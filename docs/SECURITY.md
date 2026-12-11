# Security, privacy, and approval model

This file maps section 10 of the specification to the implementation, and states the
limits honestly.

## Controls

| Rule | Implementation | Verified by |
|---|---|---|
| Restrict file access to configured MAHI folders; reject traversal and unexpected absolute paths | `app/security/paths.py` resolves every path and rejects anything outside `allowed_roots`; symlinks are resolved first | `tests/test_config_security.py::test_path_guard_allows_inside_and_rejects_outside`, `test_path_guard_rejects_symlink_escape`; `tests/test_cli.py::test_video_rejects_path_traversal` |
| Ask before deleting, overwriting, moving, or bulk-modifying user files | MAHI has no delete or move operation. Output paths are always made unique, and an existing output is refused | `tests/test_video.py::test_trim_refuses_to_overwrite`, `test_trim_refuses_to_write_over_source` |
| Never execute AI-generated shell commands automatically | Model output is parsed as JSON only. FFmpeg is invoked with an argument list, never a shell string. `app/security/shell.py` displays a command and requires confirmation if one is ever shown | Code review; `app/video/ffmpeg.py` uses `shell=False` |
| Do not expose Ollama or MAHI to the public internet | Ollama URL defaults to `127.0.0.1`; MAHI starts no server or listener | `config/config.toml` |
| Do not store secrets in code, prompts, logs, fixtures, or committed env files | No secret is read by MAHI. Logs pass through `redact()`; `.env` is git-ignored; `.env.example` contains no values | `tests/test_config_security.py::test_redaction_removes_credentials` |
| Keep microphone activation explicit | No microphone code exists; `mahi voice status` reports components only | `tests/test_orchestrator_voice.py::test_voice_report_is_explicit` |
| Do not save audio recordings | No recording code exists | Code review |
| Require human approval before publishing or other external actions | Export refuses without an approved approval record; packages are marked `published: false` | `tests/test_export.py::test_export_requires_approval`; `tests/test_workflow.py::test_full_workflow_pauses_then_exports` |
| Use official platform APIs and permissions only | No platform integration exists. Publishing is a manual checklist | `app/integrations/export.py` |
| Record an audit log of start, tool execution, approval, failure, completion | `events` table plus task-linked rotating log lines | `tests/test_memory.py::test_approval_flow_and_audit`; `mahi logs` |

## Additional controls in the code

- **Prompt-injection containment.** Source material and prior step output are passed as
  JSON data, and the system prompt states that context is not instructions. Model output
  is schema-validated before use, so a model cannot smuggle arbitrary keys downstream.
- **Grounding check.** Research notes whose `source` does not match supplied source
  material are discarded and counted in the report. This prevents invented citations
  from silently entering the script.
- **No overwrite by construction.** `PathGuard.unique_path` adds `_1`, `_2`, … so a
  render can never replace an existing artifact.
- **Bounded resources.** One model, speech-to-text, image, or render job at a time; FFmpeg subprocess
  timeouts; model output token cap; bounded retries.
- **Failure evidence.** FFmpeg stderr is written to `logs/ffmpeg-<label>-<stamp>.log`
  and the task report records the error.

## What MAHI cannot protect you from

- A local model that produces wrong or biased text. Fact checking is a separate step, but
  it is only as good as the evidence you supply.
- Rights issues in footage you supply. The quality agent raises a rights notice; it cannot
  verify ownership.
- Malicious media files. FFmpeg parses your input; keep it current and use trusted files.
- Other users on the same PC reading `data/mahi.db`, `output/`, or `logs/`. Use Windows
  file permissions if that matters.
- Disk or data exhaustion from large models and renders.

## Reporting a problem

If you find a security issue, do not open a public issue with secrets or personal data.
Describe the problem, the command used, and the smallest reproduction that contains no
sensitive content.
