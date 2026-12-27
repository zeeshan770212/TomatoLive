import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings

ROOT = Path(__file__).parents[2]
STRONG = "x" * 32


def test_plain_postgres_urls_use_the_installed_driver() -> None:
    for url in ("postgres://u:p@h/d", "postgresql://u:p@h/d", "postgresql+psycopg://u:p@h/d"):
        value = Settings(database_url=url).database_url.get_secret_value()
        assert value == "postgresql+psycopg://u:p@h/d"


def test_missing_setting_is_reported_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SECRET_KEY")
    with pytest.raises(ValidationError, match="jwt_secret_key"):
        Settings()


def test_validation_errors_do_not_leak_secrets() -> None:
    with pytest.raises(ValidationError) as error:
        Settings(app_env="evaluation", jwt_secret_key="short-but-secret")
    assert "short-but-secret" not in str(error.value)


@pytest.mark.parametrize(
    "bad",
    [
        {"dispatch_initial_radius_m": 9000},
        {"eta_max_minutes": 1, "eta_min_minutes": 2},
        {"app_env": "evaluation", "jwt_secret_key": "replace-with-a-secure-secret"},
        {"app_env": "evaluation", "jwt_secret_key": STRONG, "dispatch_offer_timeout_seconds": 5},
        {"app_env": "evaluation", "jwt_secret_key": STRONG, "rider_offline_seconds": 90},
        {"razorpay_key_id": "rzp_test_1"},
        {"razorpay_key_id": "rzp_live_1", "razorpay_key_secret": "x"},
        {"app_env": "production", "jwt_secret_key": STRONG, "enable_eval_endpoints": True},
        {"app_env": "production", "jwt_secret_key": STRONG, "enable_test_logins": True},
    ],
)
def test_unsafe_combinations_are_rejected(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Settings(**bad)


def test_evaluation_settings_are_accepted() -> None:
    Settings(app_env="evaluation", jwt_secret_key=STRONG, enable_eval_endpoints=True)


def test_env_example_and_document_07_match_the_settings() -> None:
    """Names and defaults drifted between documents once; this keeps them together."""
    names = {name.upper() for name in Settings.model_fields}

    example = dict(
        re.findall(r"^([A-Z_]+)=(.*)$", (ROOT / ".env.example").read_text(), re.MULTILINE)
    )
    assert set(example) - {"POSTGRES_PASSWORD"} == names

    document = (ROOT / "docs/07-deployment-testing-and-operations.md").read_text()
    table = document.split("### 7.2")[1].split("### 7.3")[0]
    documented = dict(re.findall(r"^\| `([A-Z_]+)` \| (.*?) \|", table, re.MULTILINE))
    assert set(documented) == names

    for name, field in Settings.model_fields.items():
        if isinstance(field.default, bool):
            expected = str(field.default).lower()
        elif isinstance(field.default, int | float):
            expected = f"{field.default:g}"
        else:
            continue
        assert example[name.upper()] == expected, name
        assert f"`{expected}`" in documented[name.upper()], name
