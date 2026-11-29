"""Shared fixtures & helpers for the pytest suite."""
from pathlib import Path

import pytest

DATA_DIR = Path(__file__).parent / "data"


def _load_fixture(name: str) -> str:
    return (DATA_DIR / name).read_text(encoding="utf-8")


@pytest.fixture
def load_fixture():
    """Loader for the shared raw-output fixtures under tests/data/."""
    return _load_fixture
