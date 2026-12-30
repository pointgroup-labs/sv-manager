#!/usr/bin/python
"""Judge the state of one node: what already costs rewards, and what soon will."""

import datetime
import json
import os
import pathlib
import re
import time

DOCUMENTATION = r"""
module: doctor
short_description: Find what costs a validator its rewards, or soon will
description:
  - Reads the host and the cluster and changes nothing.
  - C(bad) lists the checks that found a problem or could not be made.
options:
  status: {description: The report of the status module., type: dict, required: true}
  staked_identity: {description: Staked identity keypair on the host., type: path, required: true}
  vote_account: {description: Vote account address., type: str, required: true}
  local_rpc: {description: RPC of this validator., type: str, required: true}
  cluster_rpc: {description: RPC of the cluster., type: str, required: true}
  paths: {description: Directories whose disks must not fill up., type: list, elements: path, required: true}
  min_identity_sol: {description: What the block builder asks to keep on the identity., type: float}
  bam_boost: {description: State of the daily BAM Boost claim; empty when it is off., type: path}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.bam import LEGACY_END, is_legacy
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.bam_boost import unclaimed
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import pubkey
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.nvme import (
        controllers,
        health,
        read_log,
    )
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import (
        SIDECAR,
        VALIDATOR,
        as_running,
        process_of,
        settings,
    )
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import RpcError, rpc
except ImportError:  # unit tests import the file directly
    from bam import LEGACY_END, is_legacy
    from bam_boost import unclaimed
    from nvme import controllers, health, read_log

    from foreign import pubkey
    from service import SIDECAR, VALIDATOR, as_running, process_of, settings
    from solana import RpcError, rpc

SOL = 10**9
# Burned from the vote account at the start of every epoch. Agave 4.5: `get_vat_health_for_next_epoch`.
ADMISSION_FEE = 800_000_000
FEW_EPOCHS = 5
LOW_IDENTITY = SOL // 10
MAX_BEHIND = 128
# Mainnet, epoch 1124: 95 % of the validators skipped nothing, the worst 1 % skipped a tenth.
MAX_SKIPPED = 0.05
LEADER_WINDOW = 4
DISK_WARNING, DISK_PROBLEM = 90, 95
WORN_OUT = 90
# systemd logs this for a crash, not for a clean exit. Its restart counter includes `make restart`.
UNIT_FAILED = "d9b373ed55a64feb8242e02dbe79a49c"
WORST_FIRST = ("problem", "unknown", "warning", "ok")


class CannotRead(Exception):
    """A check that could not be made."""


def sol(lamports):
    return f"{lamports / SOL:.2f} SOL"


def check_service(status, crashes, enabled):
    if status["service"] != "active":
        return "problem", f"the validator is {status['service']}, see `journalctl -u {VALIDATOR}`"
    if not enabled:
        return "problem", f"the validator does not start after a reboot, run `systemctl enable {VALIDATOR}`"
    if crashes:
        return "warning", f"crashes in the last day: {crashes}, the log of the validator says why"
    return "ok", "the validator runs and starts after a reboot"


def check_sidecar(state, stopped):
    if stopped:
        return (
            "warning",
            f"the block builder's sidecar is off since {stopped['since']}: {stopped['reason']}; "
            "`make builder-start` turns it on",
        )
    if state == "active":
        return "ok", "the block builder's sidecar runs"
    return "problem", f"the block builder's sidecar is {state}, see `journalctl -u {SIDECAR}`"


def check_sync(status):
    behind = status["slots_behind"]
    if behind > MAX_BEHIND or status.get("health") != "ok":
        reason = status["errors"].get("health", "not healthy")
        level = "problem" if status.get("staked") else "warning"
        return level, f"{behind} slots behind the cluster ({reason})"
    return "ok", f"{behind} slots behind the cluster"


def check_votes(status):
    age = status["last_vote_age"]
    if not status["delinquent"]:
        return "ok", f"last vote {age} slots ago"
    if status["staked"]:
        return "problem", f"this node should vote, but the last vote was {age} slots ago"
    return "problem", f"nobody votes, the last vote was {age} slots ago; `make activate` starts it here"


def check_keys(vote, epoch, staked, voters):
    """The vote account must know the keys this host votes with, and its withdrawer must stay away."""
    if vote["nodePubkey"] != staked:
        return "problem", (
            f"the vote account belongs to {vote['nodePubkey']}, the identity here is {staked}; "
            "`make vote-account` gives it to this identity"
        )
    valid = [entry for entry in vote["authorizedVoters"] if entry["epoch"] <= epoch]
    voter = max(valid or vote["authorizedVoters"], key=lambda entry: entry["epoch"])["authorizedVoter"]
    if voter not in voters:
        return "problem", (
            f"the vote account accepts votes from {voter}, a key this node does not use; "
            "`make vote-account` lets the identity vote"
        )
    if vote["authorizedWithdrawer"] in voters | {staked}:
        return "warning", (
            "the withdrawer is a key of this server, so whoever takes the server can take the vote account's "
            "SOL. Give it to a key that stays offline: `solana vote-authorize-withdrawer-checked`"
        )
    return "ok", "the vote account belongs to this identity and accepts its votes"


def check_admission(vote, lamports, rent, epoch):
    """Without a BLS key and the fee at the start of an epoch, a validator sits out the one after it."""
    if not vote.get("blsPubkeyCompressed"):
        return "problem", (
            f"the vote account has no BLS key. Without one it earns nothing from epoch {epoch + 2} on; "
            "set it with `make vote-account`"
        )
    spare = lamports - rent - int(vote.get("pendingDelegatorRewards") or 0)
    epochs = max(0, spare // ADMISSION_FEE)
    text = f"the vote account holds {sol(lamports)}, enough for {epochs} epochs at {sol(ADMISSION_FEE)} each"
    if epochs == 0:
        return "problem", (
            f"{text}. Send it {sol(ADMISSION_FEE - spare)} or more before epoch {epoch + 1} starts, "
            f"or it cannot vote in epoch {epoch + 2}"
        )
    return ("warning" if epochs < FEW_EPOCHS else "ok"), text


def check_identity_balance(lamports, minimum_sol=None):
    if minimum_sol and lamports < minimum_sol * SOL:
        return "warning", (
            f"the identity holds {sol(lamports)}, Jito asks for {minimum_sol} SOL. "
            "Without the rent of its tip account a leader makes empty blocks and logs no error"
        )
    if lamports < LOW_IDENTITY:
        return "warning", f"the identity holds {sol(lamports)}. It pays for transactions such as tip accounts"
    return "ok", f"the identity holds {sol(lamports)}"


def read_json(path):
    return json.loads(path.read_text()) if path.exists() else None


def check_boost(state, now):
    if state is None:
        return "warning", "the BAM Boost claim has not run yet; `journalctl -u sv-bam-boost` says why"
    left = unclaimed(state)
    if left is None:
        return "ok", "BAM Boost is claimed by the server where the staked identity votes"
    days = (now - state["time"]) // 86400
    if days >= 3:
        return "warning", f"the BAM Boost claim ran {days} days ago. `journalctl -u sv-bam-boost` says why"
    epochs, lamports, age = left
    forward = state.get("forward")
    found = []
    if epochs:
        found.append(
            f"BAM Boost of {epochs} epochs, {lamports / 1e9:.3f} JitoSOL, is not claimed; "
            "Jito takes an epoch back after 20"
        )
    if forward and "error" in forward:
        found.append(f"the claimed JitoSOL did not go on to {forward['to']}")
    if found:
        level = "problem" if epochs and age >= 10 else "warning"
        return level, "; ".join(found) + ". `journalctl -u sv-bam-boost` says why"
    total = sum(e["lamports"] for e in state["epochs"])
    claimed = f"BAM Boost of {len(state['epochs'])} open epochs is claimed, {total / 1e9:.3f} JitoSOL"
    return "ok", claimed + (f", and it goes on to {forward['to']}" if forward else "")


def check_bam(state, today):
    if state["stopped"]:
        return (
            "warning",
            "BAM is off since `make builder-stop`, `make builder-start` turns it on without a restart",
        )
    if not state["scheduled"]:
        return "ok", "BAM waits: a node accepts this identity once it has leader slots in this epoch"
    if not state["connected"]:
        return "problem", (
            "not connected to BAM, although this identity has leader slots in this epoch. "
            "The lines with BAM in the validator's log say why"
        )
    node = state.get("node") or state["url"]
    if is_legacy(node) and not state.get("registry"):
        return "warning", (
            f"connected to BAM at {node}. Jito turns this address off on {LEGACY_END}, "
            f"in {(LEGACY_END - today).days} days; a client that follows the registry keeps working"
        )
    where = (
        f" at {state['node']}"
        if state.get("node")
        else f", its TPU is {state['tpu']}"
        if state.get("tpu")
        else ""
    )
    return "ok", f"connected to BAM{where}"


def numbers(version):
    """Return a release as numbers, or None for a pre-release."""
    found = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version or "")
    return tuple(map(int, found.groups())) if found else None


def check_version(nodes, accounts, identity):
    """Compare with the stake that runs the same client; other clients count their versions differently."""
    me = next((node for node in nodes if node["pubkey"] == identity), None)
    if me is None:
        raise CannotRead("this node is not in gossip")
    mine = numbers(me.get("version"))
    if mine is None:
        return "ok", f"runs {me.get('version')}, which has no release number to compare"
    stake = {}
    for account in accounts["current"]:
        stake[account["nodePubkey"]] = stake.get(account["nodePubkey"], 0) + account["activatedStake"]
    peers = [
        (numbers(node.get("version")), stake.get(node["pubkey"], 0))
        for node in nodes
        if node.get("clientId") == me.get("clientId") and node["pubkey"] != identity
    ]
    total = sum(amount for _, amount in peers)
    newer = sum(amount for version, amount in peers if version and version > mine)
    share = round(100 * newer / total) if total else 0
    text = f"runs {me['version']}, {share} % of the stake with this client runs a newer version"
    return ("warning" if share > 50 else "ok"), text


def check_blocks(production, identity):
    slots, blocks = production["value"]["byIdentity"].get(identity, (0, 0))
    skipped = slots - blocks
    if not slots:
        return "ok", "had no leader slot in this epoch yet"
    text = f"produced {blocks} of {slots} blocks in this epoch"
    if skipped >= LEADER_WINDOW and skipped > MAX_SKIPPED * slots:
        return "warning", f"{text}, most validators miss none"
    return "ok", text


def check_disks(usage):
    """Judge `{mount point: (used, available)}` in bytes."""
    percent = {mount: 100 * used / max(1, used + free) for mount, (used, free) in usage.items()}
    text = ", ".join(f"{mount} {value:.0f} % full" for mount, value in sorted(percent.items()))
    worst = max(percent.values())
    return "problem" if worst >= DISK_PROBLEM else "warning" if worst >= DISK_WARNING else "ok", text


def check_wear(name, log):
    disk = health(log)
    text = f"{name} has used {disk['used']} % of its rated writes, {disk['spare']} % spare blocks are left"
    if disk["failing"]:
        return "problem", f"{text}. The disk reports a failure, replace it"
    return ("warning" if disk["used"] >= WORN_OUT else "ok"), text


def check_clock(synchronised):
    if not synchronised:
        return "problem", "the clock is not synchronised, see `chronyc tracking`"
    return "ok", "the clock is synchronised"


def check_cpu(modes):
    """Judge the set of `(governor, energy preference)` over all CPUs."""
    slow = sorted({governor for governor, preference in modes if "performance" not in (governor, preference)})
    if slow:
        return "warning", f"the CPU saves power (governor {', '.join(slow)}), set it to `performance`"
    return "ok", "the CPU runs for performance"


def read_usage(paths):
    usage = {}
    for path in filter(os.path.isdir, paths):
        mount = os.path.realpath(path)
        while not os.path.ismount(mount):
            mount = os.path.dirname(mount)
        disk = os.statvfs(mount)
        usage[mount] = ((disk.f_blocks - disk.f_bfree) * disk.f_frsize, disk.f_bavail * disk.f_frsize)
    return usage


def read_cpu_modes():
    def text(path):
        return path.read_text().strip() if path.is_file() else ""

    directories = pathlib.Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq")
    return {(text(d / "scaling_governor"), text(d / "energy_performance_preference")) for d in directories}


def judge(name, check):
    """Run one check. What cannot be read is `unknown`, never `ok`."""
    try:
        level, message = check()
    except (CannotRead, RpcError, OSError, KeyError, TypeError, ValueError) as error:
        level, message = "unknown", f"could not check: {error if str(error) else type(error).__name__}"
    return {"check": name, "level": level, "message": message}


def known(status, *names):
    """Return the status report, or raise with the reason why a part of it is missing."""
    for name in names:
        if name in status["errors"]:
            raise CannotRead(status["errors"][name])
    return status


def main():
    module = AnsibleModule(
        argument_spec={
            "status": {"type": "dict", "required": True},
            "staked_identity": {"type": "path", "required": True},
            "vote_account": {"type": "str", "required": True},
            "local_rpc": {"type": "str", "required": True},
            "cluster_rpc": {"type": "str", "required": True},
            "paths": {"type": "list", "elements": "path", "required": True},
            "min_identity_sol": {"type": "float"},
            "bam_boost": {"type": "path"},
        },
        supports_check_mode=True,
    )
    status, process = module.params["status"], process_of(VALIDATOR)
    node = as_running(module.params, process)
    local, cluster = node["local_rpc"], node["cluster_rpc"]

    def unit(name, field):
        return module.run_command(["systemctl", "show", "--property", field, "--value", name])[1].strip()

    def enabled(name):
        return unit(name, "UnitFileState") == "enabled"

    def crashes():
        matches = [f"UNIT={VALIDATOR}", f"MESSAGE_ID={UNIT_FAILED}"]
        options = ["--since", "-24h", "--output", "cat", "--quiet"]
        code, output, error = module.run_command(["journalctl", *options, *matches])
        if code and error.strip():
            raise CannotRead(error.strip())
        return len(output.splitlines())

    def account(address):
        value = rpc(cluster, "getAccountInfo", [address, {"encoding": "jsonParsed"}])["value"]
        if value is None:
            raise CannotRead(f"account {address} does not exist")
        return value

    def vote():
        found = account(node["votes_for"])
        if not isinstance(found["data"], dict):
            raise CannotRead(f"{node['votes_for']} is not a vote account")
        return found, found["data"]["parsed"]["info"]

    def epoch():
        return rpc(cluster, "getEpochInfo")["epoch"]

    def staked():
        if not os.path.isfile(module.params["staked_identity"]):
            raise CannotRead("there is no staked identity on this host, run `make deploy`")
        return pubkey(module.params["staked_identity"])

    def keys():
        voters = {pubkey(key) for key in (settings(process)["voters"] if process else [])} or {staked()}
        return check_keys(vote()[1], epoch(), staked(), voters)

    def admission():
        found, info = vote()
        rent = rpc(cluster, "getMinimumBalanceForRentExemption", [found["space"]])
        return check_admission(info, found["lamports"], rent, epoch())

    def version():
        nodes, accounts = rpc(local, "getClusterNodes"), rpc(cluster, "getVoteAccounts")
        return check_version(nodes, accounts, known(status, "identity")["identity"])

    def disks():
        usage = read_usage(module.params["paths"])
        if not usage:
            raise CannotRead("none of the data directories exists")
        return check_disks(usage)

    def clock():
        return check_clock(
            module.run_command(["timedatectl", "show", "--property", "NTPSynchronized", "--value"])[1].strip()
            == "yes"
        )

    checks = [
        (
            "service",
            lambda: check_service(status, crashes(), enabled(VALIDATOR)),
        ),
        ("sync", lambda: check_sync(known(status, "slot"))),
        ("votes", lambda: check_votes(known(status, "last_vote", "identity"))),
        ("keys", keys),
        ("admission", admission),
        (
            "identity balance",
            lambda: check_identity_balance(
                rpc(cluster, "getBalance", [staked()])["value"], module.params["min_identity_sol"]
            ),
        ),
        (
            "blocks",
            lambda: check_blocks(rpc(cluster, "getBlockProduction", [{"identity": staked()}]), staked()),
        ),
        ("version", version),
        ("disk space", disks),
        ("clock", clock),
    ]
    if status["sidecar"]:
        checks.insert(1, ("sidecar", lambda: check_sidecar(status["sidecar"], status.get("sidecar_stopped"))))
    if "bam" in status or "bam" in status["errors"]:
        checks.insert(1, ("bam", lambda: check_bam(known(status, "bam")["bam"], datetime.date.today())))
    if module.params["bam_boost"]:
        boost = pathlib.Path(module.params["bam_boost"])
        checks.append(("bam boost", lambda: check_boost(read_json(boost), int(time.time()))))
    for device in controllers():
        name = os.path.basename(device)
        checks.append((f"disk {name}", lambda device=device, name=name: check_wear(name, read_log(device))))
    modes = read_cpu_modes()
    if modes:  # a virtual machine has none
        checks.append(("cpu", lambda: check_cpu(modes)))

    results = sorted(
        (judge(*check) for check in checks), key=lambda result: WORST_FIRST.index(result["level"])
    )
    lines = [f"{result['level']}: {result['check']}: {result['message']}" for result in results]
    bad = [line for line in lines if line.startswith(("problem: ", "unknown: "))]
    module.exit_json(changed=False, lines=lines, bad=bad, report={**status, "checks": results})


if __name__ == "__main__":
    main()
