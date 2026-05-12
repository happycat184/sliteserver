"""Discover and load ``*.slp`` plugin packs (ZIP archives).

Layout::

    plugin.json          # manifest
    scripts/             # Python package (entry via ``main``)
    resources/           # optional static assets (read via :class:`~sliteserver.plugins.api.PluginPack`)
"""

from __future__ import annotations

import importlib
import json
import logging
import sys
import zipfile
from pathlib import Path
from typing import Any

from .api import Plugin, PluginPack
from .manager import PluginManager

log = logging.getLogger("sliteserver.plugins")

_MANIFEST = "plugin.json"


def _read_manifest(zf: zipfile.ZipFile) -> dict[str, Any]:
    try:
        raw = zf.read(_MANIFEST)
    except KeyError as exc:
        raise ValueError(f"missing {_MANIFEST} in plugin archive") from exc
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{_MANIFEST} must be a JSON object")
    return data


def _validate_pack_layout(names: list[str]) -> None:
    slash = [n.replace("\\", "/") for n in names]
    files = [n.rstrip("/") for n in slash if n and not n.endswith("/")]
    has_scripts_py = any(
        n.startswith("scripts/") and n.endswith(".py") for n in files
    )
    if not has_scripts_py:
        raise ValueError("pack must contain at least one Python file under scripts/")
    has_resources = any(
        n.rstrip("/") == "resources" or n.startswith("resources/") for n in slash
    )
    if not has_resources:
        raise ValueError(
            "pack must include a resources/ directory (add resources/.keep if empty)"
        )


def _instantiate(manifest: dict[str, Any], slp_path: Path) -> Plugin:
    main = str(manifest.get("main", "")).strip()
    if "." not in main:
        raise ValueError('"main" must be like "scripts.module.ClassName"')
    mod_name, sep, cls_name = main.rpartition(".")
    if sep != "." or not mod_name or not cls_name:
        raise ValueError('"main" must be like "scripts.module.ClassName"')
    if not mod_name.startswith("scripts"):
        raise ValueError('"main" module must live under scripts/ (e.g. scripts.main.MyPlugin)')

    # zipimport cannot load dotted submodules like scripts.main on some Python versions;
    # putting the .slp on sys.path matches normal package imports from a zip file.
    path_str = str(slp_path.resolve())
    sys.path.insert(0, path_str)
    try:
        mod = importlib.import_module(mod_name)
    except Exception as exc:
        raise ImportError(f"cannot import module {mod_name!r}: {exc}") from exc
    finally:
        try:
            sys.path.remove(path_str)
        except ValueError:
            pass

    cls = getattr(mod, cls_name, None)
    if not isinstance(cls, type) or not issubclass(cls, Plugin):
        raise TypeError(f"{cls_name!r} must be a subclass of Plugin")

    inst: Plugin = cls()
    mid = str(manifest.get("id", "")).strip()
    if mid:
        inst.id = mid
    ver = str(manifest.get("version", "")).strip()
    if ver:
        inst.version = ver
    desc = str(manifest.get("description", "")).strip()
    if desc:
        inst.description = desc
    inst.pack = PluginPack(slp_path)
    return inst


def load_slp_plugins(manager: PluginManager, plugins_dir: Path) -> int:
    """Scan ``plugins_dir`` for ``*.slp`` files, instantiate plugins, register with ``manager``.

    Returns the number of packs successfully registered (not yet :meth:`PluginManager.enable_all`).
    """
    plugins_dir = plugins_dir.resolve()
    if not plugins_dir.is_dir():
        log.info("Plugins directory not found: %s (no .slp packs loaded)", plugins_dir)
        return 0

    n = 0
    seen: set[str] = set()
    for path in sorted(plugins_dir.glob("*.slp")):
        try:
            with zipfile.ZipFile(path, "r") as zf:
                manifest = _read_manifest(zf)
                _validate_pack_layout(zf.namelist())
            inst = _instantiate(manifest, path)
            pid = str(getattr(inst, "id", "") or path.stem)
            if pid in seen:
                log.warning("Skipping duplicate plugin id %r (%s)", pid, path.name)
                continue
            seen.add(pid)
            manager.add_plugin(inst)
            n += 1
            log.info("Registered plugin pack %s (id=%s, version=%s)", path.name, inst.id, inst.version)
        except Exception:
            log.exception("Failed to load plugin pack %s", path.name)
    return n
