"""Drive preferences belong to the person whose screen and microphone are shared."""

import os
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .desktop_drive_stt import local_backend
from .transcriber import _cuda_present

KEYS = {
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
    "openai-compatible": (),
}
PLANNERS = ("openai:gpt-5.4-mini", "anthropic:claude-haiku-4-5", "gemini:gemini-2.5-flash",
            "openrouter:openai/gpt-5.4-mini", "openai-compatible:local")
SPEECH = ("local:large-v3-turbo", "local:small", "local:medium", "local:base",
          "openai:gpt-4o-mini-transcribe", "openai:whisper-1")


def key_for(provider):
    return next((os.environ[name] for name in KEYS[provider] if os.getenv(name)), None)


class DriveSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    planner_model: str = Field(default=PLANNERS[0], max_length=200,
                               pattern=r"^[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*$")
    planner_base_url: str | None = Field(default=None, max_length=1024)
    stt_model: str = Field(default="local:small", pattern=r"^(local|openai):[a-zA-Z0-9_.-]{1,80}$")

    @model_validator(mode="after")
    def validate_provider(self):
        provider = self.planner_model.split(":", 1)[0]
        if provider not in (*KEYS, "fake"):
            raise ValueError("unsupported planner")
        if provider == "openai-compatible" and not self.planner_base_url:
            raise ValueError("compatible planners require a base URL")
        if self.planner_base_url is not None:
            url = urlsplit(self.planner_base_url)
            if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                    or url.query or url.fragment or "\\" in self.planner_base_url):
                raise ValueError("use an HTTP(S) base URL without credentials, query or fragment")
        return self

    def save(self, db, owner):
        db.set_setting(f"desktop_drive:{owner}", self.model_dump_json())

    @classmethod
    def load(cls, db, owner):
        return cls.model_validate_json(db.get_setting(f"desktop_drive:{owner}") or "{}")

    def listing(self, db):
        providers = [name for name in KEYS if key_for(name)]
        local = local_backend(db).status()["available"]
        return {**self.model_dump(), "providers": providers,
                "available_planners": [model for model in PLANNERS
                                       if model.split(":")[0] in providers or
                                       model.startswith("openai-compatible:")],
                "local_available": local, "gpu_available": _cuda_present(),
                "stt_options": [{"model": model, "available": local if model.startswith("local:")
                                 else "openai" in providers} for model in SPEECH]}
