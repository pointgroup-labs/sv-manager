"""Merge and write nested settings as TOML. The standard library can only read it."""

import json
import re


def merge(base, changes):
    """Return `base` with `changes` on top, table by table; None removes a setting or a table."""
    merged = dict(base)
    for name, value in changes.items():
        if isinstance(value, dict):
            old = merged.get(name)
            merged[name] = merge(old if isinstance(old, dict) else {}, value)
        elif value is None:
            merged.pop(name, None)
        else:
            merged[name] = value
    return merged


def render(tree, fill):
    """Return `tree` with `fill` applied to every value."""
    return {
        name: render(value, fill) if isinstance(value, dict) else fill(value) for name, value in tree.items()
    }


def get(tree, path):
    """Return the value at a path such as `tiles.rpc.enabled`, or None."""
    for name in path.split("."):
        tree = tree.get(name) if isinstance(tree, dict) else None
    return tree


def _value(name, value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return json.dumps(str(value), ensure_ascii=False).replace("\x7f", "\\u007f")
    if isinstance(value, list | tuple):
        return f"[{', '.join(_value(name, item) for item in value)}]"
    raise ValueError(f"{name} must be text, a number, true, false or a list of these, got {value!r}")


def dump(tree, path=()):
    """Return `tree` as TOML."""
    lines, tables = [], []
    for name, value in tree.items():
        if not re.fullmatch(r"[A-Za-z0-9_-]+", str(name)):
            raise ValueError(f"{name!r} is not a name; write tables as nested settings")
        place = (*path, str(name))
        if isinstance(value, dict):
            tables.append((place, value))
        elif value is not None:
            lines.append(f"{name} = {_value('.'.join(place), value)}\n")
    text = "".join(lines)
    if path and text:
        text = f"\n[{'.'.join(path)}]\n{text}"
    return text + "".join(dump(table, place) for place, table in tables)
