#!/usr/bin/python
"""Remove the releases and bundles that nothing on the host uses any more."""

import os
import pathlib
import re
import shutil

from ansible.module_utils.basic import AnsibleModule

DOCUMENTATION = r"""
module: prune
short_description: Remove releases and bundles that nothing uses
description:
  - Keeps the bundle being staged, the bundles that C(current) and C(previous) point at, every release
    that one of them or an C(sv-*) unit names, and the program of every running process.
  - Leaves entries that start with a dot alone; a download in progress is one.
options:
  root: {description: sv-manager directory on the host., type: path, required: true}
  bundle: {description: Id of the bundle that is being staged., type: str, required: true}
  files: {description: Content of the files of that bundle., type: list, elements: str, required: true}
  units: {description: Directory of the systemd units., type: path, default: /etc/systemd/system}
author: Point Group Labs (@pointgroup-labs)
"""


def read(paths):
    for path in paths:
        try:
            yield path.read_text(errors="replace")
        except OSError:
            continue


def unused(root, bundle, files, units, programs):
    """Return the entries of bundles/ and releases/ that nothing uses, sorted."""
    root = pathlib.Path(root)
    links = [root / "current", root / "previous"]
    kept = {bundle} | {os.path.basename(os.readlink(link)) for link in links if link.is_symlink()}
    folders = [root / "bundles" / name for name in kept]
    on_disk = [f for folder in folders if folder.is_dir() for f in folder.iterdir()]
    texts = [*files, *read(f for f in on_disk if f.is_file())]
    texts += read(f for f in pathlib.Path(units).glob("sv-*") if f.is_file())
    # sv_root may end with a slash in the templates; the kernel names a program by its real path.
    spellings = "|".join(re.escape(str(path)) for path in {root, root.resolve()})
    named = re.compile(rf"(?:{spellings})/+releases/+([^/\s\"';]+)")
    used = {name for text in [*texts, *programs] for name in named.findall(text)}
    found = []
    for folder, keep in (("bundles", kept), ("releases", used)):
        if (root / folder).is_dir():
            found += [
                e for e in (root / folder).iterdir() if not e.name.startswith(".") and e.name not in keep
            ]
    return sorted(found)


def running_programs(proc="/proc"):
    found = []
    for entry in os.scandir(proc):
        if entry.name.isdigit():
            try:
                found.append(os.readlink(f"{entry.path}/exe").removesuffix(" (deleted)"))
            except OSError:
                continue  # it ended meanwhile, or is a kernel thread
    return found


def size(path):
    if not path.is_dir() or path.is_symlink():
        return path.lstat().st_size
    return sum(
        os.lstat(os.path.join(folder, name)).st_size for folder, _, names in os.walk(path) for name in names
    )


def main():
    module = AnsibleModule(
        argument_spec={
            "root": {"type": "path", "required": True},
            "bundle": {"type": "str", "required": True},
            "files": {"type": "list", "elements": "str", "required": True, "no_log": False},
            "units": {"type": "path", "default": "/etc/systemd/system"},
        },
        supports_check_mode=True,
    )
    params = module.params
    found = unused(params["root"], params["bundle"], params["files"], params["units"], running_programs())
    freed = sum(size(path) for path in found)
    if not module.check_mode:
        for path in found:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
    module.exit_json(
        changed=bool(found),
        removed=[str(path.relative_to(params["root"])) for path in found],
        freed_bytes=freed,
    )


if __name__ == "__main__":
    main()
