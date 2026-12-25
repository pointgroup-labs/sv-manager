"""What an inventory may set, and which files decide what a command does. Used on the controller."""

import difflib
import hashlib
import json
import os
import pathlib

import yaml

ROLES = pathlib.Path(__file__).parents[2] / "roles"


def known_names():
    """Return the variables an inventory may set."""
    specs = [yaml.safe_load(path.read_text()) for path in ROLES.glob("*/meta/argument_specs.yml")]
    return {name for spec in specs for name in spec["argument_specs"]["main"]["options"]}


def misspelled(names):
    """Return a problem for every `sv_` variable that sv-manager does not know."""
    known = known_names() | {"sv_confirm"}
    problems = []
    for name in sorted({name for name in names if name.startswith("sv_")} - known):
        close = difflib.get_close_matches(name, known, 1)
        problems.append(f"{name} is unknown" + (f", did you mean {close[0]}?" if close else ""))
    if problems:
        problems.append(
            "names that start with sv_ belong to sv-manager, call your own variables something else"
        )
    return problems


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def digest_files(directories):
    found = []
    for directory in directories:
        for folder, _, names in os.walk(directory, followlinks=True):
            paths = [pathlib.Path(folder, name) for name in names if not name.endswith(".pyc")]
            found += [
                [os.path.relpath(p, directory), hashlib.sha256(p.read_bytes()).hexdigest()] for p in paths
            ]
    return digest(sorted(found))
