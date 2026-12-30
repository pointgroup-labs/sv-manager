"""Act on a validator's systemd units and on the process behind them."""

import json
import os
import pathlib
import pwd
import re
import shutil
import tempfile
import time

try:
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import (
        parse,
        processes,
        pubkey,
    )
except ImportError:  # unit tests import the file directly
    from foreign import parse, processes, pubkey

UNITS = "/etc/systemd/system"
VALIDATOR = "sv-validator.service"
SIDECAR = "sv-builder.service"
SIDECAR_STATE = "/var/lib/sv-builder"
# Its unit does not start while this exists. `make builder-stop` writes it, and so may the sidecar.
SIDECAR_STOP = f"{SIDECAR_STATE}/stop"
# A bundle that differs only in these restarts the sidecar and keeps the validator running.
SIDECAR_FILES = (SIDECAR, "builder.conf", "builder-config")


def sidecar_stopped(path=SIDECAR_STOP):
    """Return why and since when the sidecar is kept off, or None."""
    if not os.path.exists(path):
        return None
    try:
        reason = pathlib.Path(path).read_text(errors="replace").strip()
    except OSError as error:
        reason = f"cannot read {path}: {error.strerror}"
    since = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(os.path.getmtime(path)))
    return {"reason": reason or "no reason given", "since": since}


def changes_only_sidecar(old, new):
    """Say whether bundle `new` differs from `old` in the sidecar's files alone."""

    def read(bundle, name):
        path = pathlib.Path(bundle, name)
        return path.read_bytes() if path.exists() else None

    names = set(os.listdir(old)) | set(os.listdir(new))
    changed = {name for name in names if read(old, name) != read(new, name)}
    return bool(changed) and changed <= set(SIDECAR_FILES)


def process_of(unit):
    return next((process for process in processes() if process["unit"] == unit), None)


def settings(process):
    """Return what a validator was started with. A setting that nobody made is None."""
    flags = parse(process["argv"])
    if flags.get("--config"):  # Firedancer; Python 3.10 cannot read TOML, so the bundle has the same as JSON
        written = json.loads(pathlib.Path(flags["--config"][0]).with_name("node.json").read_text())
        return {"bam_url": None, "bam_direct": False, "public_tpu": None, **written}

    def first(flag):
        return (flags.get(flag) or [None])[0]

    return {
        "identity": first("--identity"),
        "ledger": first("--ledger"),
        "log": first("--log"),
        "rpc_port": first("--rpc-port"),
        "vote_account": first("--vote-account"),
        "voters": flags.get("--authorized-voter", []),
        "bam_url": first("--bam-url"),
        "bam_direct": "--bam-direct" in flags,
        "public_tpu": first("--public-tpu-address"),
    }


def as_running(node, process):
    """Return `node` with what the process uses; the inventory may have changed since.

    `vote_account` stays the one of the inventory, `votes_for` is the one of the process.
    """
    running = settings(process) if process else {}
    node = dict(node)
    if running.get("rpc_port"):
        node["local_rpc"] = f"http://127.0.0.1:{running['rpc_port']}"
    if running.get("ledger"):
        node["ledger"] = running["ledger"]
    node["votes_for"] = (
        pubkey(running["vote_account"]) if running.get("vote_account") else node.get("vote_account")
    )
    return node


def exits_by_command(process):
    """Say whether the validator saves its state and ends when `exit` asks it to, as Agave does."""
    return os.path.basename(process["program"]) != "firedancer"


def release_version(text):
    """Return the version in a path below `releases/`, or None."""
    found = re.search(r"/releases/[^/\s]*?-(\d+\.\d+\.\d+[\w.-]*)-[0-9a-f]{12}/", text)
    return found[1] if found else None


def installed(bundle):
    """Return `(client, version, patches)` of the release that a bundle starts, or None."""
    script = pathlib.Path(bundle, "start.sh")
    found = script.is_file() and re.search(
        r"(/\S*/releases/([a-z][a-z0-9-]*?)-(\d+\.\d+\.\d+[\w.-]*)-[0-9a-f]{12})/", script.read_text()
    )
    if not found:
        return None
    patches = pathlib.Path(found[1], "patches")
    return found[2], found[3], patches.read_text().split() if patches.is_file() else []


def goes_back(process, bundle):
    """Say so if `bundle` starts an older release line, which may not read the newer saved state."""
    if not exits_by_command(process) or pathlib.Path(bundle, "config.toml").exists():
        return ""  # Firedancer saves no state
    old = release_version(process["program"]) or release_version(" ".join(process["argv"]))
    new = release_version(pathlib.Path(bundle, "start.sh").read_text())
    if old and new and [int(n) for n in new.split(".")[:2]] < [int(n) for n in old.split(".")[:2]]:
        return (
            f"This goes back from {old} to {new}. An older release often cannot read what a newer one saved. "
            "It then unpacks a snapshot, which takes minutes longer"
        )
    return ""


def is_same_file(program, image):
    try:
        return os.path.samefile(program, image)
    except OSError:
        return False


def run_as_owner(module, process, *arguments):
    """Run the program of a process as its own user, never as root: that user may control the file."""
    user = pwd.getpwuid(process["uid"]).pw_name
    with tempfile.TemporaryDirectory(dir="/var/tmp") as directory:
        program = process["program"]
        if not is_same_file(program, process["image"]):  # an upgrade replaced it, the kernel still has it
            os.chmod(directory, 0o755)
            program = shutil.copyfile(process["image"], f"{directory}/{os.path.basename(program)}")
            os.chmod(program, 0o755)
        return module.run_command(["runuser", "-u", user, "--", program, *arguments])


def sync_sidecar(module, root):
    """Run the sidecar of the current bundle, or remove the one of an earlier bundle."""
    source, unit = f"{root}/current/{SIDECAR}", f"{UNITS}/{SIDECAR}"
    if os.path.exists(source):
        shutil.copyfile(source, unit)
        os.chmod(unit, 0o644)
        module.run_command(["systemctl", "daemon-reload"], check_rc=True)
        # A failure belongs to the program of the bundle before.
        module.run_command(["systemctl", "reset-failed", SIDECAR])
        # It waits for the validator's RPC on its own.
        module.run_command(["systemctl", "enable", "--now", "--no-block", SIDECAR], check_rc=True)
    elif os.path.exists(unit):
        module.run_command(["systemctl", "disable", "--now", SIDECAR], check_rc=True)
        os.unlink(unit)
        module.run_command(["systemctl", "daemon-reload"], check_rc=True)
