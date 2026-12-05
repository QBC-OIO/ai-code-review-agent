def paginate(items: list[str], page: int, page_size: int) -> list[str]:
    """Return a 1-based page from an ordered sequence."""
    if page < 1 or page_size < 1:
        raise ValueError("page and page_size must be positive")
    start = page * page_size
    return items[start : start + page_size]
