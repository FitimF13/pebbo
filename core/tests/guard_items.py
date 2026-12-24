"""The serial guard probe launches pytest on this file, which imports it as a test module."""

import sys
from pathlib import Path

import guard_phases
import pytest

if __name__ == "__main__":
    sys.exit(guard_phases.run(__file__, Path(sys.argv[1])))

guard_phases.probe.check("module import")


@pytest.mark.usefixtures("check_guard")
@pytest.mark.parametrize("item", [1, 2])
def test_item(item: int) -> None:
    guard_phases.probe.check(f"call {item}")
