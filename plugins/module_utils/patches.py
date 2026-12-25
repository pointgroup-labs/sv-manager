"""Read an operator's patches and try them on a client's source. Used on the controller."""

import hashlib
import os
import pathlib
import re
import subprocess
import tempfile


class PatchError(Exception):
    """A patch that is missing or does not apply."""


def read(names, directory):
    """Return `[{name, path, sha256}]` in the given order."""
    found = []
    for name in names:
        path = pathlib.Path(directory, f"{name}.patch").resolve()
        if not re.fullmatch(r"\w[\w.-]*", name):
            raise PatchError(f"sv_patches: {name!r} must be the name of a file without .patch")
        if not path.is_file():
            raise PatchError(f"sv_patches: {path} does not exist")
        if name in [patch["name"] for patch in found]:
            raise PatchError(f"sv_patches: {name} is listed twice")
        found.append(
            {"name": name, "path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        )
    return found


def try_on(source):
    """Apply the patches of `source` in memory. Downloads only the files that they touch."""
    with tempfile.TemporaryDirectory() as directory:

        def git(*arguments):
            return subprocess.run(
                ["git", "-C", directory, *arguments],
                capture_output=True,
                text=True,
                env={**os.environ, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"},
            )

        git("init", "--quiet", "--bare")
        git("remote", "add", "origin", source["git"])
        for step in (
            ["fetch", "--quiet", "--depth=1", "--filter=blob:none", "origin", source["commit"]],
            ["read-tree", "FETCH_HEAD"],
        ):
            result = git(*step)
            if result.returncode:
                raise OSError(f"cannot fetch {source['git']} at {source['commit']}: {result.stderr.strip()}")
        for patch in source["patches"]:
            result = git("apply", "--cached", "--whitespace=nowarn", patch["path"])
            if result.returncode:
                # Other lines can quote the patch, which may be private.
                errors = [line for line in result.stderr.splitlines() if line.startswith("error:")]
                raise PatchError(
                    f"The patch {patch['name']} does not apply to {source['git']} "
                    f"at {source['commit'][:12]}:\n{chr(10).join(errors)}"
                )
