def should_retry(status_code: int, attempt: int, max_attempts: int) -> bool:
    """Whether to retry after an HTTP response; attempt starts at 1."""
    if attempt > max_attempts:
        return False
    return status_code >= 400
