"""The conditions in VERSIONING.md, as tools/version.py applies them."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("version_tool", Path(__file__).resolve().parents[2] / "tools" / "version.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


@pytest.mark.parametrize("now, wanted, result", [
    ("2.1.4", "patch", "2.1.5"), ("2.1.4", "minor", "2.2.0"), ("2.1.4", "major", "3.0.0"), ("2.9.0", "minor", "2.10.0"),
    ("2.1.4", "2.2.0", "2.2.0"), ("2.1.4", "2.2.0-rc.1", "2.2.0-rc.1"), ("2.1.4", "2.2.0-sara.1", "2.2.0-sara.1"),
    ("2.2.0-rc.1", "2.2.0-rc.2", "2.2.0-rc.2"), ("2.2.0-rc.2", "2.2.0", "2.2.0"),
])
def test_allowed(now, wanted, result):
    assert tool.next_version(now, wanted) == result


@pytest.mark.parametrize("now, wanted", [
    ("2.1.4", "2.4.0"), ("2.1.4", "2.1.4"), ("2.1.4", "2.1.3"), ("2.1.4", "2.2.1"), ("2.1.4", "3.1.0"), ("2.1.4", "2.2"),
    ("2.1.4", "v2.2.0"), ("2.1.4", "2.02.0"), ("2.1.4", "2.2.0-beta"), ("2.2.0-rc.2", "2.2.0-rc.1"), ("2.2.0-rc.1", "minor"),
])
def test_refused(now, wanted):
    with pytest.raises(ValueError):
        tool.next_version(now, wanted)
