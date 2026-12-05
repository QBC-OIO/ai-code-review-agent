import pytest

from src.retry_policy import should_retry


@pytest.mark.parametrize("status", [500, 502, 503, 429])
def test_retry_transient_errors(status):
    assert should_retry(status, attempt=1, max_attempts=3)


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_do_not_retry_client_errors(status):
    assert not should_retry(status, attempt=1, max_attempts=3)


def test_stop_after_last_attempt():
    assert not should_retry(503, attempt=3, max_attempts=3)


def test_invalid_attempts():
    assert not should_retry(503, attempt=0, max_attempts=3)
