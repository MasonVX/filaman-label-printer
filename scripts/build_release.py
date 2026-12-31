#!/usr/bin/env python3
"""Build a reproducible FilaMan plugin ZIP and SHA-256 sidecar."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "label_printer"


def validate(tag: str | None) -> str:
    manifest = json.loads((PLUGIN / "plugin.json").read_bytes())
    for field, expected in {
        "plugin_key": PLUGIN.name,
        "plugin_type": "integration",
        "page_url": "/plugin-page/label-printer",
        "icon": "icon.svg",
    }.items():
        if manifest.get(field) != expected:
            raise SystemExit(f"Expected {field}={expected} in plugin.json")
    version = manifest["version"]
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    number = r"(?:0|[1-9][0-9]*)"
    pattern = rf"{number}\.{number}\.{number}(?:-dev[1-9][0-9]*)?"
    if not re.fullmatch(pattern, version) or project["version"] != version:
        raise SystemExit("Expected matching X.Y.Z or X.Y.Z-devN versions in plugin.json and pyproject.toml")
    if tag is not None and "-" in version:
        raise SystemExit("Development builds are local only. Use a stable version for a release tag.")
    if tag is not None and tag != f"label-printer-v{version}":
        raise SystemExit(f"Expected tag label-printer-v{version}, got {tag}")
    return version


def build(output: Path, tag: str | None = None) -> tuple[Path, Path]:
    version = validate(tag)
    sources = {PLUGIN / name for name in (
        "__init__.py", "router.py", "dymo.py", "plugin.json", "page.html", "icon.svg"
    )}
    sources.update(PLUGIN.glob("*.py"))
    sources.update([ROOT / "LICENSE", ROOT / "README.md"])
    entries = {}
    for path in sorted(sources):
        if path.is_symlink() or not path.is_file() or path.name.startswith("."):
            raise SystemExit(f"Missing or invalid package file: {path}")
        data = path.read_bytes()
        if not 0 < len(data) <= 1024 * 1024:
            raise SystemExit(f"Empty or oversized package file: {path}")
        if path.suffix == ".py":
            compile(data, path.name, "exec")
        entries[f"{PLUGIN.name}/{path.name}"] = data

    output.mkdir(parents=True, exist_ok=True)
    package = output / f"label-printer-{version}.zip"
    with zipfile.ZipFile(package, "w") as archive:
        for name, data in sorted(entries.items()):
            # Stored entries, fixed times and Unix permissions make bytes independent of zlib and OS.
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    with zipfile.ZipFile(package) as archive:
        if archive.testzip() or archive.namelist() != sorted(entries):
            raise SystemExit("Plugin ZIP failed validation")
    checksum = package.with_suffix(".zip.sha256")
    digest = hashlib.sha256(package.read_bytes()).hexdigest()
    checksum.write_text(f"{digest}  {package.name}\n", encoding="ascii", newline="\n")
    return package, checksum


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    parser.add_argument("--tag", help="Check release tag against plugin version")
    args = parser.parse_args()
    print(*build(args.output_dir, args.tag), sep="\n")
