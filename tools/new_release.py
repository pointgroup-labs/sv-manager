#!/usr/bin/env python3
"""new_release.py <client>: put the newest stable release into clients/<client>.yaml and print its version.

Prints nothing if the file already has it. Needs the GitHub CLI.
"""

import json
import pathlib
import re
import subprocess
import sys

import yaml

CLIENTS = pathlib.Path(__file__).parents[1] / "clients"


def key(version):
    return tuple(map(int, version.split(".")))


def stable(release):
    # FireBAM leaves some testnet releases unmarked; only their name tells.
    named = (release.get("name") or "").lower()
    return not release["draft"] and not release["prerelease"] and "testnet" not in named


def newest(releases, url):
    """Return `(version, sha256, tag)` of the newest stable release that has the archive of `url`, or None.

    Without `url` the client is compiled from source, and every stable release counts. Forks do not mark their
    release candidates, so the tag decides.
    """
    releases = [r for r in releases if stable(r)]
    if url is None:
        tags = [r["tag_name"] for r in releases]
        versions = [tag.removeprefix("v") for tag in tags if re.fullmatch(r"v\d+\.\d+\.\d+", tag)]
        version = max(versions, key=key, default=None)
        return version and (version, None, f"v{version}")
    tag, archive = (
        re.escape(part).replace(r"\{version\}", r"(\d+\.\d+\.\d+)") for part in url.split("/")[-2:]
    )
    found = {}
    for release in releases:
        match = re.fullmatch(tag, release["tag_name"])
        if not match:
            continue
        for asset in release["assets"]:
            digest = asset.get("digest") or ""
            named = re.fullmatch(archive, asset["name"])
            if named and named[1] == match[1] and digest.startswith("sha256:"):
                found[match[1]] = (digest.removeprefix("sha256:"), release["tag_name"])
    version = max(found, key=key, default=None)
    return version and (version, *found[version])


def add(text, version, sha256, commit):
    """Return the client file with this version as the default and first in the lists that lack it."""
    client = yaml.safe_load(text)
    text, defaults = re.subn(r"(?m)^  default: .*$", f"  default: {version}", text)
    lists = commits = 1
    if sha256 and version not in client["release"].get("tested", {}):
        text, lists = re.subn(r"(?m)^  tested:$", f"  tested:\n    {version}: {sha256}", text)
    if version not in client["source"]["commits"]:
        text, commits = re.subn(r"(?m)^  commits:$", f"  commits:\n    {version}: {commit}", text)
    if (defaults, lists, commits) != (1, 1, 1):
        raise ValueError("the client file needs one `default`, one `tested` and one `commits`")
    return text


def ask(path):
    return json.loads(subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True).stdout)


def main():
    path = CLIENTS / f"{sys.argv[1]}.yaml"
    text = path.read_text()
    client = yaml.safe_load(text)
    repository = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)\.git", client["source"]["git"])[1]
    found = newest(ask(f"repos/{repository}/releases?per_page=50"), client["release"].get("url"))
    if found is None:
        sys.exit(f"{repository} has no stable release with this archive; did its name change?")
    # Not the newest commit: a client may list a testnet release above its default.
    if key(found[0]) > key(str(client["release"]["default"])):
        known = client["source"]["commits"].get(found[0])
        commit = known or ask(f"repos/{repository}/commits/{found[2]}")["sha"]
        path.write_text(add(text, *found[:2], commit))
        print(found[0])


if __name__ == "__main__":
    main()
