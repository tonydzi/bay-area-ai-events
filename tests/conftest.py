"""Shared pytest setup: import paths, a network guard and fresh-module loaders.

* ROOT/scripts and ROOT are put on sys.path so tests import the shipped code by relative location.
* block_network (autouse) replaces urllib.request.urlopen with a failure, so any test that would touch the
  network without an explicit fake fails loudly instead of silently depending on live feeds.
* load_script() loads a fresh copy of a script module so monkeypatching one test never leaks into another.
"""
import importlib.util
import sys
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
for p in (str(SCRIPTS), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)


def load_script(name, path=None):
    """Load a fresh module from scripts/<name>.py (or an explicit path) without running its CLI."""
    spec = importlib.util.spec_from_file_location(name, path or SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    """Fail the test if code calls urlopen without an explicit fake."""
    def unexpected_urlopen(*args, **kwargs):
        pytest.fail("Unexpected call to urlopen (tests must not use the network)")

    monkeypatch.setattr(urllib.request, "urlopen", unexpected_urlopen)


@pytest.fixture
def cv_sheet_pull():
    """Fresh Cerebral Valley sheet puller."""
    return load_script("cv_sheet_pull")


@pytest.fixture
def luma():
    """Fresh Luma ICS puller."""
    return load_script("luma_feeds_pull")


@pytest.fixture
def web():
    """Fresh web feeds puller."""
    return load_script("web_feeds_pull")


@pytest.fixture
def ics():
    """Fresh ICS builder."""
    return load_script("events_to_ics")
