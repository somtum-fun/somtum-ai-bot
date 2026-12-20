from __future__ import annotations

import os
from dataclasses import dataclass
from openai import AsyncAzureOpenAI, AsyncOpenAI


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    env_key: str
    base_url: str | None
    default_model: str


PROVIDERS: dict[str, ProviderSpec] = {
    "gemini": ProviderSpec(
        name="gemini",
        env_key="GEMINI_API_KEY",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        default_model="gemini-4-hydrogen",
    ),
    "openai": ProviderSpec(
        name="openai",
        env_key="OPENAI_API_KEY",
        base_url=None,
        default_model="gpt-4.1-mini",
    ),
    "deepseek": ProviderSpec(
        name="deepseek",
        env_key="DEEPSEEK_API_KEY",
        base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
    ),
    "azure": ProviderSpec(
        name="azure",
        env_key="AZURE_OPENAI_API_KEY",
        base_url=None,
        default_model=os.getenv("AZURE_OPENAI_DEPLOYMENT", "gpt-4.1-mini"),
    ),
    "openrouter": ProviderSpec(
        name="openrouter",
        env_key="OPENROUTER_API_KEY",
        base_url="https://openrouter.ai/api/v1",
        default_model="google/gemini-2.5-flash",
    ),
}


class LLMRouter:
    """Hybrid OpenAI-compatible router supporting Gemini, OpenAI, DeepSeek, Azure AI, and OpenRouter."""

    def __init__(self) -> None:
        self.provider: str = os.getenv("AI_PROVIDER", "gemini").strip().lower()
        if self.provider not in PROVIDERS:
            raise ValueError(f"Unsupported AI_PROVIDER '{self.provider}'. Choose from: {', '.join(PROVIDERS)}")
        self.model: str = os.getenv("AI_MODEL", "").strip() or PROVIDERS[self.provider].default_model
        self._clients: dict[str, AsyncOpenAI] = {}

    def configured_providers(self) -> list[str]:
        out: list[str] = []
        for name, spec in PROVIDERS.items():
            if not os.getenv(spec.env_key, "").strip():
                continue
            if name == "azure" and not os.getenv("AZURE_OPENAI_ENDPOINT", "").strip():
                continue
            out.append(name)
        return out

    def switch(self, provider: str, model: str | None = None) -> tuple[str, str]:
        p = provider.strip().lower()
        if p not in PROVIDERS:
            raise ValueError(f"Unknown provider '{p}'. Valid: {', '.join(PROVIDERS)}")
        spec = PROVIDERS[p]
        if not os.getenv(spec.env_key, "").strip():
            raise ValueError(f"Provider '{p}' is not configured ({spec.env_key} is empty).")
        if p == "azure" and not os.getenv("AZURE_OPENAI_ENDPOINT", "").strip():
            raise ValueError("Provider 'azure' requires AZURE_OPENAI_ENDPOINT.")
        self.provider = p
        self.model = (model or "").strip() or spec.default_model
        return self.provider, self.model

    def client(self) -> AsyncOpenAI:
        if self.provider not in self._clients:
            spec = PROVIDERS[self.provider]
            api_key = os.getenv(spec.env_key, "").strip()
            if not api_key:
                raise RuntimeError(f"Missing API key env var {spec.env_key} for provider '{self.provider}'.")
            if self.provider == "azure":
                endpoint = os.getenv("AZURE_OPENAI_ENDPOINT", "").strip()
                api_version = os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21").strip()
                self._clients[self.provider] = AsyncAzureOpenAI(
                    api_key=api_key,
                    azure_endpoint=endpoint,
                    api_version=api_version,
                    timeout=25.0,
                    max_retries=0,
                )
            else:
                kwargs: dict = {"api_key": api_key, "timeout": 25.0, "max_retries": 0}
                if spec.base_url:
                    kwargs["base_url"] = spec.base_url
                self._clients[self.provider] = AsyncOpenAI(**kwargs)
        return self._clients[self.provider]
