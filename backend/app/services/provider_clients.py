"""SDK clients for text, rewriting, vision and web-search requests.

Every client leaves through the proxy of OUTBOUND_HTTP_PROXY_URL when one is configured, and is refused when
SSRF_REQUIRE_PROXY is on without one: in production the backend has no other route to the internet.
"""
import os

from backend.app.config import settings
from backend.app.core.product_identity import PRODUCT
from backend.app.security.ssrf_protection import OutboundProxyError, proxy_for


def allowed_providers(*, case_sensitive: bool = False) -> set[str]:
    names = {name.strip() for name in settings.LLM_ALLOWED_PROVIDERS.split(",")}
    if not case_sensitive:
        names = {name.lower() for name in names}
    return names & {"groq", "gemini", "openrouter"}


def _http_client(sdk, url: str):
    """The SDK's own default HTTP client (same limits and redirects) with the proxy set, or None to let the SDK
    build its usual one. Groq uses httpx and OpenAI httpx2, so the class must come from the SDK itself."""
    proxy = proxy_for(url)
    return sdk.DefaultHttpxClient(proxy=proxy) if proxy else None


def groq_client(api_key: str, timeout: float):
    import groq
    return groq.Groq(api_key=api_key, timeout=timeout, max_retries=0,
                     http_client=_http_client(groq, "https://api.groq.com"))


OPENROUTER_HEADERS = {"HTTP-Referer": PRODUCT["website"], "X-Title": PRODUCT["name"]}


def compatible_client(api_key: str, base_url: str, timeout: float, headers=None):
    import openai
    return openai.OpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=0,
                         default_headers=headers, http_client=_http_client(openai, base_url))


def openrouter_text_client(api_key: str, timeout: float):
    return compatible_client(api_key, settings.OPENROUTER_BASE_URL, timeout, OPENROUTER_HEADERS)


def gemini_sdk(api_key: str):
    """The Gemini SDK configured for this key (process-wide: use it while holding gemini_key_gate).

    The SDK speaks gRPC and has no proxy option. gRPC reads grpc_proxy when it opens a channel and hands the host
    name to the proxy unresolved; nothing else reads these two variables. no_grpc_proxy names no real host: when
    it is unset, gRPC follows the host's no_proxy and could connect directly."""
    import google.generativeai as genai
    proxy = proxy_for("https://generativelanguage.googleapis.com")
    if proxy:
        if not proxy.lower().startswith("http://"):
            raise OutboundProxyError("Gemini needs an http:// outbound proxy; gRPC ignores any other kind.")
        if os.environ.get("grpc_proxy") != proxy:
            os.environ["no_grpc_proxy"] = "no-exceptions.invalid"
            os.environ["grpc_proxy"] = proxy
    genai.configure(api_key=api_key)
    return genai


def tavily_client(api_key: str):
    from tavily import TavilyClient
    proxy = proxy_for("https://api.tavily.com")
    return TavilyClient(api_key=api_key, proxies={"http": proxy, "https": proxy} if proxy else None)
