import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_default_mode(monkeypatch):
    monkeypatch.delenv("GATEWAY_EXECUTION_MODE", raising=False)
    assert Settings(_env_file=None).execution_mode == "mock"


def test_rejects_live_mode(monkeypatch):
    monkeypatch.setenv("GATEWAY_EXECUTION_MODE", "live")
    with pytest.raises(ValidationError, match="execution_mode"):
        Settings(_env_file=None)
