from collections.abc import Iterator
from pathlib import Path

import pytest
from django.conf import settings
from django.test import override_settings


def pytest_configure() -> None:
    """Set the settings that come from the environment, which the tests set themselves."""
    settings.SECRET_KEY = "a key only for the tests"
    settings.DEBUG = False
    settings.ALLOWED_HOSTS = ["testserver"]


@pytest.fixture(autouse=True)
def _static_root(tmp_path: Path) -> Iterator[None]:
    """A static files directory, which whitenoise warns is missing until `manage.py collectstatic` makes it."""
    with override_settings(STATIC_ROOT=tmp_path):
        yield
