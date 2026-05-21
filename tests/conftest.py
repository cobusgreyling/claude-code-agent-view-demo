"""Pytest fixtures pointing the app at samples/.claude.

Sets AGENT_VIEW_CLAUDE_HOME and AGENT_VIEW_STALE_MS before agent_view_web is
imported so that module-level constants pick up the test config.
"""

import importlib
import shutil
from pathlib import Path

import pytest

SAMPLES = Path(__file__).resolve().parent.parent / "samples" / ".claude"


@pytest.fixture
def claude_home(tmp_path: Path) -> Path:
    """Copy the samples/.claude tree into tmp_path so tests can mutate freely."""
    dst = tmp_path / ".claude"
    shutil.copytree(SAMPLES, dst)
    return dst


@pytest.fixture
def app_modules(claude_home, monkeypatch):
    """Reload the app and state modules so they see the test env vars."""
    monkeypatch.setenv("AGENT_VIEW_CLAUDE_HOME", str(claude_home))
    # Disable stale demotion so the "active" sample stays "working".
    monkeypatch.setenv("AGENT_VIEW_STALE_MS", str(10 ** 12))
    monkeypatch.delenv("AGENT_VIEW_TOKEN", raising=False)
    import agent_view_web.app as app
    import agent_view_web.state as state
    import agent_view_web.telemetry as telemetry
    importlib.reload(state)
    importlib.reload(telemetry)
    importlib.reload(app)
    telemetry.clear_cache()
    return app, state, telemetry


@pytest.fixture
def client(app_modules):
    from fastapi.testclient import TestClient
    app_mod, _state, _telemetry = app_modules
    return TestClient(app_mod.app)


@pytest.fixture
def token_client(app_modules, monkeypatch):
    """Client where AGENT_VIEW_TOKEN is set — auth required."""
    monkeypatch.setenv("AGENT_VIEW_TOKEN", "secret-token-123")
    from fastapi.testclient import TestClient
    app_mod, _state, _telemetry = app_modules
    return TestClient(app_mod.app), "secret-token-123"
