"""Shared pytest fixtures."""
import pytest

DEMO_ENDPOINTS_FLAG = "ATLAS_ENABLE_DEMO_ENDPOINTS"


@pytest.fixture
def enable_demo_endpoints(monkeypatch):
    """Opt a test into the local-only demo routes, which are off by default."""
    monkeypatch.setenv(DEMO_ENDPOINTS_FLAG, "true")
