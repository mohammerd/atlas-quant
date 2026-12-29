from __future__ import annotations

import pytest
from pydantic import ValidationError

from atlas_quant.api.settings import Settings


def test_shared_market_data_redis_url_accepts_secure_redis_endpoint():
    settings = Settings(
        environment="test",
        market_data_redis_url="rediss://cache.example.test:6379/0",
    )

    assert settings.market_data_redis_url_value == "rediss://cache.example.test:6379/0"


@pytest.mark.parametrize(
    "value",
    [
        "https://cache.example.test",
        "redis:///missing-host",
        "redis://cache.example.test#fragment",
    ],
)
def test_shared_market_data_redis_url_rejects_invalid_scheme_or_host(value):
    with pytest.raises(ValidationError, match="ATLAS_MARKET_DATA_REDIS_URL"):
        Settings(environment="test", market_data_redis_url=value)


def test_shared_market_data_redis_url_is_optional_for_existing_deployments():
    settings = Settings(environment="test")

    assert settings.market_data_redis_url_value is None
