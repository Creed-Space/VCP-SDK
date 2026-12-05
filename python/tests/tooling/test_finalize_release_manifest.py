from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
FINALIZER = ROOT / "scripts" / "finalize_release_manifest.py"


@pytest.mark.parametrize("directory_symlink", [False, True])
def test_finalizer_classifies_directories_without_following_symlinks(
    tmp_path: Path, directory_symlink: bool
) -> None:
    release = tmp_path / "release"
    release.mkdir()
    nested = release / "nested"
    nested.mkdir()
    (nested / "artifact.txt").write_text("release artifact", encoding="utf-8")
    if directory_symlink:
        outside = tmp_path / "outside"
        outside.mkdir()
        (release / "linked-directory").symlink_to(outside, target_is_directory=True)

    result = subprocess.run(
        [sys.executable, str(FINALIZER), str(release), "--version", "0.1.0"],
        check=False,
        capture_output=True,
        text=True,
    )

    if directory_symlink:
        assert result.returncode == 1
        assert "release contains a non-regular file: linked-directory" in result.stderr
        assert not (release / "release-manifest.json").exists()
        assert not (release / "SHA256SUMS").exists()
    else:
        assert result.returncode == 0, result.stderr
        manifest = json.loads((release / "release-manifest.json").read_text())
        assert {record["path"] for record in manifest["files"]} == {
            "nested/artifact.txt",
            "SHA256SUMS",
        }
