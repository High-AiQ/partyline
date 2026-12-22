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
    "openai:gpt-6.1-terra",
    "openai:gpt-6-luna",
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
DEFAULT_LOCAL_VOXTRAL_URL = "http://127.0.0.1:8123"
DEFAULT_LOCAL_NEMOTRON_URL = "http://127.0.0.1:8124"
LOCAL_VOXTRAL_MODEL = "openai-compatible:mistralai/Voxtral-Mini-4B-Realtime-2602"
LOCAL_NEMOTRON_MODEL = "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b"
LOCAL_REALTIME_DEFAULTS = {
    LOCAL_VOXTRAL_MODEL: DEFAULT_LOCAL_VOXTRAL_URL,
    LOCAL_NEMOTRON_MODEL: DEFAULT_LOCAL_NEMOTRON_URL,
}
LIVE_MULTIMODAL_MODELS = (
    "openai:gpt-realtime-2.1",
    "gemini:gemini-live-duplex-1",
    "gemini:gemini-live-1",
)
REALTIME_STTS = (
    "off",
    "openai:gpt-realtime-2.1",
    "openai:gpt-4o-transcribe",
    "openai:gpt-transcribe",
    "gemini:gemini-live-duplex-1",
    "gemini:gemini-live-1",
    LOCAL_VOXTRAL_MODEL,
    LOCAL_NEMOTRON_MODEL,
)
REALTIME_STT_PROVIDERS = ("openai", "gemini", "openai-compatible")
MODEL_PATTERN = r"^[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*$"
DECISION_MODEL_PATTERN = r"^(?:local|fake|[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*)$"
REALTIME_STT_MODEL_PATTERN = r"^(?:off|fake|[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*)$"


def key_for(provider):
    return next((os.environ[name] for name in KEYS[provider] if os.getenv(name)), None)


def default_decision_model() -> str:
    if key_for("openai"):
        return "openai:gpt-6-luna"
    if key_for("gemini"):
        return "gemini:gemini-decision-2"
    return "local"


def _validate_base_url(value: str | None, *, allow_ws: bool = False) -> None:
    if value is None:
        return
    url = urlsplit(value)
    schemes = ("http", "https", "ws", "wss") if allow_ws else ("http", "https")
    if (url.scheme not in schemes or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment or "\\" in value):
        label = "HTTP(S)/WS(S)" if allow_ws else "HTTP(S)"
        raise ValueError(f"use an {label} base URL without credentials, query or fragment")


def is_live_multimodal_model(model: str) -> bool:
    cleaned = (model or "").strip()
    if cleaned in LIVE_MULTIMODAL_MODELS:
        return True
    vendor, _, name = cleaned.partition(":")
    return (
        (vendor == "openai" and name.startswith("gpt-realtime"))
        or (vendor == "gemini" and name.startswith("gemini-live"))
    )


def live_multimodal_transport_ready(provider: str) -> bool:
    """Return True once the live multimodal transport for provider is wired."""
    if provider not in ("openai", "gemini"):
        return False
    from . import desktop_drive_realtime_stt as rt_stt

    return provider in getattr(rt_stt, "LIVE_MULTIMODAL_PROVIDERS", ())


def realtime_stt_configured(settings: "DriveSettings") -> bool:
    model = settings.realtime_stt_model
    if model == "off":
        return False
    if model == "fake" or model.startswith("fake:"):
        return True
    provider = model.split(":", 1)[0]
    if is_live_multimodal_model(model):
        return live_multimodal_transport_ready(provider) and bool(key_for(provider))
    if provider == "openai":
        return bool(key_for("openai"))
    if provider == "gemini":
        return live_multimodal_transport_ready("gemini") and bool(key_for("gemini"))
    if provider == "openai-compatible":
        return bool(settings.realtime_stt_base_url)
    return False


def local_realtime_targets(settings: "DriveSettings | None" = None) -> dict[str, str | None]:
    targets: dict[str, str | None] = dict(LOCAL_REALTIME_DEFAULTS)
    if settings and settings.realtime_stt_model.startswith("openai-compatible:"):
        targets[settings.realtime_stt_model] = (
            settings.realtime_stt_base_url or LOCAL_REALTIME_DEFAULTS.get(settings.realtime_stt_model)
        )
    return targets


class DriveSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    planner_model: str = Field(default=PLANNERS[0], max_length=200, pattern=MODEL_PATTERN)
    planner_base_url: str | None = Field(default=None, max_length=1024)
    decision_model: str = Field(default_factory=default_decision_model, max_length=200,
                                pattern=DECISION_MODEL_PATTERN)
    decision_base_url: str | None = Field(default=None, max_length=1024)
    realtime_stt_model: str = Field(default="off", max_length=200, pattern=REALTIME_STT_MODEL_PATTERN)
    realtime_stt_base_url: str | None = Field(default=None, max_length=1024)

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

        if self.realtime_stt_model not in ("off", "fake"):
            rt_provider = self.realtime_stt_model.split(":", 1)[0]
            if rt_provider not in (*REALTIME_STT_PROVIDERS, "fake"):
                raise ValueError("unsupported realtime transcription model")
            if rt_provider == "openai-compatible" and not self.realtime_stt_base_url:
                if default_url := LOCAL_REALTIME_DEFAULTS.get(self.realtime_stt_model):
                    self.realtime_stt_base_url = default_url
                else:
                    raise ValueError("compatible realtime transcription models require a base URL")
        _validate_base_url(self.realtime_stt_base_url, allow_ws=True)
        return self

    def save(self, db, owner):
        db.set_setting(f"desktop_drive:{owner}", self.model_dump_json())

    @classmethod
    def load(cls, db, owner):
        raw = db.get_setting(f"desktop_drive:{owner}")
        return cls.model_validate_json(raw if isinstance(raw, str) and raw else "{}")

    def listing(self, db, *, realtime_states: dict[str, dict] | None = None):
        providers = [name for name in KEYS if key_for(name)]
        rt_providers = [
            name for name in ("openai", "gemini")
            if key_for(name) and (name == "openai" or live_multimodal_transport_ready(name))
        ]
        states = dict(realtime_states) if realtime_states is not None else {
            model: {"state": "not_loaded", "detail": None} for model in local_realtime_targets(self)
        }
        current_state = (
            states.get(self.realtime_stt_model, {"state": "not_loaded", "detail": None})
            if self.realtime_stt_model.startswith("openai-compatible:")
            else None
        )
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
            "realtime_stt_providers": rt_providers,
            "realtime_stt_options": [
                {
                    "model": model,
                    "available": (
                        True if model == "off" or model.startswith("openai-compatible:")
                        else (live_multimodal_transport_ready(model.split(":", 1)[0])
                              and bool(key_for(model.split(":", 1)[0])))
                        if is_live_multimodal_model(model)
                        else model.split(":", 1)[0] in rt_providers
                    ),
                }
                for model in REALTIME_STTS
            ],
            "realtime_stt_state": current_state,
            "realtime_stt_states": states,
            "voice_preset": voice_preset_summary(db),
        }
