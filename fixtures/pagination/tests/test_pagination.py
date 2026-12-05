import pytest

from src.pagination import paginate


def test_first_page():
    assert paginate(["a", "b", "c", "d", "e"], 1, 2) == ["a", "b"]


def test_second_page():
    assert paginate(["a", "b", "c", "d", "e"], 2, 2) == ["c", "d"]


def test_last_partial_page():
    assert paginate(["a", "b", "c", "d", "e"], 3, 2) == ["e"]


def test_invalid_page():
    with pytest.raises(ValueError):
        paginate(["a"], 0, 2)
