"""Smoke test confirming the test tooling and package layout work."""
import app


def test_app_package_importable():
    assert app.__doc__
