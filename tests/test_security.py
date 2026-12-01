import pytest

from media_review.security import SecurityError, validate_local_host, validate_model


def test_loopback_is_allowed():
    assert validate_local_host("http://127.0.0.1:11434") == "http://127.0.0.1:11434"


def test_external_host_is_rejected():
    with pytest.raises(SecurityError):
        validate_local_host("https://api.openai.com")


def test_cloud_model_is_rejected():
    with pytest.raises(SecurityError):
        validate_model("gpt-oss:120b-cloud")

