from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
COMPARATOR = ROOT / "scripts" / "compare_release_artifacts.py"


@pytest.mark.parametrize("shape", ["missing", "empty", "file"])
def test_comparator_rejects_invalid_or_empty_artifact_roots(tmp_path: Path, shape: str) -> None:
    roots = [tmp_path / "first", tmp_path / "second"]
    for root in roots:
        if shape == "empty":
            root.mkdir()
        elif shape == "file":
            root.write_bytes(b"artifact")
    result = subprocess.run(
        [sys.executable, str(COMPARATOR), *(str(root) for root in roots)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "ERROR:" in result.stderr


def test_comparator_accepts_matching_nonempty_artifact_roots(tmp_path: Path) -> None:
    roots = [tmp_path / "first", tmp_path / "second"]
    for root in roots:
        root.mkdir()
        (root / "artifact.txt").write_bytes(b"matching artifact")
    result = subprocess.run(
        [sys.executable, str(COMPARATOR), *(str(root) for root in roots)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert "passed for 1 files" in result.stdout
