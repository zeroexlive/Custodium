#!/usr/bin/env python3
"""Generate SBOMs + provenance manifest from the committed lockfiles.

Stdlib only, deterministic: same lockfiles in => byte-identical SBOMs out
(no timestamps inside SBOM documents; generation time lives only in the
provenance manifest). Sources of truth are the lockfiles, never the
installed environment:

- apps/backend/uv.lock          -> docs/security/sbom/backend-python.cdx.json
- apps/dashboard/package-lock.json -> docs/security/sbom/dashboard-npm.cdx.json
- services/mpc/Cargo.lock       -> docs/security/sbom/mpc-rust.cdx.json
- docs/security/sbom/provenance.json (lockfile SHA-256s, component
  counts, git HEAD if available, generator version)

This produces inventory evidence only. It is not a vulnerability audit;
see the dependency-audit-clean release gate for audit requirements.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SBOM_DIR = REPO_ROOT / "docs" / "security" / "sbom"
GENERATOR = "custodium-generate-sbom/1"


def _component(name, version, purl_type, hashes=None):
    component = {
        "type": "library",
        "name": name,
        "version": str(version),
        "purl": f"pkg:{purl_type}/{name}@{version}",
        "bom-ref": f"{name}=={version}",
    }
    if hashes:
        component["hashes"] = hashes
    return component


def _document(name, components):
    components = sorted(components, key=lambda c: (c["name"].lower(), c["version"]))
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "metadata": {
            "component": {"type": "application", "name": name},
            "tools": [{"vendor": "Custodium", "name": GENERATOR}],
        },
        "components": components,
    }


def backend_components(lock_path: Path):
    data = tomllib.loads(lock_path.read_text())
    components = []
    for package in data.get("package", []):
        name, version = package.get("name"), package.get("version")
        if not name or not version or name == "custodium-backend":
            continue
        hashes = []
        sdist = package.get("sdist") or {}
        if sdist.get("hash", "").startswith("sha256:"):
            hashes.append({"alg": "SHA-256", "content": sdist["hash"].removeprefix("sha256:")})
        components.append(_component(name, version, "pypi", hashes))
    return components


def dashboard_components(lock_path: Path):
    data = json.loads(lock_path.read_text())
    components = []
    for path, entry in (data.get("packages") or {}).items():
        if not path or "node_modules/" not in path:
            continue
        name = path.rsplit("node_modules/", 1)[-1]
        version = entry.get("version")
        if not version:
            continue
        components.append(_component(name, version, "npm"))
    return components


def rust_components(lock_path: Path):
    data = tomllib.loads(lock_path.read_text())
    components = []
    for package in data.get("package", []):
        name, version = package.get("name"), package.get("version")
        if not name or not version:
            continue
        hashes = []
        checksum = package.get("checksum")
        if checksum:
            hashes.append({"alg": "SHA-256", "content": checksum})
        components.append(_component(name, version, "cargo", hashes))
    return components


SOURCES = [
    ("custodium-backend", REPO_ROOT / "apps/backend/uv.lock", backend_components, "backend-python.cdx.json"),
    (
        "custodium-dashboard",
        REPO_ROOT / "apps/dashboard/package-lock.json",
        dashboard_components,
        "dashboard-npm.cdx.json",
    ),
    ("custodium-mpc", REPO_ROOT / "services/mpc/Cargo.lock", rust_components, "mpc-rust.cdx.json"),
]


def build_documents():
    """Return {filename: document} plus provenance source records."""
    documents, sources = {}, []
    for app_name, lock_path, extractor, filename in SOURCES:
        components = extractor(lock_path)
        documents[filename] = _document(app_name, components)
        sources.append(
            {
                "lockfile": str(lock_path.relative_to(REPO_ROOT)),
                "sha256": hashlib.sha256(lock_path.read_bytes()).hexdigest(),
                "sbom": f"docs/security/sbom/{filename}",
                "component_count": len(components),
            }
        )
    return documents, sources


def _git_head():
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=10
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="verify committed SBOMs match lockfiles; write nothing")
    args = parser.parse_args(argv)
    documents, sources = build_documents()
    if args.check:
        stale = []
        for filename, document in documents.items():
            path = SBOM_DIR / filename
            expected = json.dumps(document, indent=2, sort_keys=True) + "\n"
            if not path.exists() or path.read_text() != expected:
                stale.append(filename)
        if stale:
            print(f"SBOMs stale vs lockfiles: {', '.join(stale)}", file=sys.stderr)
            return 2
        print("SBOMs match lockfiles.")
        return 0
    SBOM_DIR.mkdir(parents=True, exist_ok=True)
    for filename, document in documents.items():
        (SBOM_DIR / filename).write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
    provenance = {
        "generator": GENERATOR,
        "generated_at": datetime.now(UTC).isoformat(),
        "git_head": _git_head(),
        "sources": sources,
        "note": "Inventory evidence only; not a vulnerability audit. Production signing remains OFF.",
    }
    (SBOM_DIR / "provenance.json").write_text(json.dumps(provenance, indent=2, sort_keys=True) + "\n")
    for source in sources:
        print(f"{source['sbom']}: {source['component_count']} components from {source['lockfile']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
