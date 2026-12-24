#!/usr/bin/python
"""Restart a validator into its staged bundle, or say when that is possible."""

import os
import shutil
import time

DOCUMENTATION = r"""
module: restart
short_description: Restart a validator into its staged bundle, if this is a good moment
description:
  - Returns C(restarted=false) and the reason when the moment is bad. Repeat the call to wait, so
    that nothing on the host keeps waiting after the operator gives up.
  - The staged bundle becomes current only right before the restart. A crash while waiting still
    brings back the bundle that ran before.
options:
  root: {description: sv-manager directory on the host., type: path, required: true}
  binary: {description: File name of the validator binary., type: str, required: true}
  ledger: {description: Ledger directory., type: path, required: true}
  identity_link: {description: Symlink the validator boots from., type: path, required: true}
  staked_keypair: {description: Staked identity keypair on the host., type: path, required: true}
  staked_pubkey: {description: Public key of that keypair., type: str, required: true}
  vote_account: {description: Vote account address., type: str, required: true}
  local_rpc: {description: RPC of this validator., type: str, required: true}
  cluster_rpc: {description: Independent RPC of the cluster., type: str, required: true}
  idle_slots: {description: Slots without a leader slot that a restart needs., type: int, default: 4000}
  max_delinquent: {description: Highest delinquent stake in percent., type: float, default: 5}
  watch_seconds: {description: How long to watch the vote account., type: int, default: 20}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import (
        Refused,
        RpcError,
        check_vote_is_idle,
        point_link,
        rpc,
    )
except ImportError:  # unit tests import the file directly
    from solana import Refused, RpcError, check_vote_is_idle, point_link, rpc

UNITS = "/etc/systemd/system"
VALIDATOR = "sv-validator.service"
SIDECAR = "sv-builder.service"
IDENTITY_NOT_IN_SCHEDULE = -32022


def next_gap(slot, last, leader_slots, need):
    """Return `(slots until a gap of `need` slots starts, largest gap)`; the first is None without one."""
    start, largest = slot, 0
    for leader in [*sorted(s for s in leader_slots if s >= slot), last + 1]:
        largest = max(largest, leader - start)
        if leader - start >= need:
            return start - slot, largest
        start = leader + 1
    return None, largest


def moment(node, call=rpc):
    """Say whether a voting validator can stop now: `(ready, reason, seconds until it may)`."""
    local = node["local_rpc"]
    epoch = call(local, "getEpochInfo")
    first = epoch["absoluteSlot"] - epoch["slotIndex"]
    try:
        schedule = call(local, "getLeaderSchedule", [first, {"identity": node["staked_pubkey"]}])
    except RpcError as error:
        if error.code != IDENTITY_NOT_IN_SCHEDULE:
            raise
        schedule = {}
    if schedule is None:
        raise RpcError("getLeaderSchedule: no schedule for this epoch")
    mine = schedule.get(node["staked_pubkey"], [])
    last = epoch["slotsInEpoch"] - 1
    wait, largest = next_gap(epoch["slotIndex"], last, mine, node["idle_slots"])
    if wait != 0:
        sample = call(local, "getRecentPerformanceSamples", [1])[0]
        slot_seconds = sample["samplePeriodSecs"] / max(1, sample["numSlots"])
        slots = wait if wait is not None else last + 1 - epoch["slotIndex"]
        seconds = int(slots * slot_seconds)
        reason = (
            f"the next gap of {node['idle_slots']} slots without a leader slot starts in {seconds // 60} min"
            if wait is not None
            else f"no gap of {node['idle_slots']} slots is left in this epoch, the largest is {largest}; "
            f"the next epoch starts in {seconds // 60} min"
        )
        return False, reason, seconds

    try:
        call(local, "getHealth")
    except RpcError as error:
        return False, f"the validator is not healthy: {error}", 0
    accounts = call(local, "getVoteAccounts")
    current, delinquent = (sum(a["activatedStake"] for a in accounts[k]) for k in ("current", "delinquent"))
    percent = 100 * delinquent / max(1, current + delinquent)
    if percent > node["max_delinquent"]:
        return False, f"{percent:.1f} % of the cluster's stake is delinquent", 0
    return True, "no leader slot is near", 0


def main():
    module = AnsibleModule(
        argument_spec={
            "root": {"type": "path", "required": True},
            "binary": {"type": "str", "required": True},
            "ledger": {"type": "path", "required": True},
            "identity_link": {"type": "path", "required": True},
            "staked_keypair": {"type": "path", "required": True, "no_log": False},
            "staked_pubkey": {"type": "str", "required": True},
            "vote_account": {"type": "str", "required": True},
            "local_rpc": {"type": "str", "required": True},
            "cluster_rpc": {"type": "str", "required": True},
            "idle_slots": {"type": "int", "default": 4000},
            "max_delinquent": {"type": "float", "default": 5},
            "watch_seconds": {"type": "int", "default": 20},
        },
        supports_check_mode=True,
    )
    node = module.params
    current, staged = f"{node['root']}/current", f"{node['root']}/staged"

    def systemctl(*arguments, check=True):
        return module.run_command(["systemctl", *arguments], check_rc=check)[1].strip()

    def pid():
        return int(systemctl("show", "--property", "MainPID", "--value", VALIDATOR) or 0)

    def install_unit():
        shutil.copyfile(f"{current}/{VALIDATOR}", f"{UNITS}/{VALIDATOR}")
        os.chmod(f"{UNITS}/{VALIDATOR}", 0o644)
        systemctl("daemon-reload")

    def step_back():
        if previous:
            point_link(current, previous)
            install_unit()
        else:
            os.unlink(current)  # so that the next `make deploy` tries the first start again

    if not os.path.islink(staged):
        module.fail_json(msg="Nothing is installed yet. Run `make deploy` first.")
    target = os.readlink(staged)
    previous = os.readlink(current) if os.path.islink(current) else None
    boots_staked = os.path.realpath(node["identity_link"]) == os.path.realpath(node["staked_keypair"])
    old_pid = pid()

    try:
        running = rpc(node["local_rpc"], "getIdentity")["identity"] if old_pid else None
    except RpcError as error:
        if not error.refused:
            module.fail_json(msg=f"Nothing changed: the validator runs but does not answer: {error}")
        running = None  # still loading, or crash-looping: it neither votes nor leads

    try:
        if running is None and boots_staked:
            check_vote_is_idle(node, node["staked_pubkey"])
        elif running and boots_staked and running != node["staked_pubkey"]:
            raise Refused(
                f"the validator runs {running}, but a restart would make it vote as {node['staked_pubkey']}. "
                "Run `make activate` first if it should vote"
            )
        ready, reason, seconds = (True, "the validator does not vote", 0)
        if running == node["staked_pubkey"]:
            ready, reason, seconds = moment(node)
    except (Refused, RpcError) as problem:
        module.fail_json(msg=f"Refused, nothing changed: {problem}")
    if not ready or module.check_mode:
        module.exit_json(changed=ready, restarted=False, ready=ready, reason=reason, wait_seconds=seconds)

    if os.path.exists(f"{UNITS}/{SIDECAR}"):
        systemctl("stop", SIDECAR, check=False)  # its ExecStopPost restores the TPU while that is possible
    point_link(current, target)
    install_unit()

    if running is None:
        code, output, error = module.run_command(["systemctl", "restart", VALIDATOR])
        if code != 0:
            step_back()
            module.fail_json(
                msg=f"systemd could not start the validator, settings put back: {error or output}"
            )
    else:
        # `exit` leaves a snapshot for a fast start; systemd then starts the new process.
        with open(f"/proc/{old_pid}/cmdline") as file:
            words = file.read().split("\0")
        binary = next(word for word in words if os.path.basename(word) == node["binary"])
        code, output, error = module.run_command([binary, "--ledger", node["ledger"], "exit", "--force"])
        if code != 0 and pid() == old_pid:
            step_back()
            module.fail_json(
                msg=f"The validator refused to exit and runs as before: {error.strip() or output}"
            )
    systemctl("enable", VALIDATOR)

    for _ in range(60):
        new_pid = pid()
        if new_pid not in (0, old_pid):
            break
        time.sleep(1)
    else:
        module.fail_json(msg=f"No new validator process appeared. Read `journalctl -u {VALIDATOR}`.")
    module.exit_json(
        changed=True,
        restarted=True,
        ready=True,
        reason=reason,
        wait_seconds=0,
        bundle=os.path.basename(target),
        restarts=int(systemctl("show", "--property", "NRestarts", "--value", VALIDATOR)),
    )


if __name__ == "__main__":
    main()
