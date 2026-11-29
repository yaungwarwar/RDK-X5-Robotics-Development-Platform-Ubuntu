"""REM-007: deterministic source manifest, verification and provenance."""

import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

import release_manifest as rm

ROOT = Path(__file__).resolve().parents[2]


def tree(tmp_path):
    root = tmp_path / "rdk-platform"
    for name, data in {
        "VERSION": "0.1.3\n",
        "backend/app/main.py": "print('x')\n",
        "docs/README.md": "doc\n",
        "Dockerfile": "FROM node:22-alpine AS build\nFROM nginx@sha256:" + "a" * 64 + "\n",
        # Everything below must never enter a source manifest.
        ".venv/bin/python": "x",
        ".venv-qa-tools/ssh/id_ed25519": "secret",
        "frontend/node_modules/react/index.js": "x",
        "frontend/dist/index.html": "x",
        "qa-results/qa-report.json": "{}",
        "release/old.tar.gz": "x",
        "backend/app/__pycache__/main.cpython-310.pyc": "x",
        ".env": "TOKEN=1",
        "docs/screenshots/a.png": "x",
        ".deployment/active.json": "{}",
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
    return root


def test_generation_is_sorted_prefixed_and_excludes_private_or_generated(tmp_path):
    root = tree(tmp_path)
    text = rm.generate(root, "rdk-platform/")
    names = [line.split("  ", 1)[1] for line in text.splitlines()]
    assert names == [
        "rdk-platform/Dockerfile",
        "rdk-platform/VERSION",
        "rdk-platform/backend/app/main.py",
        "rdk-platform/docs/README.md",
    ]
    assert rm.generate(root, "rdk-platform/") == text  # deterministic
    # Compatible with coreutils sha256sum -c from the parent directory.
    (tmp_path / "m.sha256").write_text(text)
    sha256sum = shutil.which("sha256sum")
    assert sha256sum is not None
    subprocess.run([sha256sum, "-c", "--quiet", "m.sha256"], cwd=tmp_path, check=True)


def test_verify_reports_changed_missing_and_unlisted(tmp_path):
    root = tree(tmp_path)
    text = rm.generate(root, "rdk-platform/")
    assert rm.verify(root, text, "rdk-platform/", exact=True)["ok"]
    (root / "docs/README.md").write_text("changed\n")
    (root / "VERSION").unlink()
    (root / "backend/app/new.py").write_text("new\n")
    report = rm.verify(root, text, "rdk-platform/", exact=True)
    assert not report["ok"]
    assert report["changed"] == ["docs/README.md"]
    assert report["missing"] == ["VERSION"]
    assert report["unlisted"] == ["backend/app/new.py"]


@pytest.mark.parametrize(
    "line",
    [
        "zz  rdk-platform/a",
        "a" * 64 + "  rdk-platform/../etc/passwd",
        "a" * 64 + "  /etc/passwd",
        "a" * 64 + "  other/a",
    ],
)
def test_unsafe_or_malformed_manifest_rejected(line):
    with pytest.raises(rm.ManifestError):
        rm.parse(line + "\n", "rdk-platform/")


def test_symlink_in_source_tree_is_refused(tmp_path):
    root = tree(tmp_path)
    os.symlink("/etc/passwd", root / "backend/link")
    with pytest.raises(rm.ManifestError, match="Symbolic link"):
        rm.generate(root)


def test_provenance_records_hashes_and_unpinned_bases(tmp_path):
    root = tree(tmp_path)
    manifest = tmp_path / "m.sha256"
    manifest.write_text(rm.generate(root, "rdk-platform/"))
    lock = tmp_path / "lock.txt"
    lock.write_text("x==1 --hash=sha256:" + "b" * 64 + "\n")
    record = rm.provenance(root, manifest, lock, root / "Dockerfile")
    assert record["source_manifest"]["entries"] == 4
    assert record["vcs"] == {"available": False}
    assert [b["digest_pinned"] for b in record["container_bases"]] == [False, True]
    assert record["container_bases_pinned"] is False
    json.dumps(record)


def test_cli_refuses_overwrite(tmp_path):
    root = tree(tmp_path)
    out = tmp_path / "m.sha256"
    out.write_text("existing")
    with pytest.raises(rm.ManifestError, match="overwrite"):
        rm.main(["generate", "--root", str(root), "--output", str(out)])
    assert out.read_text() == "existing"


def test_historical_v013_archive_matches_its_manifest_exactly(tmp_path):
    """Read-only check of the immutable release pair; nothing is regenerated."""
    archive = ROOT / "release/rdk-control-center-0.1.3.tar.gz"
    manifest = ROOT / "release/rdk-control-center-0.1.3-source-manifest.sha256"
    with tarfile.open(archive) as bundle:
        bundle.extractall(tmp_path, filter="data")
    report = rm.verify(tmp_path / "rdk-platform", manifest.read_text(), "rdk-platform/")
    assert report["ok"] and report["checked"] == 91


def test_proposed_runtime_lock_matches_pins_and_hashes_every_package():
    pins = {
        line.split(";")[0].strip()
        for line in (ROOT / "backend/requirements.txt").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    }
    text = (ROOT / "packaging/requirements-runtime.lock").read_text()
    blocks = [b for b in text.split("\n\n") if b.strip() and not b.lstrip().startswith("#")]
    locked = {b.split()[0] for b in blocks}
    assert locked == pins  # no version changes, no additions
    for block in blocks:
        assert "--hash=sha256:" in block
