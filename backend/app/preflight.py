"""Deployment preflight: validates the backend configuration before containers are (re)started.

    python -m backend.app.preflight [--check-db] [--check-parser] [--check-providers]
                                    [--expect-staging | --expect-production]

Prints one line per check ("OK", "WARN" or "FAIL" plus the setting NAME, never a value) and exits 1 when
any check fails. scripts/staging/deploy.sh runs it inside the freshly built backend image, so a broken
.env stops the deployment before the running version is replaced.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, List, Optional
from urllib.parse import urlparse

from backend.app.config import Settings, security_settings_errors

PROVIDER_KEYS = {"groq": "GROQ_API_KEY", "gemini": "GEMINI_API_KEY", "openrouter": "OPENROUTER_API_KEY"}


@dataclass
class Report:
    lines: List[str] = field(default_factory=list)
    failed: bool = False

    def ok(self, message: str) -> None:
        self.lines.append(f"OK    {message}")

    def warn(self, message: str) -> None:
        self.lines.append(f"WARN  {message}")

    def fail(self, message: str) -> None:
        self.failed = True
        self.lines.append(f"FAIL  {message}")


def _fallback_keys(s: Settings, provider: str) -> List[str]:
    """Configured fallback keys of a provider (values are never reported, only how many there are)."""
    values = (getattr(s, f"{provider.upper()}_API_KEY_FALLBACK_{number}", "") for number in (1, 2, 3))
    return [value.strip() for value in values if value and value.strip()]


def _provider_key(s: Settings, provider: str) -> str:
    legacy = s.LLM_API_KEY if provider == "openrouter" else ""
    return getattr(s, PROVIDER_KEYS[provider], "") or legacy or next(iter(_fallback_keys(s, provider)), "")


def _eligible_models(s: Settings, provider: str) -> List[str]:
    """The models LLMService may call for a provider: the same rules as LLMService._configured_models
    (LLM_<PROVIDER>_MODELS, LLM_MODEL first for the preferred provider, ':free' models dropped unless
    LLM_ALLOW_FREE_TIER)."""
    models = [m.strip() for m in (getattr(s, f"LLM_{provider.upper()}_MODELS", "") or "").split(",") if m.strip()]
    primary = s.LLM_MODEL.strip()
    if primary and s.LLM_PROVIDER.strip().lower() == provider:
        models = [primary] + [m for m in models if m != primary]
    if not s.LLM_ALLOW_FREE_TIER:
        models = [m for m in models if ":free" not in m.lower()]
    return models


def _pricing(s: Settings) -> Optional[dict]:
    """LLM_MODEL_PRICING parsed like llm_metrics.pricing(), or None when it is set but not valid."""
    raw = (s.LLM_MODEL_PRICING or "").strip()
    if not raw:
        return {}
    try:
        return {str(name).strip(): (float(price.get("input", 0)), float(price.get("output", 0)))
                for name, price in json.loads(raw).items()}
    except Exception:
        return None


def _check_routing(s: Settings, report: Report, usable: List[str]) -> None:
    """Smart-routing settings (services/llm_routing.py): warnings only, never a deploy failure."""
    if (s.LLM_ROUTING_STRATEGY or "").strip().lower() not in ("priority", "adaptive"):
        report.warn("LLM_ROUTING_STRATEGY is not 'priority' or 'adaptive': the configured order ('priority') is used")
    prices = _pricing(s)
    if prices is None:
        report.warn("LLM_MODEL_PRICING is not valid JSON {\"provider:model\": {\"input\": x, \"output\": y}}: "
                    "all costs are reported as unknown and budgets cannot be enforced")
        prices = {}
    if (s.LLM_DAILY_BUDGET_USD > 0 or s.LLM_MONTHLY_BUDGET_USD > 0) and not prices:
        report.warn("LLM_DAILY_BUDGET_USD/LLM_MONTHLY_BUDGET_USD set without LLM_MODEL_PRICING: "
                    "no cost is known, so the budget is never reached")
    if s.LLM_REQUIRE_FREE_MODELS:
        def zero_cost(provider: str, model: str) -> bool:
            price = prices.get(f"{provider}:{model}")
            return (price is not None and price == (0.0, 0.0)) or (":free" in model.lower() and s.LLM_ALLOW_FREE_TIER)
        if not any(zero_cost(p, m) for p in usable for m in _eligible_models(s, p)):
            report.warn("LLM_REQUIRE_FREE_MODELS is True but no keyed provider has a zero-cost model "
                        "(priced 0/0 in LLM_MODEL_PRICING, or ':free' with LLM_ALLOW_FREE_TIER): every answer "
                        "would be 'unavailable'")


def check_settings(s: Settings, expect_staging: bool = False, expect_production: bool = False) -> Report:
    report = Report()
    for problem in security_settings_errors(s):
        report.fail(problem)
    if not report.failed:
        report.ok("secrets and security settings (JWT_SECRET, ADMIN_API_KEY, SUPER_ADMIN_*, origins)")

    url = urlparse(s.DATABASE_URL or "")
    if url.scheme.startswith("postgresql") and url.hostname and url.path.strip("/"):
        report.ok(f"DATABASE_URL points at host '{url.hostname}', database '{url.path.strip('/')}'")
    else:
        report.fail("DATABASE_URL must be postgresql://user:password@host:port/database")

    if not (s.SUPER_ADMIN_EMAIL and s.SUPER_ADMIN_PASSWORD):
        report.warn("SUPER_ADMIN_EMAIL/SUPER_ADMIN_PASSWORD not set: no admin is created on first start")
    elif s.SUPER_ADMIN_EMAIL:
        from email_validator import EmailNotValidError, validate_email
        try:
            validate_email(s.SUPER_ADMIN_EMAIL.strip(), check_deliverability=False)
        except EmailNotValidError:
            report.fail("SUPER_ADMIN_EMAIL must be accepted by the login email validator")

    allowed = [p.strip().lower() for p in s.LLM_ALLOWED_PROVIDERS.split(",") if p.strip()]
    unknown = [p for p in allowed if p not in PROVIDER_KEYS]
    if unknown:
        report.fail(f"LLM_ALLOWED_PROVIDERS contains unknown providers: {', '.join(unknown)}")
    usable = [p for p in allowed if p in PROVIDER_KEYS and _provider_key(s, p)]
    if usable:
        report.ok("LLM providers with a key: " + ", ".join(
            f"{p} (+{len(_fallback_keys(s, p))} fallback)" if _fallback_keys(s, p) else p for p in usable))
    else:
        report.fail("no allowed LLM provider has an API key: every answer would be 'unavailable'")
    for provider in usable:
        if not _eligible_models(s, provider):
            # The fallback chain skips such a provider without a call, so its keys never answer.
            report.warn(f"{provider} has an API key but no eligible model (LLM_{provider.upper()}_MODELS lists only "
                        "':free' models and LLM_ALLOW_FREE_TIER=False): provider fallback never reaches it")
    _check_routing(s, report, usable)
    if s.LLM_REQUEST_DEADLINE_SECONDS < 30:
        report.warn("LLM_REQUEST_DEADLINE_SECONDS below 30 s cuts off most Scholar answers")
    if s.WEB_FALLBACK_ENABLED and not s.WEB_SEARCH_API_KEY:
        report.warn("WEB_FALLBACK_ENABLED without WEB_SEARCH_API_KEY: no web evidence will be used")

    if s.ENVIRONMENT.lower() != "production":
        (report.fail if expect_staging else report.warn)(
            "ENVIRONMENT is not 'production': API docs are public and HTTPS is not enforced")
    if expect_production:
        if s.ENVIRONMENT.lower() != "production":
            report.fail("ENVIRONMENT must be 'production' on a production deployment")
        if not s.RATE_LIMIT_ENABLED:
            report.fail("RATE_LIMIT_ENABLED must be True in production")
        if not s.REDIS_URL:
            report.fail("REDIS_URL is not set: rate limits and login lockout would be per-process only")
        if s.REGISTRATION_ENABLED:
            report.warn("REGISTRATION_ENABLED is True: anyone can create an account (no e-mail verification)")
        if os.getenv("ACCESS_MODE", "open") != "open":
            report.warn("ACCESS_MODE is not 'open': the public site sits behind the staging password gate")
    if expect_staging and s.REGISTRATION_ENABLED:
        report.fail("REGISTRATION_ENABLED must be False on staging (testers get accounts from an admin)")
    if expect_staging and not s.RATE_LIMIT_ENABLED:
        report.fail("RATE_LIMIT_ENABLED must be True on staging")
    if expect_staging:
        if os.getenv("ACCESS_MODE", "") != "basic_auth":
            report.fail("ACCESS_MODE must be basic_auth on staging")
        if not os.getenv("STAGING_BASIC_AUTH_USER") or not os.getenv("STAGING_BASIC_AUTH_HASH"):
            report.fail("STAGING_BASIC_AUTH_USER and STAGING_BASIC_AUTH_HASH must be set on staging")
        if os.getenv("WEB_BIND", "127.0.0.1") != "127.0.0.1":
            report.fail("WEB_BIND must remain 127.0.0.1 during staging deployment")
    return report


def check_database(s: Settings, connect: Optional[Callable[[Settings], None]] = None) -> Report:
    report = Report()
    try:
        (connect or _connect)(s)
        report.ok("database reachable")
    except Exception as exc:  # the message may contain the host only; never the password
        report.fail(f"database not reachable ({type(exc).__name__})")
    return report


def _connect(s: Settings) -> None:
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    url = make_url(s.DATABASE_URL)
    if url.drivername == "postgresql":
        # SQLAlchemy 2.1 selects psycopg 3 for bare URLs. Match the application's
        # engine and its locked psycopg2 dependency instead of blocking deployment.
        url = url.set(drivername="postgresql+psycopg2")
    engine = create_engine(url, pool_pre_ping=True, hide_parameters=True,
                           connect_args={"connect_timeout": s.DATABASE_CONNECT_TIMEOUT})
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    finally:
        engine.dispose()


_CHECK_FAILURES = {
    "unreachable": "no connection (check egress-proxy, its allowlist and the server's DNS)",
    "timeout": "no reply in time",
    "provider_outage": "provider outage (server error)",
    "auth_rejected": "API key rejected",
    "insufficient_credits": "no credit left",
    "rate_limited": "throttled",
    "invalid_response": "unexpected reply",
}


def check_providers() -> Report:
    """Can this image reach the AI providers that answers depend on? Calls only endpoints without a charge (model
    lists), with the application's own clients, proxy, keys and models, and follows its fallback order: one
    provider that can answer is enough, the others are warnings."""
    from backend.app.services.llm_health import check_provider
    from backend.app.services.llm_service import llm_service

    report = Report()
    chain = [p for p in llm_service._provider_order(regeneration_index=0)
             if llm_service._has_api_key(p) and getattr(llm_service, f"{p.upper()}_MODELS", [])]
    if not chain:
        report.fail("no allowed LLM provider has both an API key and an eligible model")
        return report
    with ThreadPoolExecutor(max_workers=len(chain)) as pool:
        checks = list(pool.map(check_provider, chain))

    working, throttled, problems = [], [], []
    for provider, check in zip(chain, checks):
        statuses = [key["status"] for key in check["keys"]]
        offered = check["models"].values()
        failures = ", ".join(_CHECK_FAILURES.get(status, status) for status in sorted(set(statuses) - {"ok"}))
        if "ok" in statuses and any(offered):
            working.append(provider)
            if failures:
                problems.append(f"{provider}: {statuses.count('ok')} of {len(statuses)} keys work; {failures}")
        elif "ok" in statuses:
            problems.append(f"{provider}: offers none of the configured models (LLM_{provider.upper()}_MODELS)")
        else:
            if "rate_limited" in statuses:
                throttled.append(provider)
            problems.append(f"{provider}: {failures}")
    for problem in problems:
        report.warn(problem)
    if working:
        report.ok("LLM providers reachable and signed in: " + ", ".join(working))
    elif throttled:
        report.warn("no LLM provider is free right now; reachable but throttled: " + ", ".join(throttled))
    else:
        report.fail("no configured LLM provider can answer: every answer would be 'unavailable'")
    return report


def check_web_search(s: Settings) -> Report:
    """Web evidence is optional, so this only warns. The request carries no key: Tavily documents no free endpoint
    that checks one, and any HTTP reply already proves the route."""
    from backend.app.security.safe_http import SafeHttpError, safe_http
    from backend.app.security.ssrf_protection import OutboundPolicy

    report = Report()
    if not s.WEB_FALLBACK_ENABLED or s.WEB_SEARCH_API_KEY.strip().lower() in ("", "disabled", "none", "off"):
        return report
    status = 200
    try:
        safe_http(OutboundPolicy("tavily", ("api.tavily.com",), 65536, 8.0)).get_bytes("https://api.tavily.com/search")
    except SafeHttpError as exc:
        status = exc.status_code
    if status is None:
        report.warn("web search (Tavily): " + _CHECK_FAILURES["unreachable"])
    elif status >= 500:
        report.warn("web search (Tavily): " + _CHECK_FAILURES["provider_outage"])
    else:
        report.ok("web search (Tavily) reachable; its API key is not checked")
    return report


def main(argv: Optional[List[str]] = None, settings_factory: Callable[[], Settings] = Settings) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check-db", action="store_true", help="also connect to DATABASE_URL")
    parser.add_argument("--check-parser", action="store_true", help="exercise required parser containment using synthetic text")
    parser.add_argument("--check-providers", action="store_true",
                        help="also contact the configured AI providers through the outbound proxy (no charge)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--expect-staging", action="store_true",
                      help="require production mode, closed sign-up and rate limits")
    mode.add_argument("--expect-production", action="store_true",
                      help="require production mode, rate limits and a shared Redis store")
    args = parser.parse_args(argv)
    s = settings_factory()
    report = check_settings(s, expect_staging=args.expect_staging, expect_production=args.expect_production)
    if args.check_db:
        db_report = check_database(s)
        report.lines.extend(db_report.lines)
        report.failed = report.failed or db_report.failed
    if args.check_parser:
        try:
            if not s.PARSER_PROCESS_ISOLATION or not s.PARSER_REQUIRE_OS_SANDBOX:
                raise ValueError("Parser isolation must be enabled")
            from backend.app.services.parser_isolation import parse
            result = parse("document", filename="preflight.txt", data=b"Synthetic parser preflight")
            if result["text"] != "Synthetic parser preflight":
                raise ValueError("Parser output mismatch")
            report.ok("isolated document parser")
        except Exception as exc:
            report.fail(f"isolated document parser unavailable ({type(exc).__name__})")
    if args.check_providers:
        for provider_report in (check_providers(), check_web_search(s)):
            report.lines.extend(provider_report.lines)
            report.failed = report.failed or provider_report.failed
    for line in report.lines:
        print(line)
    print("PREFLIGHT FAILED" if report.failed else "PREFLIGHT PASSED")
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
