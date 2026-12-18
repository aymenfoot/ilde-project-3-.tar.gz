from ilde.config import load_policies
from ilde.scope import (
    discovery_scope_ok,
    excluded_category_for,
    is_excluded_domain,
    is_excluded_country,
    is_language_allowed,
    is_market_allowed,
    market_from_domain,
)


def test_exactly_three_services(policies):
    assert policies.service_ids == [
        "ai_agents",
        "business_automation",
        "web_ecommerce",
    ]
    assert len(policies.service_list) == 3
    keys = policies.service_keys_by_id()
    assert "website" in keys["web_ecommerce"]
    assert "booking system" in keys["business_automation"]
    assert "chatbot" in keys["ai_agents"]
    # Every service carries keywords in every policy language.
    for svc in policies.service_list:
        assert len(svc["keywords"]) >= 12, svc["id"]


def test_market_and_language_policy(policies):
    assert is_market_allowed("US", policies)
    assert is_market_allowed("CA", policies)
    assert is_market_allowed("DE", policies)
    assert is_market_allowed("CH", policies)
    assert not is_market_allowed("SA", policies)
    assert not is_market_allowed("AE", policies)
    assert not is_market_allowed("EG", policies)
    assert is_excluded_country("EG", policies)
    assert not is_excluded_country("DE", policies)
    assert is_language_allowed("en", policies)
    assert is_language_allowed("de", policies)
    assert not is_language_allowed("ar", policies)
    assert "NO" in policies.allowed_countries  # Norwegian code must stay a string, not YAML bool
    assert "no" in policies.allowed_languages
    assert "no" in policies.service_list[0]["keywords"]  # Norwegian keywords parsed correctly


def test_excluded_sources(policies):
    for url in (
        "https://www.upwork.com/freelance-jobs/abc",
        "https://fiverr.com/gig/123",
        "https://www.freelancer.com/projects/x",
        "https://toptal.com/developers",
    ):
        assert is_excluded_domain(url, policies), url
        assert excluded_category_for(url, policies) == "freelance_marketplaces"
    assert not is_excluded_domain("https://cafe-x.us/contact", policies)


def test_discovery_scope_rules(policies):
    ok, market, reason = discovery_scope_ok("https://shop.de", policies)
    assert ok and market == "DE" and reason == "allowed_tld"
    ok, market, reason = discovery_scope_ok("https://cafe-x.com", policies)
    assert ok and market is None and reason == "market_unconfirmed"
    ok, _, reason = discovery_scope_ok("https://shop.sa", policies)
    assert not ok and reason == "excluded_market_tld"
    ok, _, reason = discovery_scope_ok("https://www.fiverr.com/gigs", policies)
    assert not ok and reason.startswith("excluded_source")
    assert market_from_domain("https://restaurant.fr/menu", policies) == "FR"


def test_policy_thresholds_present(policies):
    t = policies.thresholds
    for key in ("prescreen_min_keyword_hits", "rerank_min_score", "qualified_min_confidence", "qualified_min_quality", "llm_max_items_per_run"):
        assert key in t
    weights = policies.scoring["weights"]
    assert abs(sum(weights.values()) - 1.0) < 1e-6
    assert policies.ai_config["tier_order"] == ["lingua", "flashtext", "fastembed", "qwen3_reranker_8b", "qwen4_35b_a3b"]
