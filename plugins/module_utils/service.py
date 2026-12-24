"""Act on a validator's systemd units and on the process behind them."""

import os
import pwd
import shutil
import tempfile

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


def process_of(unit):
    return next((process for process in processes() if process["unit"] == unit), None)


def as_running(node, process):
    """Return `node` with what the process uses; the inventory may have changed since.

    `vote_account` stays the one of the inventory, `votes_for` is the one of the process.
    """
    flags = parse(process["argv"]) if process else {}
    node = dict(node)
    if flags.get("--rpc-port"):
        node["local_rpc"] = f"http://127.0.0.1:{flags['--rpc-port'][0]}"
    if flags.get("--ledger"):
        node["ledger"] = flags["--ledger"][0]
    node["votes_for"] = (
        pubkey(flags["--vote-account"][0]) if flags.get("--vote-account") else node.get("vote_account")
    )
    return node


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
        # It waits for the validator's RPC on its own.
        module.run_command(["systemctl", "enable", "--now", "--no-block", SIDECAR], check_rc=True)
    elif os.path.exists(unit):
        module.run_command(["systemctl", "disable", "--now", SIDECAR], check_rc=True)
        os.unlink(unit)
        module.run_command(["systemctl", "daemon-reload"], check_rc=True)
