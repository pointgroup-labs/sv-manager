#!/usr/bin/python
"""Restart a validator into its staged bundle, or say when that is possible."""

import os
import pathlib
import shutil
import signal
import time

DOCUMENTATION = r"""
module: restart
short_description: Restart a validator into its staged bundle, if this is a good moment
description:
  - Returns C(restarted=false) and the reason when the moment is bad. Repeat the call to wait, so
    that nothing on the host keeps waiting after the operator gives up.
  - The staged bundle becomes current only right before the restart. A crash while waiting still
    brings back the bundle that ran before.
  - With C(rollback), the bundle that ran before the current one takes the place of the staged one.
    A later restart refuses the bundle it left, unless C(retry_rolled_back).
  - A bundle that changes only the block builder's sidecar restarts the sidecar, in a shorter gap
    between leader slots, and leaves the validator running.
options:
  root: {description: sv-manager directory on the host., type: path, required: true}
  ledger: {description: Ledger directory., type: path, required: true}
  identity_link: {description: Symlink the validator boots from., type: path, required: true}
  staked_keypair: {description: Staked identity keypair on the host., type: path, required: true}
  staked_pubkey: {description: Public key of that keypair., type: str, required: true}
  vote_account: {description: Vote account address., type: str, required: true}
  local_rpc: {description: RPC of this validator., type: str, required: true}
  cluster_rpc: {description: Independent RPC of the cluster., type: str, required: true}
  idle_slots: {description: Slots without a leader slot that a restart needs., type: int, required: true}
  max_delinquent: {description: Highest delinquent stake in percent., type: float, required: true}
  watch_seconds: {description: How long to watch the vote account., type: int, default: 20}
  rollback: {description: Go back to the bundle that ran before., type: bool, default: false}
  retry_rolled_back: {description: Allow the bundle that a rollback left., type: bool, default: false}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.identity import Firedancer, Unknown
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import (
        SIDECAR,
        SIDECAR_FILES,
        UNITS,
        VALIDATOR,
        as_running,
        changes_only_sidecar,
        exits_by_command,
        goes_back,
        process_of,
        run_as_owner,
        sidecar_stopped,
        sync_sidecar,
    )
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import (
        Refused,
        RpcError,
        check_vote_is_idle,
        is_voter,
        leader_gap,
        moment,
        point_link,
        rpc,
    )
except ImportError:  # ansible-doc and linters read the file outside of Ansible
    pass

# A sidecar starts in seconds, so it needs a shorter gap than the validator.
SIDECAR_IDLE_SLOTS = 300


def main():
    module = AnsibleModule(
        argument_spec={
            "root": {"type": "path", "required": True},
            "ledger": {"type": "path", "required": True},
            "identity_link": {"type": "path", "required": True},
            "staked_keypair": {"type": "path", "required": True, "no_log": False},
            "staked_pubkey": {"type": "str", "required": True},
            "vote_account": {"type": "str", "required": True},
            "local_rpc": {"type": "str", "required": True},
            "cluster_rpc": {"type": "str", "required": True},
            "idle_slots": {"type": "int", "required": True},
            "max_delinquent": {"type": "float", "required": True},
            "watch_seconds": {"type": "int", "default": 20},
            "rollback": {"type": "bool", "default": False},
            "retry_rolled_back": {"type": "bool", "default": False},
        },
        supports_check_mode=True,
    )
    node = module.params
    current, staged = f"{node['root']}/current", f"{node['root']}/staged"
    previous_link, marker = f"{node['root']}/previous", pathlib.Path(node["root"], "rolled-back")
    source = previous_link if node["rollback"] else staged

    def systemctl(*arguments, check=True):
        return module.run_command(["systemctl", *arguments], check_rc=check)[1].strip()

    def pid():
        return int(systemctl("show", "--property", "MainPID", "--value", VALIDATOR) or 0)

    def install_unit():
        shutil.copyfile(f"{current}/{VALIDATOR}", f"{UNITS}/{VALIDATOR}")
        os.chmod(f"{UNITS}/{VALIDATOR}", 0o644)
        systemctl("daemon-reload")

    def compare(name):
        def read(link):
            path = f"{link}/{name}"
            return pathlib.Path(path).read_text() if os.path.exists(path) else ""

        old, new = read(current), read(source)
        headers = {"before_header": f"current/{name}", "after_header": f"{os.path.basename(source)}/{name}"}
        return {**headers, "before": old, "after": new} if old != new else None

    def keep(link, target):
        if target:
            point_link(link, target)
        elif os.path.lexists(link):
            os.unlink(link)

    def remember():
        """Keep the way back to the bundle that ran until now."""
        if previous and previous != target:
            point_link(previous_link, previous)
        if node["rollback"]:
            point_link(staged, target)
            marker.write_text(f"{previous}\n")
        elif previous != target:
            marker.unlink(missing_ok=True)

    def step_back():
        if previous:
            point_link(current, previous)
            install_unit()
        else:
            os.unlink(current)  # so that the next `make deploy` tries the first start again
        keep(staged, was_staged)
        keep(previous_link, earlier)
        if left:
            marker.write_text(f"{left}\n")
        else:
            marker.unlink(missing_ok=True)

    if not os.path.islink(staged):
        module.fail_json(msg="Nothing is installed yet. Run `make deploy` first.", refusal="not_deployed")
    if node["rollback"] and not os.path.exists(previous_link):
        module.fail_json(
            msg="Nothing to go back to: no other bundle has run on this host.", refusal="nothing_to_roll_back"
        )
    target, was_staged = os.readlink(source), os.readlink(staged)
    earlier = os.readlink(previous_link) if os.path.islink(previous_link) else None
    left = marker.read_text().strip() if marker.exists() else ""
    if target == left and not node["retry_rolled_back"]:
        module.fail_json(
            msg=f"`make rollback` left {target}. Change the settings and run `make deploy`, "
            "or try this bundle again with `-e sv_retry_rolled_back=true`.",
            refusal="rolled_back",
        )
    previous = os.readlink(current) if os.path.islink(current) else None
    boots_staked = os.path.realpath(node["identity_link"]) == os.path.realpath(node["staked_keypair"])
    old_pid, old = pid(), process_of(VALIDATOR)
    leave = f"{node['root']}/{previous}/leave.sh"
    leaves = os.path.exists(leave)
    changes_family = previous is not None and leaves != os.path.exists(f"{source}/leave.sh")
    node = as_running(node, old)

    silent = False
    try:
        running = rpc(node["local_rpc"], "getIdentity")["identity"] if old else None
    except RpcError as error:
        silent = not error.refused
        if silent and exits_by_command(old):
            module.fail_json(msg=f"Nothing changed: the validator runs but does not answer: {error}")
        running = None  # still loading, or crash-looping: it neither votes nor leads

    def may_vote():
        """Firedancer answers no connection while it loads, but it may also hang while it votes."""
        try:
            return silent and Firedancer(module, old).identity() == node["staked_pubkey"]
        except Unknown:
            return True

    # A restart of the validator could switch its identity, which lives outside the bundle.
    keeps_identity = running is not None and boots_staked == (running == node["staked_pubkey"])
    if (
        keeps_identity
        and previous not in (None, target)
        and changes_only_sidecar(f"{node['root']}/{previous}", source)
    ):

        def switch():
            point_link(current, target)
            os.utime(current, follow_symlinks=False)
            remember()

        restart_sidecar(module, node, running, systemctl, compare, switch, previous)

    try:
        if changes_family and boots_staked:
            raise Refused(
                "the staged client is of another kind, and nothing proves that it can go on with votes of "
                "the current one. Run `make deploy` with `sv_resume_staked: false` and `make restart`, then "
                "`make activate` once it has caught up. Nobody votes in between; a second server avoids that"
            )
        if running is None and (boots_staked or may_vote()):
            check_vote_is_idle(node, node["staked_pubkey"])
        elif running and boots_staked and running != node["staked_pubkey"]:
            raise Refused(
                f"the validator runs {running}, but a restart would make it vote as {node['staked_pubkey']}. "
                "Run `make activate` first if it should vote"
            )
        ready, reason, seconds = (True, "the validator does not vote", 0)
        if running and is_voter(node, running):
            ready, reason, seconds = moment(node, running)
    except (Refused, RpcError) as problem:
        module.fail_json(msg=f"Refused, nothing changed: {problem}", refusal="not_safe")
    if not ready or module.check_mode:
        module.exit_json(
            changed=ready,
            restarted=False,
            ready=ready,
            reason=reason,
            wait_seconds=seconds,
            diff=[change for change in map(compare, ("start.sh", "config.toml", "builder.conf")) if change],
            warning=goes_back(old, f"{node['root']}/{target}") if running else "",
        )

    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # finish even if the SSH connection drops
    if os.path.exists(f"{UNITS}/{SIDECAR}"):
        systemctl("stop", SIDECAR, check=False)  # its ExecStopPost restores the TPU while that is possible
    point_link(current, target)
    os.utime(current, follow_symlinks=False)  # part of the confirmation code
    install_unit()
    remember()

    stopped_at = time.time() if running else 0
    if running is None or not exits_by_command(old):
        if changes_family and leaves:
            systemctl("stop", VALIDATOR)
            code, output, error = module.run_command([leave])
            if code != 0:
                module.warn(f"The old client left settings of the kernel behind: {error.strip()[-500:]}")
        code, output, error = module.run_command(["systemctl", "restart", VALIDATOR])
        if code != 0:
            step_back()
            if running:
                systemctl("start", VALIDATOR, check=False)
            module.fail_json(
                msg=f"systemd could not start the validator, settings put back: {error or output}"
            )
    else:
        # `exit` leaves a snapshot for a fast start; systemd then starts the new process.
        code, output, error = run_as_owner(module, old, "--ledger", node["ledger"], "exit", "--force")
        if code != 0 and pid() == old_pid:
            step_back()
            sync_sidecar(module, node["root"])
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
    sync_sidecar(module, node["root"])
    module.exit_json(
        changed=True,
        restarted=True,
        ready=True,
        reason=reason,
        wait_seconds=0,
        stopped_at=stopped_at,
        previous=previous,
        restarts=int(systemctl("show", "--property", "NRestarts", "--value", VALIDATOR)),
    )


def restart_sidecar(module, node, running, systemctl, compare, switch, previous):
    """Restart only the sidecar into the new bundle, in a short gap between leader slots."""
    try:
        leads = running and is_voter(node, running)
        gap = {**node, "idle_slots": min(node["idle_slots"], SIDECAR_IDLE_SLOTS)}
        ready, reason, seconds = (
            leader_gap(gap, running) if leads else (True, "the validator does not lead", 0)
        )
    except RpcError as problem:
        module.fail_json(msg=f"Refused, nothing changed: {problem}", refusal="not_safe")
    reason = f"only the block builder's sidecar changes, the validator keeps running; {reason}"
    if not ready or module.check_mode:
        module.exit_json(
            changed=ready,
            restarted=False,
            ready=ready,
            reason=reason,
            wait_seconds=seconds,
            diff=[change for change in map(compare, SIDECAR_FILES) if change],
            warning="",
            sidecar_only=True,
        )
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    if os.path.exists(f"{UNITS}/{SIDECAR}"):
        systemctl("stop", SIDECAR, check=False)  # its ExecStopPost restores the TPU while that is possible
    switch()
    sync_sidecar(module, node["root"])
    stopped = sidecar_stopped()
    state = "gone"
    if not stopped and os.path.exists(f"{UNITS}/{SIDECAR}"):
        time.sleep(10)  # long enough to see a crash and its restart
        state = systemctl("is-active", SIDECAR, check=False)
        if state != "active" or systemctl("show", "--property", "NRestarts", "--value", SIDECAR) != "0":
            module.fail_json(
                msg=f"The validator runs as before, but the new sidecar is {state} or restarted. Read "
                f"`journalctl -u {SIDECAR}`. `make rollback` goes back to the sidecar that ran before."
            )
    module.exit_json(
        changed=True,
        restarted=True,
        ready=True,
        reason=reason,
        wait_seconds=0,
        stopped_at=0,
        previous=previous,
        restarts=0,
        sidecar_only=True,
        sidecar=f"off since {stopped['since']}: {stopped['reason']}" if stopped else state,
    )


if __name__ == "__main__":
    main()
