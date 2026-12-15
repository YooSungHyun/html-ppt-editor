import pytest


@pytest.fixture(autouse=True)
def server_key(monkeypatch):
    """The server has an API key of its own (a made-up one: Claude is faked), so that requests need none."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-" + "server00" * 6)
