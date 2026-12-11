"""Typed errors with actionable messages and stable CLI exit codes."""

from __future__ import annotations


class MahiError(Exception):
    """Base class for all expected MAHI failures."""

    exit_code = 1
    kind = "error"

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint

    def render(self) -> str:
        if self.hint:
            return f"{self.message}\nHint: {self.hint}"
        return self.message


class UsageError(MahiError):
    exit_code = 2
    kind = "usage"


class DependencyError(MahiError):
    exit_code = 3
    kind = "dependency"


class ApprovalRequired(MahiError):
    exit_code = 4
    kind = "approval"


class PathViolation(MahiError):
    exit_code = 5
    kind = "path"


class LlmUnavailable(DependencyError):
    kind = "llm_unavailable"


class LlmTimeout(LlmUnavailable):
    kind = "llm_timeout"


class LlmModelMissing(LlmUnavailable):
    kind = "llm_model_missing"


class LlmBadResponse(LlmUnavailable):
    kind = "llm_bad_response"


class VideoError(MahiError):
    kind = "video"


class AssetError(MahiError):
    kind = "asset"


class TtsError(MahiError):
    kind = "tts"


class SchemaValidationError(MahiError):
    kind = "schema"


class AgentContractError(MahiError):
    kind = "agent_contract"


class TaskStateError(MahiError):
    kind = "task_state"


class SttError(MahiError):
    kind = "stt"


class ImageError(MahiError):
    kind = "image"


class AutomationError(MahiError):
    kind = "automation"


class BrowserError(MahiError):
    kind = "browser"


class SetupError(MahiError):
    kind = "setup"


class PublishError(MahiError):
    kind = "publish"


class UpdateError(MahiError):
    kind = "update"
