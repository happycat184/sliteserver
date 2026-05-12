#!/usr/bin/env python3
"""CLI: zip a plugin folder into a distributable ``.slp`` file.

Usage:
    python plugin-package.py <plugin_folder> [--output PATH]

Requires:
    plugin.json
    scripts/*.py (at least one)
    resources/ (may contain only .keep)
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path


def _validate_layout(root: Path) -> dict:
    manifest_path = root / "plugin.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"missing {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("plugin.json must be an object")

    scripts_dir = root / "scripts"
    if not scripts_dir.is_dir():
        raise FileNotFoundError(f"missing scripts directory: {scripts_dir}")
    py_files = list(scripts_dir.rglob("*.py"))
    if not py_files:
        raise ValueError("scripts/ must contain at least one .py file")

    res_dir = root / "resources"
    if not res_dir.is_dir():
        raise FileNotFoundError(f"missing resources directory: {res_dir}")

    main = str(manifest.get("main", "")).strip()
    if not main.startswith("scripts.") or "." not in main[8:]:
        raise ValueError('"main" should look like scripts.module.ClassName')

    return manifest


def _zip_files(root: Path) -> list[tuple[Path, str]]:
    """Return (absolute_path, archive_name) pairs."""
    out: list[tuple[Path, str]] = []
    root = root.resolve()

    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        parts = rel.parts
        if parts[0] == "__pycache__":
            continue
        if path.suffix in (".pyc", ".pyo"):
            continue
        arc = rel.as_posix()
        out.append((path, arc))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pack a SLiteServer plugin folder into .slp")
    ap.add_argument("plugin_folder", type=Path, help="Directory containing plugin.json")
    ap.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output .slp path (default: <cwd>/<id>-<version>.slp)",
    )
    args = ap.parse_args(argv)

    root = args.plugin_folder.resolve()
    if not root.is_dir():
        print(f"Not a directory: {root}", file=sys.stderr)
        return 2

    try:
        manifest = _validate_layout(root)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Validation failed: {exc}", file=sys.stderr)
        return 1

    pid = str(manifest.get("id", root.name)).strip() or root.name
    ver = str(manifest.get("version", "0.0.0")).strip() or "0.0.0"
    out_path = args.output
    if out_path is None:
        out_path = Path.cwd() / f"{pid}-{ver}.slp"
    else:
        out_path = out_path.resolve()

    pairs = _zip_files(root)
    if not any(a.startswith("plugin.json") for _, a in pairs):
        print("Internal error: plugin.json not collected", file=sys.stderr)
        return 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for abs_path, arcname in pairs:
            zf.write(abs_path, arcname)

    print(f"Wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
