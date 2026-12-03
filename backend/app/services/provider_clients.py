"""SDK clients for text, rewriting and optional vision requests."""
from backend.app.config import settings
from backend.app.core.product_identity import PRODUCT


def allowed_providers(*, case_sensitive: bool = False) -> set[str]:
    names = {name.strip() for name in settings.LLM_ALLOWED_PROVIDERS.split(",")}
    if not case_sensitive:
        names = {name.lower() for name in names}
    return names & {"groq", "gemini", "openrouter"}


def groq_client(api_key: str, timeout: float):
    from groq import Groq
    return Groq(api_key=api_key, timeout=timeout, max_retries=0)


OPENROUTER_HEADERS = {"HTTP-Referer": PRODUCT["website"], "X-Title": PRODUCT["name"]}


def compatible_client(api_key: str, base_url: str, timeout: float, headers=None):
    from openai import OpenAI
    return OpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=0,
                  default_headers=headers)


def openrouter_text_client(api_key: str, timeout: float):
    return compatible_client(api_key, settings.OPENROUTER_BASE_URL, timeout, OPENROUTER_HEADERS)
