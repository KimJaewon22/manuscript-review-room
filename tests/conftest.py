import pytest


@pytest.fixture(autouse=True)
def _subscription_login(monkeypatch):
    """Backend creation re-checks the CLI login; unit tests must not call real CLIs."""
    monkeypatch.setattr("media_review.llm.cli_auth", lambda backend: (True, ""))


@pytest.fixture(autouse=True)
def _no_codex_feature_probe(monkeypatch):
    """The Codex tool-feature probe runs the real CLI; unit tests must not."""
    from media_review import codex_isolation
    codex_isolation.reset_cache()
    monkeypatch.setattr("media_review.codex_isolation.features_list", lambda executable, run=None: "")
    yield
    codex_isolation.reset_cache()
