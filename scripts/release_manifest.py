#!/usr/bin/env python3
"""Deterministic source manifest, verification and build-provenance record (REM-007).

Local, read-only with respect to the inspected tree: it never builds, uploads,
signs, deploys or contacts a target. Output uses ``sha256sum`` format with a
directory prefix, compatible with the historical release manifests.
"""

import argparse
import fnmatch
import hashlib
import json
import platform
import re
import sys
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

# Never part of a source manifest: environments, generated output, caches,
# historical artifacts, local QA evidence, transactions and secret-bearing names.
EXCLUDED_PARTS = {
    ".git",
    ".deployment",
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
    "node_modules",
    "dist",
    "test-results",
    "qa-results",
    "release",
    "screenshots",
    "packaging-output",
}
EXCLUDED_PREFIXES = (".venv", ".phase-c-app-venv")
EXCLUDED_NAMES = (
    "*.pyc",
    "*.tsbuildinfo",
    "*.tar",
    "*.tar.gz",
    "*.zip",
    "*.whl",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "known_hosts",
    "*.log",
)
LINE = re.compile(r"([0-9a-f]{64})  (.+)")


class ManifestError(RuntimeError):
    pass


def excluded(relative):
    parts = PurePosixPath(relative).parts
    if any(p in EXCLUDED_PARTS or p.startswith(EXCLUDED_PREFIXES) for p in parts):
        return True
    return any(fnmatch.fnmatch(parts[-1], pattern) for pattern in EXCLUDED_NAMES)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def collect(root):
    root = root.resolve()
    entries = []
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        if excluded(relative):
            continue
        if path.is_symlink():
            raise ManifestError(f"Symbolic link refused in source tree: {relative}")
        if path.is_file():
            entries.append(relative)
    # Byte order, independent of locale and filesystem enumeration order.
    return sorted(entries, key=lambda item: item.encode())


def generate(root, prefix=""):
    root = Path(root)
    return "".join(f"{sha256(root / item)}  {prefix}{item}\n" for item in collect(root))


def parse(text, prefix=""):
    result = {}
    for number, line in enumerate(text.splitlines(), 1):
        match = LINE.fullmatch(line)
        if not match:
            raise ManifestError(f"Malformed manifest line {number}")
        name = match.group(2)
        if prefix:
            if not name.startswith(prefix):
                raise ManifestError(f"Manifest line {number} lacks prefix {prefix!r}")
            name = name[len(prefix) :]
        pure = PurePosixPath(name)
        if pure.is_absolute() or ".." in pure.parts or name in result:
            raise ManifestError(f"Unsafe or duplicate manifest path on line {number}")
        result[name] = match.group(1)
    return result


def verify(root, manifest_text, prefix="", exact=False):
    root = Path(root).resolve()
    expected = parse(manifest_text, prefix)
    report = {"checked": len(expected), "changed": [], "missing": [], "unlisted": []}
    for name, digest in expected.items():
        path = root / name
        if path.is_symlink() or not path.is_file():
            report["missing"].append(name)
        elif sha256(path) != digest:
            report["changed"].append(name)
    if exact:
        report["unlisted"] = [item for item in collect(root) if item not in expected]
    report["ok"] = not (report["changed"] or report["missing"] or report["unlisted"])
    return report


def dockerfile_bases(path):
    bases = []
    for line in Path(path).read_text().splitlines():
        match = re.match(r"\s*FROM\s+(\S+)", line, re.IGNORECASE)
        if match:
            reference = match.group(1)
            bases.append(
                {
                    "reference": reference,
                    "digest_pinned": bool(re.search(r"@sha256:[0-9a-f]{64}$", reference)),
                }
            )
    return bases


def provenance(root, manifest_path, lock_path=None, dockerfile=None):
    manifest_path = Path(manifest_path)
    record = {
        "format": 1,
        "status": "local provenance record; not a signed attestation",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_root_name": Path(root).resolve().name,
        "source_manifest": {
            "file": manifest_path.name,
            "sha256": sha256(manifest_path),
            "entries": len(manifest_path.read_text().splitlines()),
        },
        "version": (Path(root) / "VERSION").read_text().strip(),
        "vcs": {"available": (Path(root) / ".git").is_dir()},
        "builder": {
            "python": platform.python_version(),
            "machine": platform.machine(),
            "system": platform.system(),
        },
    }
    if lock_path:
        record["python_lock"] = {"file": Path(lock_path).name, "sha256": sha256(Path(lock_path))}
    if dockerfile:
        bases = dockerfile_bases(dockerfile)
        record["container_bases"] = bases
        record["container_bases_pinned"] = bool(bases) and all(b["digest_pinned"] for b in bases)
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    gen = sub.add_parser("generate")
    gen.add_argument("--root", type=Path, required=True)
    gen.add_argument("--prefix", default="")
    gen.add_argument("--output", type=Path, required=True)
    ver = sub.add_parser("verify")
    ver.add_argument("--root", type=Path, required=True)
    ver.add_argument("--manifest", type=Path, required=True)
    ver.add_argument("--prefix", default="")
    ver.add_argument("--exact", action="store_true")
    prov = sub.add_parser("provenance")
    prov.add_argument("--root", type=Path, required=True)
    prov.add_argument("--manifest", type=Path, required=True)
    prov.add_argument("--lock", type=Path)
    prov.add_argument("--dockerfile", type=Path)
    prov.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == "generate":
        if args.output.exists():
            raise ManifestError("Refusing to overwrite an existing manifest")
        args.output.write_text(generate(args.root, args.prefix))
        return 0
    if args.action == "verify":
        report = verify(args.root, args.manifest.read_text(), args.prefix, args.exact)
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 1
    if args.output.exists():
        raise ManifestError("Refusing to overwrite an existing provenance record")
    record = provenance(args.root, args.manifest, args.lock, args.dockerfile)
    args.output.write_text(json.dumps(record, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ManifestError, OSError) as error:
        sys.exit(f"release_manifest: {error}")
