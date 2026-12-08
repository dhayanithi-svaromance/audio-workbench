"""Package metadata: the licence text must travel with every built copy."""

from __future__ import annotations

from pathlib import Path

import pytest

tomllib = pytest.importorskip("tomllib", reason="tomllib is in the standard library from Python 3.11")

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def pyproject() -> dict:
    return tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))


def test_licence_file_is_inside_the_package_root(pyproject):
    project = pyproject["project"]
    assert project["license"] == "MIT"
    assert project["license-files"] == ["LICENSE"]
    # The build back end cannot reach files outside its root, so the copy must be a real file here.
    licence = BACKEND / "LICENSE"
    assert licence.is_file() and not licence.is_symlink()
    assert licence.read_text(encoding="utf-8").startswith("MIT License")


def test_package_licence_is_the_same_text_as_the_repository_licence():
    root_licence = BACKEND.parent / "LICENSE"
    if not root_licence.is_file():
        pytest.skip("not running from a repository checkout")
    assert (BACKEND / "LICENSE").read_bytes() == root_licence.read_bytes()


def test_build_back_end_is_new_enough_to_write_the_licence_fields(pyproject):
    assert pyproject["build-system"]["requires"] == ["hatchling>=1.27"]  # first release with PEP 639 fields


def test_metadata_describes_what_is_built_and_where_it_lives(pyproject):
    project = pyproject["project"]
    assert "cleanup" not in project["description"].lower()  # not built: must not be advertised
    assert all(url.startswith("https://") for url in project["urls"].values())
    assert {"Homepage", "Repository", "Issues"} <= set(project["urls"])
    assert project["keywords"]
    classifiers = project["classifiers"]
    assert "Topic :: Multimedia :: Sound/Audio :: Analysis" in classifiers
    # A licence classifier next to an SPDX expression is rejected by current build back ends.
    assert not any(c.startswith("License ::") for c in classifiers)
    assert f"Programming Language :: Python :: {project['requires-python'].removeprefix('>=')}" in classifiers
