"""Policy and runtime configuration loading. All business rules live in YAML."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_POLICIES_DIR = PACKAGE_ROOT / "policies"


def _telegram_env_from_files() -> dict[str, str]:
    """Read ILDE_TELEGRAM_* values from env.txt (visible, preferred) and .env in the
    working directory. Real environment variables always take precedence."""
    values: dict[str, str] = {}
    for name in (".env", "env.txt"):
        path = Path(name)
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            if key.startswith("ILDE_TELEGRAM_"):
                values[key] = value.strip().strip('"').strip("'")
    return values


class PolicyError(RuntimeError):
    """Raised when a policy file is missing, malformed, or violates a hard rule."""


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise PolicyError(f"Policy file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:  # pragma: no cover - defensive
        raise PolicyError(f"Invalid YAML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise PolicyError(f"Policy file must contain a mapping: {path}")
    return data


@dataclass
class Policies:
    """Loaded, read-only view of every policy file."""

    services: dict[str, Any]
    targeting: dict[str, Any]
    qualification: dict[str, Any]
    discovery: dict[str, Any]
    policies_dir: Path
    extra_sources: dict[str, Any] = field(default_factory=dict)

    # ── services ─────────────────────────────────────────────
    @property
    def service_list(self) -> list[dict[str, Any]]:
        return list(self.services.get("services", []))

    @property
    def service_ids(self) -> list[str]:
        return [str(s["id"]) for s in self.service_list]

    def service_by_id(self, service_id: str | None) -> dict[str, Any] | None:
        for svc in self.service_list:
            if svc.get("id") == service_id:
                return svc
        return None

    def service_keywords(self) -> dict[str, list[str]]:
        """Return {keyword_lower: service_id} for all languages."""
        mapping: dict[str, list[str]] = {}
        for svc in self.service_list:
            sid = str(svc["id"])
            for words in (svc.get("keywords") or {}).values():
                for word in words or []:
                    key = str(word).strip().lower()
                    if key:
                        mapping.setdefault(key, [])
                        if sid not in mapping[key]:
                            mapping[key].append(sid)
        return mapping

    def service_keys_by_id(self) -> dict[str, list[str]]:
        """Return {service_id: [keywords...]} flattened across languages."""
        out: dict[str, list[str]] = {sid: [] for sid in self.service_ids}
        for word, sids in self.service_keywords().items():
            for sid in sids:
                out[sid].append(word)
        return out

    # ── markets / scope ──────────────────────────────────────
    @property
    def allowed_countries(self) -> set[str]:
        return {c.upper() for c in self.targeting.get("markets", {}).get("allowed_country_codes", [])}

    @property
    def excluded_countries(self) -> set[str]:
        return {c.upper() for c in self.targeting.get("markets", {}).get("excluded_country_codes", [])}

    @property
    def allowed_languages(self) -> set[str]:
        langs = self.targeting.get("languages", {})
        return {str(x).lower() for x in (list(langs.get("preferred", [])) + list(langs.get("allowed", [])))}

    @property
    def preferred_languages(self) -> list[str]:
        return [str(x).lower() for x in self.targeting.get("languages", {}).get("preferred", [])]

    @property
    def excluded_languages(self) -> set[str]:
        return {str(x).lower() for x in self.targeting.get("markets", {}).get("excluded_languages", [])}

    @property
    def excluded_source_domains(self) -> set[str]:
        """Flat set of domains from every excluded_sources category + explicit domains."""
        out: set[str] = set()
        excluded = self.targeting.get("excluded_sources", {}) or {}
        for key, values in excluded.items():
            if isinstance(values, list):
                for value in values:
                    if value:
                        out.add(str(value).lower().strip().removeprefix("www."))
        scope_domains = self.targeting.get("scope", {}).get("excluded_domains", []) or []
        out.update(str(x).lower().strip().removeprefix("www.") for x in scope_domains)
        return out

    def excluded_source_categories(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        excluded = self.targeting.get("excluded_sources", {}) or {}
        for key, values in excluded.items():
            if isinstance(values, list):
                out[key] = {str(v).lower().strip().removeprefix("www.") for v in values if v}
        return out

    # ── qualification shortcuts ──────────────────────────────
    @property
    def thresholds(self) -> dict[str, Any]:
        return self.qualification.get("thresholds", {}) or {}

    @property
    def scoring(self) -> dict[str, Any]:
        return self.qualification.get("scoring", {}) or {}

    @property
    def exclusion_patterns(self) -> dict[str, list[str]]:
        raw = self.qualification.get("exclusions", {}) or {}
        return {k: [str(p) for p in (v or [])] for k, v in raw.items()}

    @property
    def ai_config(self) -> dict[str, Any]:
        return self.qualification.get("ai", {}) or {}

    @property
    def freshness(self) -> dict[str, Any]:
        return self.targeting.get("freshness", {}) or {}

    def summary(self) -> dict[str, Any]:
        return {
            "services": self.service_ids,
            "allowed_countries": sorted(self.allowed_countries),
            "excluded_countries": sorted(self.excluded_countries),
            "excluded_source_domains": sorted(self.excluded_source_domains),
            "excluded_languages": sorted(self.excluded_languages),
            "max_age_days": self.freshness.get("max_age_days"),
            "policy_version": self.qualification.get("version"),
        }


def load_policies(policies_dir: str | Path | None = None) -> Policies:
    base = Path(policies_dir or os.getenv("ILDE_POLICIES_DIR") or DEFAULT_POLICIES_DIR).resolve()
    services = _read_yaml(base / "services.yaml")
    targeting = _read_yaml(base / "targeting.yaml")
    qualification = _read_yaml(base / "qualification.yaml")
    discovery = _read_yaml(base / "discovery.yaml")

    # Hard safety rule: the services must be declared explicitly in services.yaml.
    ids = [str(s.get("id")) for s in services.get("services", [])]
    if not ids:
        raise PolicyError("services.yaml defines no services")
    if len(ids) != len(set(ids)):
        raise PolicyError("services.yaml contains duplicate service ids")
    # Hard rule of the task: exactly three services, no fourth one.
    if len(ids) != 3:
        raise PolicyError(
            f"services.yaml defines {len(ids)} services; exactly 3 are allowed "
            "(ai_agents, business_automation, web_ecommerce) and no fourth service"
        )

    extra_path = base / "sources.yaml"
    extra = _read_yaml(extra_path) if extra_path.exists() else {}
    return Policies(
        services=services,
        targeting=targeting,
        qualification=qualification,
        discovery=discovery,
        policies_dir=base,
        extra_sources=extra,
    )


@dataclass
class Settings:
    """Runtime settings from environment variables. No secrets are hard-coded."""

    mode: str = "local"
    database_url: str = "sqlite+aiosqlite:///./data/ilde.db"
    bus_mode: str = "memory"
    nats_url: str = "nats://localhost:4222"
    opensearch_url: str = ""
    opensearch_index: str = "ilde_documents"
    searxng_url: str = ""
    common_crawl_index: str = "https://index.commoncrawl.org"
    cdx_server: str = "https://web.archive.org/cdx/search/cdx"
    use_urlfrontier: bool = False
    urlfrontier_target: str = "localhost:7071"
    crawl_user_agent: str = "ILDE-Crawler/1.0 (+https://ilde.local/bot; polite research crawler)"
    http_timeout: float = 20.0
    lease_seconds: int = 300
    use_httpx_cli: bool = False
    httpx_bin: str = "httpx"
    tika_url: str = ""
    rsshub_url: str = ""
    ai_enabled: bool = True
    reranker_base_url: str = ""
    reranker_model: str = "Qwen/Qwen3-Reranker-8B"
    llm_base_url: str = ""
    llm_model: str = "Qwen/Qwen4-35B-A3B"
    llm_api_key: str = ""
    rerank_top_k: int = 25
    ai_min_score: float = 0.55
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    fastembed_cache: str = ""
    api_host: str = "0.0.0.0"
    api_port: int = 8080
    log_level: str = "INFO"
    connector_secrets: str = "{}"
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_notify_statuses: str = "qualified"
    telegram_api_base: str = "https://api.telegram.org"
    report_path: str = "data/opportunities.html"
    policies_dir: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        env: Any = {**_telegram_env_from_files(), **os.environ}

        def flag(name: str, default: bool) -> bool:
            raw = env.get(name)
            if raw is None:
                return default
            return raw.strip().lower() in ("1", "true", "yes", "on")

        return cls(
            mode=env.get("ILDE_MODE", "local").lower(),
            database_url=env.get("ILDE_DATABASE_URL", "sqlite+aiosqlite:///./data/ilde.db"),
            bus_mode=env.get("ILDE_BUS_MODE", "memory").lower(),
            nats_url=env.get("ILDE_NATS_URL", "nats://localhost:4222"),
            opensearch_url=env.get("ILDE_OPENSEARCH_URL", ""),
            opensearch_index=env.get("ILDE_OPENSEARCH_INDEX", "ilde_documents"),
            searxng_url=env.get("ILDE_SEARXNG_URL", ""),
            common_crawl_index=env.get("ILDE_COMMON_CRAWL_INDEX", "https://index.commoncrawl.org"),
            cdx_server=env.get("ILDE_CDX_SERVER", "https://web.archive.org/cdx/search/cdx"),
            use_urlfrontier=flag("ILDE_USE_URLFRONTIER", False),
            urlfrontier_target=env.get("ILDE_URLFRONTIER_TARGET", "localhost:7071"),
            crawl_user_agent=env.get("ILDE_CRAWL_USER_AGENT", "ILDE-Crawler/1.0 (+https://ilde.local/bot; polite research crawler)"),
            http_timeout=float(env.get("ILDE_HTTP_TIMEOUT", "20")),
            lease_seconds=int(env.get("ILDE_LEASE_SECONDS", "300")),
            use_httpx_cli=flag("ILDE_USE_HTTPX_CLI", False),
            httpx_bin=env.get("ILDE_HTTPX_BIN", "httpx"),
            tika_url=env.get("ILDE_TIKA_URL", ""),
            rsshub_url=env.get("ILDE_RSSHUB_URL", ""),
            ai_enabled=flag("ILDE_AI_ENABLED", True),
            reranker_base_url=env.get("ILDE_RERANKER_BASE_URL", ""),
            reranker_model=env.get("ILDE_RERANKER_MODEL", "Qwen/Qwen3-Reranker-8B"),
            llm_base_url=env.get("ILDE_LLM_BASE_URL", ""),
            llm_model=env.get("ILDE_LLM_MODEL", "Qwen/Qwen4-35B-A3B"),
            llm_api_key=env.get("ILDE_LLM_API_KEY", ""),
            rerank_top_k=int(env.get("ILDE_RERANK_TOP_K", "25")),
            ai_min_score=float(env.get("ILDE_AI_MIN_SCORE", "0.55")),
            embedding_model=env.get("ILDE_EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5"),
            fastembed_cache=env.get("ILDE_FASTEMBED_CACHE", ""),
            api_host=env.get("ILDE_API_HOST", "0.0.0.0"),
            api_port=int(env.get("ILDE_API_PORT", "8080")),
            log_level=env.get("ILDE_LOG_LEVEL", "INFO").upper(),
            connector_secrets=env.get("ILDE_CONNECTOR_SECRETS", "{}"),
            telegram_bot_token=env.get("ILDE_TELEGRAM_BOT_TOKEN", ""),
            telegram_chat_id=env.get("ILDE_TELEGRAM_CHAT_ID", ""),
            telegram_notify_statuses=env.get("ILDE_TELEGRAM_NOTIFY_STATUSES", "qualified"),
            telegram_api_base=env.get("ILDE_TELEGRAM_API_BASE", "https://api.telegram.org"),
            report_path=env.get("ILDE_REPORT_PATH", "data/opportunities.html"),
            policies_dir=env.get("ILDE_POLICIES_DIR", ""),
        )
