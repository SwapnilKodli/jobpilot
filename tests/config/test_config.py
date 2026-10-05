from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from jobpilot.config.loader import load_config, load_search_profiles, read_yaml
from jobpilot.config.models import AtsType, SourcesConfig
from jobpilot.config.settings import AppSettings, DashboardSettings, LLMSettings, load_settings
from jobpilot.domain.errors import ConfigError
from jobpilot.scoring.config import ScoringConfig

ROOT = Path(__file__).resolve().parents[2]


def test_repository_config_loads() -> None:
    bundle = load_config(ROOT)
    assert bundle.settings.llm.enabled is False
    assert bundle.settings.dashboard.host == "127.0.0.1"
    assert set(bundle.search_profiles) == {"product-fde-2027", "swe-2027", "ai-ml-data-2027"}
    assert not bundle.sources.is_enabled("manual")  # an import flow, not a discovery source
    assert not bundle.sources.is_enabled("adzuna")
    assert bundle.scoring.skill_aliases["js"] == "javascript"
    assert "c++" in bundle.scoring.skill_vocabulary
    assert "rest" not in bundle.scoring.skill_vocabulary  # ordinary English word
    assert bundle.settings.orchestrator.retry.max_attempts >= 1


def test_env_overrides_yaml(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOBPILOT_LOGGING__LEVEL", "DEBUG")
    settings = load_settings(ROOT / "config" / "settings.yaml")
    assert settings.logging.level == "DEBUG"


def test_secret_env_vars_do_not_break_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOBPILOT_SECRET__ADZUNA__APP_KEY", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "y")
    assert load_settings(ROOT / "config" / "settings.yaml").llm.provider == "none"


def test_settings_contain_no_secret_values() -> None:
    dumped = str(AppSettings().model_dump())
    assert "api_key_secret" in dumped  # a name, not a value
    assert "sk-" not in dumped


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "example.com"])  # noqa: S104
def test_dashboard_must_be_loopback(host: str) -> None:
    with pytest.raises(ValidationError, match="loopback"):
        DashboardSettings(host=host)


def test_llm_enabled_requires_provider() -> None:
    with pytest.raises(ValidationError):
        LLMSettings(enabled=True)
    assert LLMSettings(enabled=True, provider="anthropic", writing_model="m").enabled


def test_sources_registry_validation() -> None:
    cfg = SourcesConfig.model_validate(
        {
            "sources": {"greenhouse": {"enabled": True}},
            "companies": [
                {"name": "Acme Pvt Ltd", "boards": [{"ats": "greenhouse", "board": "acme"}]},
                {"name": "Beta", "boards": [{"ats": "lever", "board": "beta"}], "tier": 4},
            ],
            "watchlists": {"core": ["Acme", "beta"]},
        }
    )
    assert [c.name for c, _ in cfg.boards_for(AtsType.GREENHOUSE)] == ["Acme Pvt Ltd"]
    assert [c.name for c in cfg.watchlist("core")] == ["Acme Pvt Ltd", "Beta"]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"companies": [{"name": "Acme"}, {"name": "ACME Inc."}]}, "duplicate company"),
        (
            {
                "companies": [
                    {"name": "A", "boards": [{"ats": "lever", "board": "x"}]},
                    {"name": "B", "boards": [{"ats": "lever", "board": "X"}]},
                ]
            },
            "listed twice",
        ),
        ({"watchlists": {"w": ["Ghost"]}}, "unknown company"),
        ({"companies": [{"name": "A", "boards": [{"ats": "workday", "board": "a"}]}]}, "ats"),
        ({"companies": [{"name": "A", "boards": [{"ats": "lever", "board": "../etc"}]}]}, "board"),
        ({"sources": {"Bad Key": {}}}, "invalid key"),
        ({"companies": [{"name": "A", "tier": 9}]}, "tier"),
    ],
)
def test_sources_registry_rejects(data: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        SourcesConfig.model_validate(data)


def test_scoring_config_hash_changes_with_weights() -> None:
    a = ScoringConfig()
    b = ScoringConfig.model_validate({"weights": {"skill_match": 30}})
    assert a.config_hash == ScoringConfig().config_hash
    assert a.config_hash != b.config_hash


def test_scoring_rejects_bad_config() -> None:
    with pytest.raises(ValidationError):
        ScoringConfig.model_validate(
            {"weights": dict.fromkeys(ScoringConfig().weights.model_dump(), 0)}
        )
    with pytest.raises(ValidationError):
        ScoringConfig.model_validate({"unknown": 1})


def test_search_profile_name_must_match_file(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text("name: b\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="must match"):
        load_search_profiles(tmp_path)


def test_read_yaml_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="missing"):
        read_yaml(tmp_path / "nope.yaml", required=True)
    bad = tmp_path / "bad.yaml"
    bad.write_text("- a list\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="mapping"):
        read_yaml(bad, required=True)


def test_unknown_role_in_search_profile_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "config" / "search_profiles").mkdir(parents=True)
    (tmp_path / "config" / "settings.yaml").write_text("{}", encoding="utf-8")
    (tmp_path / "config" / "search_profiles" / "x.yaml").write_text(
        "name: x\nroles: [astronaut]\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="astronaut"):
        load_config(tmp_path)
