"""Drive preferences belong to the person whose screen and microphone are shared."""

import os
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .desktop_drive_stt import voice_preset_summary

KEYS = {
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
    "openai-compatible": (),
}
PLANNERS = (
    "openai:gpt-6-luna",
    "openai:gpt-6.1-terra",
    "openai:gpt-6.2-sol",
    "openai:gpt-6.3-astra",
    "anthropic:claude-haiku-5-5",
    "anthropic:claude-sonnet-5-5",
    "anthropic:claude-opus-5-5",
    "anthropic:claude-fable-5-2",
    "gemini:gemini-4-hydrogen",
    "gemini:gemini-helium",
    "gemini:gemini-4-neon",
    "openrouter:anthropic/claude-haiku-5.5",
    "openrouter:openai/gpt-6-luna",
    "openrouter:google/gemini-helium",
    "openai-compatible:local",
)
DECIDERS = (
    "openai:gpt-6-luna",
    "gemini:gemini-decision-2",
    "gemini:gemini-decision-1",
    "anthropic:claude-haiku-5-5",
    "openrouter:anthropic/claude-haiku-5.5",
    "openrouter:openai/gpt-6-luna",
    "openai-compatible:local",
    "local",
)
MODEL_PATTERN = r"^[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*$"
DECISION_MODEL_PATTERN = r"^(?:local|fake|[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*)$"


def key_for(provider):
    return next((os.environ[name] for name in KEYS[provider] if os.getenv(name)), None)


def default_decision_model() -> str:
    if key_for("openai"):
        return "openai:gpt-6-luna"
    if key_for("gemini"):
        return "gemini:gemini-decision-2"
    return "local"


def _validate_base_url(value: str | None) -> None:
    if value is None:
        return
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.query or url.fragment or "\\" in value):
        raise ValueError("use an HTTP(S) base URL without credentials, query or fragment")


class DriveSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    planner_model: str = Field(default=PLANNERS[0], max_length=200, pattern=MODEL_PATTERN)
    planner_base_url: str | None = Field(default=None, max_length=1024)
    decision_model: str = Field(default_factory=default_decision_model, max_length=200,
                                pattern=DECISION_MODEL_PATTERN)
    decision_base_url: str | None = Field(default=None, max_length=1024)

    @model_validator(mode="before")
    @classmethod
    def drop_legacy_stt(cls, data):
        if isinstance(data, dict) and "stt_model" in data:
            return {key: value for key, value in data.items() if key != "stt_model"}
        return data

    @model_validator(mode="after")
    def validate_provider(self):
        provider = self.planner_model.split(":", 1)[0]
        if provider not in (*KEYS, "fake"):
            raise ValueError("unsupported planner")
        if provider == "openai-compatible" and not self.planner_base_url:
            raise ValueError("compatible planners require a base URL")
        _validate_base_url(self.planner_base_url)

        if self.decision_model not in ("local", "fake"):
            dec_provider = self.decision_model.split(":", 1)[0]
            if dec_provider not in (*KEYS, "fake"):
                raise ValueError("unsupported decision model")
            if dec_provider == "openai-compatible" and not self.decision_base_url:
                raise ValueError("compatible decision models require a base URL")
        _validate_base_url(self.decision_base_url)
        return self

    def save(self, db, owner):
        db.set_setting(f"desktop_drive:{owner}", self.model_dump_json())

    @classmethod
    def load(cls, db, owner):
        return cls.model_validate_json(db.get_setting(f"desktop_drive:{owner}") or "{}")

    def listing(self, db):
        providers = [name for name in KEYS if key_for(name)]
        return {
            **self.model_dump(),
            "providers": providers,
            "available_planners": [model for model in PLANNERS
                                   if model.split(":")[0] in providers
                                   or model.startswith("openai-compatible:")],
            "decision_options": [
                {
                    "model": model,
                    "available": True if model == "local" or model.startswith("openai-compatible:")
                    else model.split(":", 1)[0] in providers,
                }
                for model in DECIDERS
            ],
            "voice_preset": voice_preset_summary(db),
        }
