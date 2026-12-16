"""Configuration for the invoice exception desk.

All paths and model settings come from the environment. The four provider
variables in .env.example are the only place keys and provider addresses live.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


CODE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = CODE_DIR.parent


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_bool(name: str, default: bool = False) -> bool:
    value = _env(name, "1" if default else "0").lower()
    return value in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def data_dir() -> Path:
    """The data pack root. Defaults to the repository root (the pack root)."""
    configured = _env("DATA_DIR")
    path = Path(configured).expanduser() if configured else REPO_DIR
    if not path.is_absolute():
        path = (CODE_DIR / path).resolve()
    return path


@dataclass(frozen=True)
class ProviderSettings:
    name: str
    api_key: str
    base_url: str

    @property
    def available(self) -> bool:
        return bool(self.api_key and self.base_url)


def providers() -> dict[str, ProviderSettings]:
    """Provider settings come only from the four variables in .env.example."""
    groq_base = _env("GROQ_BASE_URL").rstrip("/")
    gemini_base = _env("GEMINI_BASE_URL").rstrip("/")
    return {
        "groq": ProviderSettings(
            name="groq",
            api_key=_env("GROQ_API_KEY"),
            base_url=groq_base + "/openai/v1" if groq_base else "",
        ),
        "gemini": ProviderSettings(
            name="gemini",
            api_key=_env("GEMINI_API_KEY"),
            base_url=gemini_base + "/v1beta/openai/" if gemini_base else "",
        ),
    }


@dataclass(frozen=True)
class RoleModel:
    provider: str
    model: str
    temperature: float
    max_tokens: int


DEFAULT_ORCHESTRATOR = {
    "groq": "openai/gpt-oss-120b",
    "gemini": "gemini-2.5-flash",
}
DEFAULT_SPECIALIST = {
    "groq": "openai/gpt-oss-20b",
    "gemini": "gemini-2.5-flash",
}


def _pick_provider(preferred: str, available: dict[str, ProviderSettings]) -> str:
    preferred = preferred.lower().strip()
    if preferred in {"groq", "gemini"} and available[preferred].available:
        return preferred
    for name in ("groq", "gemini"):
        if available[name].available:
            return name
    return "mock"


def resolve_role_model(role: str, available: dict[str, ProviderSettings] | None = None) -> RoleModel:
    """Resolve the model for 'orchestrator' or 'specialist'.

    LLM_MODE can force mock/groq/gemini. In auto mode we use the configured
    provider when its key exists, otherwise the other provider, otherwise mock.
    """
    available = available or providers()
    mode = _env("LLM_MODE", "auto").lower()
    if mode == "mock":
        return RoleModel("mock", "deterministic-offline", 0.0, 1200)
    if mode in {"groq", "gemini"}:
        provider = mode
        if not available[provider].available:
            provider = _pick_provider("auto", available)
    else:
        provider = _pick_provider(_env(f"{role.upper()}_PROVIDER", "groq" if role == "orchestrator" else "gemini"), available)

    if provider == "mock":
        return RoleModel("mock", "deterministic-offline", 0.0, 1200)

    defaults = DEFAULT_ORCHESTRATOR if role == "orchestrator" else DEFAULT_SPECIALIST
    default_model = defaults.get(provider) or defaults["groq"]
    model = _env(f"{role.upper()}_MODEL") or default_model
    temperature = _env_float(f"{role.upper()}_TEMPERATURE", 0.1)
    max_tokens = _env_int(f"{role.upper()}_MAX_TOKENS", 2400)
    return RoleModel(provider, model, temperature, max_tokens)


def llm_timeout() -> float:
    return _env_float("LLM_TIMEOUT_SECONDS", 60.0)


def llm_max_retries() -> int:
    return max(1, _env_int("LLM_MAX_RETRIES", 3))


def agent_max_retries() -> int:
    return max(0, _env_int("AGENT_MAX_RETRIES", 2))


def approval_mode() -> str:
    """'auto' saves immediately; 'human' pauses runs that need approval."""
    return _env("APPROVAL_MODE", "human").lower()


def parallel_specialists() -> bool:
    return _env_bool("PARALLEL_SPECIALISTS", True)


def log_prompts() -> bool:
    return _env_bool("LOG_PROMPTS", False)


def cache_enabled() -> bool:
    return _env_bool("LLM_CACHE", True)


def runs_dir() -> Path:
    return CODE_DIR / "runs"


def logs_dir() -> Path:
    return CODE_DIR / "logs"


def cache_dir() -> Path:
    return CODE_DIR / ".cache" / "llm"


def mock_system_dir() -> Path:
    return REPO_DIR / "mock_system"
