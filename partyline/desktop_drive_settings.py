"""Drive preferences belong to the person whose screen and microphone are shared."""

import json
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
DEFAULT_LOCAL_NEMOTRON_URL = "http://127.0.0.1:8124"
LOCAL_NEMOTRON_MODEL = "openai-compatible:nvidia/nemotron-speech-streaming-en-0.6b"
LEGACY_VOXTRAL_MODEL = "openai-compatible:mistralai/Voxtral-Mini-4B-Realtime-2602"
LEGACY_MOTOR_VLM_MODEL = "openai-compatible:Qwen/Qwen3-VL-4B-Instruct"
LOCAL_MOTOR_VLM_MODEL = LEGACY_MOTOR_VLM_MODEL  # Back-compat alias for external test imports.
LOCAL_REALTIME_DEFAULTS = {
    LOCAL_NEMOTRON_MODEL: DEFAULT_LOCAL_NEMOTRON_URL,
}
MOTOR_MODELS = (
    "same",
    "openai:gpt-6-luna",
    "openai:gpt-5.4-nano",
    "gemini:gemini-4-hydrogen",
    "openai-compatible:local",
)
LIVE_MULTIMODAL_MODELS = (
    "openai:gpt-realtime-2.1",
    "gemini:gemini-live-1",
    "gemini:gemini-4-live",
)
REALTIME_STTS = (
    "off",
    "openai:gpt-realtime-2.1",
    "openai:gpt-4o-transcribe",
    "openai:gpt-transcribe",
    "gemini:gemini-live-1",
    "gemini:gemini-4-live",
    LOCAL_NEMOTRON_MODEL,
)
REALTIME_STT_PROVIDERS = ("openai", "gemini", "openai-compatible")
MODEL_PATTERN = r"^[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*$"
DECISION_MODEL_PATTERN = r"^(?:local|fake|[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*)$"
REALTIME_STT_MODEL_PATTERN = r"^(?:off|fake|[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*)$"
MOTOR_MODEL_PATTERN = r"^(?:same|fake|[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*)$"


def key_for(provider):
    return next((os.environ[name] for name in KEYS[provider] if os.getenv(name)), None)


def default_decision_model() -> str:
    if key_for("openai"):
        return "openai:gpt-6-luna"
    if key_for("gemini"):
        return "gemini:gemini-decision-2"
    return "local"


def _bad_port(url) -> bool:
    try:
        return url.port == 0
    except ValueError:
        return True


def _validate_base_url(value: str | None, *, allow_ws: bool = False) -> None:
    if value is None:
        return
    url = urlsplit(value)
    schemes = ("http", "https", "ws", "wss") if allow_ws else ("http", "https")
    if (url.scheme not in schemes or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment or "\\" in value or _bad_port(url)):
        label = "HTTP(S)/WS(S)" if allow_ws else "HTTP(S)"
        raise ValueError(f"use an {label} base URL without credentials, query or fragment")


def is_live_multimodal_model(model: str) -> bool:
    cleaned = (model or "").strip()
    if cleaned in LIVE_MULTIMODAL_MODELS:
        return True
    vendor, _, name = cleaned.partition(":")
    if vendor == "openai":
        return name.startswith("gpt-realtime")
    if vendor == "gemini":
        return name.startswith("gemini-live") or name.endswith("-live")
    return False


def realtime_stt_configured(settings: "DriveSettings") -> bool:
    model = settings.realtime_stt_model
    if model == "off":
        return False
    if model == "fake" or model.startswith("fake:"):
        return True
    provider = model.split(":", 1)[0]
    if provider in ("openai", "gemini"):
        return bool(key_for(provider))
    if provider == "openai-compatible":
        return bool(settings.realtime_stt_base_url)
    return False


def realtime_stt_streaming_enabled(settings: "DriveSettings") -> bool:
    return settings.realtime_stt_streaming and realtime_stt_configured(settings)


def local_realtime_targets(settings: "DriveSettings | None" = None) -> dict[str, str | None]:
    targets: dict[str, str | None] = dict(LOCAL_REALTIME_DEFAULTS)
    if settings:
        for model, url in ((settings.realtime_stt_model, settings.realtime_stt_base_url),
                           (settings.motor_model, settings.motor_base_url)):
            if model.startswith("openai-compatible:"):
                targets[model] = url or LOCAL_REALTIME_DEFAULTS.get(model)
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
    realtime_stt_streaming: bool = True
    motor_model: str = Field(default="same", max_length=200, pattern=MOTOR_MODEL_PATTERN)
    motor_base_url: str | None = Field(default=None, max_length=1024)

    @model_validator(mode="before")
    @classmethod
    def drop_legacy_stt(cls, data):
        if not isinstance(data, dict):
            return data
        data = {key: value for key, value in data.items() if key != "stt_model"}
        if data.get("realtime_stt_model") == LEGACY_VOXTRAL_MODEL:  # Voxtral is no longer supported.
            data.update(realtime_stt_model="off", realtime_stt_base_url=None)
        if data.get("motor_model") == LEGACY_MOTOR_VLM_MODEL:  # Local Qwen3-VL-4B preset was removed.
            data.update(motor_model="same", motor_base_url=None)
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

        if self.motor_model not in ("same", "fake"):
            motor_provider = self.motor_model.split(":", 1)[0]
            if motor_provider not in (*KEYS, "fake"):
                raise ValueError("unsupported motor model")
            if motor_provider == "openai-compatible" and not self.motor_base_url:
                if default_url := LOCAL_REALTIME_DEFAULTS.get(self.motor_model):
                    self.motor_base_url = default_url
                else:
                    raise ValueError("compatible motor models require a base URL")
        _validate_base_url(self.motor_base_url)
        return self

    def save(self, db, owner):
        db.set_setting(f"desktop_drive:{owner}", self.model_dump_json())

    @classmethod
    def load(cls, db, owner):
        raw = db.get_setting(f"desktop_drive:{owner}")
        raw = raw if isinstance(raw, str) and raw else "{}"
        try:
            return cls.model_validate_json(raw)
        except ValueError:
            return cls._recover(raw)

    @classmethod
    def _recover(cls, raw: str):
        """Rows saved before ports were validated must still load: repair only the affected pairs."""
        data = json.loads(raw)
        for model_key, url_key in (("planner_model", "planner_base_url"),
                                   ("decision_model", "decision_base_url"),
                                   ("realtime_stt_model", "realtime_stt_base_url"),
                                   ("motor_model", "motor_base_url")):
            if isinstance(data.get(url_key), str) and _bad_port(urlsplit(data[url_key])):
                data[url_key] = None
                model = str(data.get(model_key, ""))
                autofills = model_key in ("realtime_stt_model", "motor_model")
                autofills = autofills and model in LOCAL_REALTIME_DEFAULTS
                if model.startswith("openai-compatible:") and not autofills:
                    data.pop(model_key, None)  # Without a URL (or default to fill) the field default applies.
        try:
            return cls.model_validate(data)
        except ValueError:
            return cls()

    def listing(self, db, *, realtime_states: dict[str, dict] | None = None):
        providers = [name for name in KEYS if key_for(name)]
        rt_providers = [name for name in ("openai", "gemini") if key_for(name)]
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
                    "available": True if model == "off" or model.startswith("openai-compatible:")
                    else model.split(":", 1)[0] in rt_providers,
                }
                for model in REALTIME_STTS
            ],
            "motor_options": [
                {
                    "model": model,
                    "available": True if model == "same" or model.startswith("openai-compatible:")
                    else model.split(":", 1)[0] in providers,
                }
                for model in MOTOR_MODELS
            ],
            "realtime_stt_state": current_state,
            "realtime_stt_states": states,
            "voice_preset": voice_preset_summary(db),
        }
