#!/usr/bin/python
"""Stop the validator of one systemd unit and start the one of another, never both."""

import os
import pathlib
import signal
import time

DOCUMENTATION = r"""
module: handover
short_description: Replace the validator of one unit by the validator of another
description:
  - Returns C(done=false) and the reason when the moment is bad. Repeat the call to wait.
  - The unit that gives up is blocked first, so neither a crash nor a reboot starts it again.
options:
  source: {description: Unit that runs now., type: str, required: true}
  target: {description: Unit to start., type: str, required: true}
  target_boots_as: {description: Public key the target starts with., type: str, required: true}
  sidecar: {description: Unit that belongs to the source and stops first., type: str, default: ""}
  root: {description: sv-manager directory on the host., type: path, required: true}
  target_sidecar: {description: Unit that belongs to the target and starts after it., type: str, default: ""}
  allow_down: {description: Go on when the source does not answer., type: bool, default: false}
  ledger: {description: Ledger directory., type: path, required: true}
  staked_pubkey: {description: Public key of the staked identity., type: str, required: true}
  vote_account: {description: Vote account address., type: str, required: true}
  local_rpc: {description: RPC of this validator., type: str, required: true}
  cluster_rpc: {description: Independent RPC of the cluster., type: str, required: true}
  idle_slots: {description: Slots without a leader slot that the change needs., type: int, required: true}
  max_delinquent: {description: Highest delinquent stake in percent., type: float, required: true}
  watch_seconds: {description: How long to watch the vote account., type: int, default: 20}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import processes
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import (
        UNITS,
        VALIDATOR,
        as_running,
        exits_by_command,
        process_of,
        run_as_owner,
        sync_sidecar,
    )
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import (
        Refused,
        RpcError,
        check_vote_is_idle,
        is_voter,
        moment,
        rpc,
        votes_anywhere,
    )
except ImportError:  # unit tests import the file directly
    from foreign import processes
    from solana import Refused, RpcError, check_vote_is_idle, is_voter, moment, rpc, votes_anywhere


def block_file(unit):
    return pathlib.Path(f"{UNITS}/{unit}.d/sv-manager-blocked.conf")


def judge(node, running, call=rpc, idle=check_vote_is_idle):
    """Return `(ready, reason, seconds)`, or raise Refused if the change could alter who votes."""
    staked, target = node["staked_pubkey"], node["target_boots_as"]
    if target != staked and votes_anywhere(node, target, call):
        raise Refused(
            f"{node['target']} would start as {target}, which has a vote account but is not in keys/"
        )
    if running is None:
        if target == staked:
            idle(node, staked)
        return True, f"{node['source']} does not answer", 0
    if target == staked and running != staked:
        raise Refused(f"{node['source']} runs {running}, but {node['target']} would start as {target}")
    if running == staked:
        return moment(node, staked, call)
    if is_voter(node, running, call):
        raise Refused(f"{node['source']} votes as {running}, but the staked identity in keys/ is {staked}")
    return True, "the validator does not vote", 0


def main():
    module = AnsibleModule(
        argument_spec={
            "source": {"type": "str", "required": True},
            "target": {"type": "str", "required": True},
            "target_boots_as": {"type": "str", "required": True},
            "sidecar": {"type": "str", "default": ""},
            "root": {"type": "path", "required": True},
            "target_sidecar": {"type": "str", "default": ""},
            "allow_down": {"type": "bool", "default": False},
            "ledger": {"type": "path", "required": True},
            "staked_pubkey": {"type": "str", "required": True},
            "vote_account": {"type": "str", "required": True},
            "local_rpc": {"type": "str", "required": True},
            "cluster_rpc": {"type": "str", "required": True},
            "idle_slots": {"type": "int", "required": True},
            "max_delinquent": {"type": "float", "required": True},
            "watch_seconds": {"type": "int", "default": 20},
        },
        supports_check_mode=True,
    )
    node = module.params
    source, target = node["source"], node["target"]

    def systemctl(*arguments, check=True):
        return module.run_command(["systemctl", *arguments], check_rc=check)

    def allow(unit):
        block_file(unit).unlink(missing_ok=True)
        systemctl("daemon-reload")

    def block(unit):
        path = block_file(unit)
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            f"# Another unit runs this validator\n[Unit]\nAssertPathExists=!{path}\n[Service]\nRestart=no\n"
        )
        systemctl("daemon-reload")

    def start_sidecar(unit):
        if unit:
            systemctl("enable", "--now", "--no-block", unit, check=False)

    old = process_of(source)
    node = as_running(node, old)
    if any(p["unit"] != source for p in processes()):
        module.fail_json(msg="Nothing changed: another validator runs on this host.")
    # It may be down, and is still the client that voted last.
    ours = source == VALIDATOR and os.path.exists(f"{node['root']}/current/leave.sh")
    if ours or (old and not exits_by_command(old)):
        module.fail_json(
            msg=f"Nothing changed: {source} is Firedancer. Return to an Agave-based client first, "
            "with `make deploy` and `make restart`.",
            refusal="unsuitable_host",
        )
    try:
        running = rpc(node["local_rpc"], "getIdentity")["identity"] if old else None
    except RpcError as error:
        if not (error.refused and node["allow_down"]):
            module.fail_json(msg=f"Nothing changed: {source} does not answer: {error}")
        running = None
    if running is None and not node["allow_down"]:
        module.fail_json(msg=f"Nothing changed: {source} does not run.")
    try:
        ready, reason, seconds = judge(node, running)
    except (Refused, RpcError) as problem:
        module.fail_json(msg=f"Refused, nothing changed: {problem}", refusal="not_safe")
    if not ready or module.check_mode:
        module.exit_json(changed=ready, done=False, ready=ready, reason=reason, wait_seconds=seconds)

    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # finish even if the SSH connection drops
    if node["sidecar"]:
        systemctl("disable", "--now", node["sidecar"], check=False)
    block(source)
    stopped_at = time.time() if running else 0
    if running is not None:
        code, output, error = run_as_owner(module, old, "--ledger", node["ledger"], "exit", "--force")
        if code != 0 and os.path.exists(f"/proc/{old['pid']}"):
            allow(source)
            start_sidecar(node["sidecar"])
            module.fail_json(msg=f"{source} refused to exit and runs as before: {error or output}")
        for _ in range(30):
            if not os.path.exists(f"/proc/{old['pid']}"):
                break
            time.sleep(1)
    systemctl("stop", source, check=False)
    if any(p["unit"] == source for p in processes()):
        module.fail_json(msg=f"{source} still runs after `systemctl stop`; {target} was not started.")

    allow(target)
    # Enabled first, so that a reboot in between starts it too.
    for verb in ("enable", "start"):
        code, output, error = systemctl(verb, target, check=False)
        if code != 0:
            break
    if code != 0:
        systemctl("disable", target, check=False)
        block(target)
        allow(source)
        systemctl("start", source)
        start_sidecar(node["sidecar"])
        module.fail_json(msg=f"systemd could not start {target}; {source} runs again: {error or output}")
    systemctl("disable", source, check=False)
    if target == VALIDATOR:
        sync_sidecar(module, node["root"])
    start_sidecar(node["target_sidecar"])
    module.exit_json(
        changed=True, done=True, ready=True, reason=reason, wait_seconds=0, stopped_at=stopped_at
    )


if __name__ == "__main__":
    main()
