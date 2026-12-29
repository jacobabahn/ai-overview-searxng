import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Self
from urllib.parse import urlsplit

import yaml

from .limits import RateLimit
from .providers.protocols import PROTOCOLS
from .routing import DEFAULTS, SUFFIXES, go_endpoint

DEFAULT_CONFIG_PATH = Path("/etc/searxng/overview.yml")

# A misplaced secret in api_key_env must not reach the log, so warnings name the
# variable only when it is spelled like one.
_ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")


@dataclass(frozen=True, slots=True)
class Profile:
    backend: str
    model: str
    endpoint: str
    protocol: str
    api_key: str = field(default="", repr=False)
    # The variable api_key was read from; None for a profile that needs no key.
    api_key_env: Optional[str] = field(default=None, repr=False)
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    options: dict[str, Any] = field(default_factory=dict)
    max_output_tokens: int = 1200
    planning_max_output_tokens: int = 1200
    max_input_bytes: int = 48000
    max_output_bytes: int = 16000
    timeout_seconds: int = 90
    read_timeout_seconds: int = 15
    network: str = "ai_overview"
    discover_models: bool = False
    # Start chat-mode suggestions alongside the answer; for providers that serve
    # requests in parallel.
    parallel_suggestions: bool = False
    # Let readers choose how much the model thinks (needs model_picker).
    thinking_control: bool = False
    model_protocols: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Config:
    default_profile: str
    profiles: dict[str, Profile]
    max_sources: int = 8
    evidence_bytes: int = 12000
    max_turns: int = 6
    token_ttl_seconds: int = 1800
    max_concurrent: int = 2
    model_picker: bool = False
    chat_mode: bool = False
    follow_up_suggestions: bool = True
    answer_cache_entries: int = 256
    answer_cache_ttl_seconds: int = 1800
    rate_limit: RateLimit = field(default_factory=RateLimit)

    @classmethod
    def load(cls, path: Optional[str | Path] = None) -> Self:
        if path is None:
            path = os.getenv("AI_OVERVIEW_CONFIG")
            if path is None and "AI_OVERVIEW_BACKEND" in os.environ:
                return cls.from_environment()
            if path is None:
                path = DEFAULT_CONFIG_PATH
        with open(path, encoding="utf-8") as f:
            try:
                data = yaml.safe_load(f)
            except yaml.YAMLError:
                raise ValueError("Invalid overview YAML") from None
            except UnicodeDecodeError:
                raise ValueError("Overview configuration must be UTF-8 text") from None
        return cls.from_dict(data)

    def warnings(self) -> list[str]:
        """Describe problems that leave the configuration loadable, for the operator's log."""
        found = []
        for name, profile in self.profiles.items():
            variable = profile.api_key_env
            if profile.api_key or (variable is None and DEFAULTS[profile.backend][2] is None):
                continue
            if variable is None:
                reason = "api_key_env names no variable"
            elif _ENV_NAME.fullmatch(variable):
                reason = f"{variable} is unset or empty"
            else:
                reason = "its api_key_env variable is unset or empty"
            found.append(f"Profile {name} has no API key: {reason}")
        return found

    @classmethod
    def from_environment(cls) -> Self:
        """Build one profile through the same validation used for YAML."""
        profile: dict[str, Any] = {
            "backend": os.getenv("AI_OVERVIEW_BACKEND", ""),
            "model": os.getenv("AI_OVERVIEW_MODEL", ""),
        }
        for field_name in ("endpoint", "protocol"):
            name = "AI_OVERVIEW_" + field_name.upper()
            if name in os.environ:
                profile[field_name] = os.environ[name]
        if "AI_OVERVIEW_API_KEY" in os.environ and (
            profile["backend"] != "ollama" or os.environ["AI_OVERVIEW_API_KEY"]
        ):
            profile["api_key_env"] = "AI_OVERVIEW_API_KEY"
        _env_ints(profile, ("max_output_tokens", "timeout_seconds", "read_timeout_seconds"))
        if "AI_OVERVIEW_OPTIONS" in os.environ:
            try:
                profile["options"] = json.loads(os.environ["AI_OVERVIEW_OPTIONS"])
            except ValueError:
                raise ValueError("AI_OVERVIEW_OPTIONS must be a JSON object") from None
        data: dict[str, Any] = {"default_profile": "default", "profiles": {"default": profile}}
        _env_ints(data, ("answer_cache_entries", "answer_cache_ttl_seconds"))
        limits: dict[str, Any] = {}
        _env_ints(limits, tuple(RateLimit.__dataclass_fields__), prefix="AI_OVERVIEW_RATE_LIMIT_")
        if limits:
            data["rate_limit"] = limits
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: Any) -> Self:
        if not isinstance(data, dict):
            raise ValueError("Overview configuration must be a mapping")
        allowed = set(cls.__dataclass_fields__)
        if set(data) - allowed:
            raise ValueError("Unknown overview configuration field")
        raw_profiles = data.get("profiles")
        if not isinstance(raw_profiles, dict) or not raw_profiles:
            raise ValueError("Configure at least one profile")
        profiles = {}
        for name, raw in raw_profiles.items():
            if not isinstance(name, str) or not name or not isinstance(raw, dict):
                raise ValueError("Invalid provider profile")
            fields = set(Profile.__dataclass_fields__) - {"api_key"}
            if set(raw) - fields:
                raise ValueError(f"Unknown field in profile {name}")
            backend = raw.get("backend")
            if not isinstance(backend, str) or backend not in DEFAULTS:
                raise ValueError(f"Unknown backend in profile {name}")
            protocol, endpoint, key_env = DEFAULTS[backend]
            values = dict(raw)
            key_env = values.pop("api_key_env", key_env)
            if key_env is not None and not isinstance(key_env, str):
                raise ValueError("api_key_env must be an environment variable name")
            values.setdefault("protocol", protocol)
            values.setdefault("endpoint", endpoint)
            if not isinstance(values["protocol"], str):
                raise ValueError(f"Unknown protocol in profile {name}")
            if not isinstance(values["endpoint"], str):
                raise ValueError(f"endpoint must be a URL in profile {name}")
            if not isinstance(values.get("network", ""), str):
                raise ValueError(f"network must be a network name in profile {name}")
            for flag in ("discover_models", "parallel_suggestions", "thinking_control"):
                if type(values.get(flag, False)) is not bool:
                    raise ValueError(f"{flag} must be a boolean")
            if values.get("discover_models") and backend != "opencode_go":
                raise ValueError("Model discovery currently supports OpenCode Go")
            routes = values.get("model_protocols", {})
            if not isinstance(routes, dict) or not all(
                isinstance(k, str) and isinstance(v, str) and v in SUFFIXES
                for k, v in routes.items()
            ):
                raise ValueError("model_protocols must map model IDs to supported Go protocols")
            # Initial configuration and later selections use the same endpoint rules.
            if backend == "opencode_go":
                if values["protocol"] not in SUFFIXES:
                    raise ValueError("Unsupported Go protocol")
                if "endpoint" not in raw:
                    values["endpoint"] = go_endpoint(endpoint, values["protocol"])
            if not isinstance(values.get("model"), str) or not values["model"].strip():
                raise ValueError(f"Set an explicit model in profile {name}")
            if values["protocol"] not in PROTOCOLS:
                raise ValueError(f"Unknown protocol in profile {name}")
            if backend == "gemini" and values["protocol"] != "gemini":
                raise ValueError("The Gemini backend requires the gemini protocol")
            if backend == "ollama" and values["protocol"] != "ollama":
                raise ValueError("The Ollama backend requires the ollama protocol")
            if backend == "anthropic" and values["protocol"] != "anthropic":
                raise ValueError("The Anthropic backend requires the anthropic protocol")
            try:
                url = urlsplit(values["endpoint"])
                valid = (
                    url.scheme in {"http", "https"}
                    and url.hostname
                    and url.username is None
                    and not url.netloc.endswith(":")
                    and url.port != 0
                )
            except ValueError:
                # urlsplit's own message can quote the URL, credentials included.
                valid = False
            if not valid:
                raise ValueError("Provider endpoint must be an HTTP(S) URL without credentials")
            if url.query or url.fragment:
                raise ValueError("Provider endpoints must not contain queries or fragments")
            for field_name in (
                "max_output_tokens",
                "planning_max_output_tokens",
                "max_input_bytes",
                "max_output_bytes",
                "timeout_seconds",
                "read_timeout_seconds",
            ):
                if field_name in values:
                    _positive(values[field_name], field_name)
            headers = values.get("headers", {})
            options = values.get("options", {})
            if not isinstance(headers, dict) or not all(
                isinstance(k, str)
                and isinstance(v, str)
                and "\n" not in k + v
                and "\r" not in k + v
                for k, v in headers.items()
            ):
                raise ValueError("Profile headers must contain plain strings")
            if any(k.lower() in {"host", "content-length", "transfer-encoding"} for k in headers):
                raise ValueError("Transport headers cannot be overridden")
            adapter = PROTOCOLS[values["protocol"]]
            if not isinstance(options, dict) or set(options) - adapter.options:
                raise ValueError(f"Unsupported provider option in profile {name}")
            adapter.validate_options(options)
            values["api_key_env"] = key_env or None
            values["api_key"] = os.getenv(key_env, "") if key_env else ""
            profiles[name] = Profile(**values)
        default = data.get("default_profile")
        if not isinstance(default, str) or default not in profiles:
            raise ValueError("default_profile must name a configured profile")
        other = {k: v for k, v in data.items() if k not in {"default_profile", "profiles"}}
        rate_limit = _rate_limit(other.pop("rate_limit", None))
        for k, v in other.items():
            if k in {"model_picker", "chat_mode", "follow_up_suggestions"}:
                if type(v) is not bool:
                    raise ValueError(f"{k} must be a boolean")
            else:
                # Zero entries disables the answer cache.
                _positive(v, k, minimum=0 if k == "answer_cache_entries" else 1)
        if other.get("max_sources", 8) > 30 or other.get("max_turns", 6) > 12:
            raise ValueError("At most 30 sources and 12 turns are supported")
        if other.get("evidence_bytes", 12000) > 24000:
            raise ValueError("Evidence budget cannot exceed 24000 bytes")
        return cls(default, profiles, rate_limit=rate_limit, **other)


def _positive(value: Any, name: str, minimum: int = 1) -> None:
    if type(value) is not int or value < minimum:
        kind = "positive" if minimum > 0 else "non-negative"
        raise ValueError(f"{name} must be a {kind} integer")


def _rate_limit(raw: Any) -> RateLimit:
    """Request limits; an empty mapping, like a missing one, leaves them off."""
    if raw is None:
        return RateLimit()
    if not isinstance(raw, dict):
        raise ValueError("rate_limit must be a mapping")
    if set(raw) - set(RateLimit.__dataclass_fields__):
        raise ValueError("Unknown rate_limit field")
    for k, v in raw.items():
        _positive(v, f"rate_limit.{k}")
    return RateLimit(**raw)


def _env_ints(
    target: dict[str, Any], fields: tuple[str, ...], prefix: str = "AI_OVERVIEW_"
) -> None:
    """Copy <prefix><FIELD> integers into target; from_dict checks their range."""
    for field_name in fields:
        name = prefix + field_name.upper()
        if name in os.environ:
            try:
                target[field_name] = int(os.environ[name])
            except ValueError:
                raise ValueError(f"{name} must be an integer") from None
