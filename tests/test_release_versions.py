import pytest

from repoutils import release_versions


def test_release_key() -> None:
    key = release_versions.release_key
    assert key("1.0") == key("1.0.0") == ((1,), 1, 0)
    assert key("0.10.0") > key("0.9.1")
    assert key("0") == ((0,), 1, 0)
    # A dev version sorts before its release, and after the one before.
    assert key("0.4.0") < key("0.4.1.dev2") < key("0.4.1.dev10") < key("0.4.1")
    assert key("0.4.1.dev2") == key("0.4.1.0.dev2") == ((0, 4, 1), 0, 2)
    for version in ("v1", "1.0rc1", "1.*", "", "1.0.dev", "1.0.post1", "1.0.dev1.post2"):
        with pytest.raises(ValueError, match="isn't a release version"):
            key(version)


def test_is_dev() -> None:
    assert release_versions.is_dev("0.4.1.dev2")
    assert not release_versions.is_dev("0.4.1")
    with pytest.raises(ValueError, match="isn't a release version"):
        release_versions.is_dev("1.0rc1")


@pytest.mark.parametrize("version", ["0", "1.2", "1.2.3", "1.2.3.4"])
def test_is_release(version: str) -> None:
    assert release_versions.is_release(version)


@pytest.mark.parametrize("version", ["1.2.1.dev5", "1.2.1rc1", "1.2.1rc1.dev1", "v1.2.3", "1.2.post1", "", "1.*"])
def test_is_release_refuses_anything_else(version: str) -> None:
    assert not release_versions.is_release(version)
