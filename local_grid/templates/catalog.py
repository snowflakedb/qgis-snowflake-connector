"""Locate and copy the bundled mine-map templates (no QGIS imports)."""

from __future__ import annotations

import os
import shutil
from typing import Dict, List

TEMPLATES_DIR = os.path.dirname(os.path.abspath(__file__))

# id -> (file name, title)
PROJECT_TEMPLATES: Dict[str, tuple] = {
    "drill_and_blast": ("drill_and_blast.qgz", "Drill and Blast"),
}
LAYER_DEFINITIONS = ("drill_and_blast.qlr", "site_context.qlr")


def project_template_ids() -> List[str]:
    return list(PROJECT_TEMPLATES)


def project_template_title(template_id: str) -> str:
    return _lookup(template_id)[1]


def _lookup(template_id: str) -> tuple:
    try:
        return PROJECT_TEMPLATES[template_id]
    except KeyError:
        raise ValueError(f"Unknown project template {template_id!r}.") from None


def project_template_path(template_id: str) -> str:
    return os.path.join(TEMPLATES_DIR, _lookup(template_id)[0])


def layer_definition_path(name: str) -> str:
    if name not in LAYER_DEFINITIONS:
        raise ValueError(f"Unknown layer definition {name!r}.")
    return os.path.join(TEMPLATES_DIR, name)


def normalize_target(path: str) -> str:
    """Make sure the chosen target ends in ``.qgz``."""
    path = os.path.abspath(os.path.expanduser(path))
    if not path.lower().endswith(".qgz"):
        path += ".qgz"
    return path


def copy_project_template(template_id: str, target: str) -> str:
    """Copy a project template to ``target``; never overwrites an existing file."""
    source = project_template_path(template_id)
    target = normalize_target(target)
    if os.path.exists(target):
        raise FileExistsError(f"{target} already exists; choose another name.")
    parent = os.path.dirname(target)
    if not os.path.isdir(parent):
        raise FileNotFoundError(f"Folder {parent} does not exist.")
    shutil.copyfile(source, target)
    return target
