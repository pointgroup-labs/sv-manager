#!/usr/bin/python
"""Judge the state of one node: what already costs rewards, and what soon will."""

import ctypes
import fcntl
import glob
import os
import pathlib
import re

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
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import parse, pubkey
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import (
        SIDECAR,
        VALIDATOR,
        as_running,
        process_of,
    )
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import RpcError, rpc
except ImportError:  # unit tests import the file directly
    from foreign import parse, pubkey
    from service import SIDECAR, VALIDATOR, as_running, process_of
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


def check_sidecar(state, enabled):
    if state == "active":
        return "ok", "the block builder's sidecar runs"
    if not enabled:
        return "warning", "the block builder's sidecar is stopped, `make restart` starts it again"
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
    """The vote account must know the keys this host votes with."""
    if vote["nodePubkey"] != staked:
        return "problem", f"the vote account belongs to {vote['nodePubkey']}, the identity here is {staked}"
    valid = [entry for entry in vote["authorizedVoters"] if entry["epoch"] <= epoch]
    voter = max(valid or vote["authorizedVoters"], key=lambda entry: entry["epoch"])["authorizedVoter"]
    if voter not in voters:
        return "problem", f"the vote account accepts votes from {voter}, a key this node does not use"
    return "ok", "the vote account belongs to this identity and accepts its votes"


def check_admission(vote, lamports, rent, epoch):
    """Without a BLS key and the fee at the start of an epoch, a validator sits out the one after it."""
    if not vote.get("blsPubkeyCompressed"):
        return "problem", (
            f"the vote account has no BLS key. Without one it earns nothing from epoch {epoch + 2} on; "
            "set it with `solana vote-authorize-voter-checked`"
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


def check_identity_balance(lamports):
    if lamports < LOW_IDENTITY:
        return "warning", f"the identity holds {sol(lamports)}. It pays for transactions such as tip accounts"
    return "ok", f"the identity holds {sol(lamports)}"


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
    """Judge an NVMe health log (page 2, NVM Express base specification)."""
    warning, spare, spare_limit, used = log[0], log[3], log[4], log[5]
    text = f"{name} has used {used} % of its rated writes, {spare} % spare blocks are left"
    if warning & 0b1101 or spare < spare_limit:  # spare blocks low, unreliable, or read-only
        return "problem", f"{text}. The disk reports a failure, replace it"
    return ("warning" if used >= WORN_OUT else "ok"), text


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


class AdminCommand(ctypes.Structure):
    """`struct nvme_admin_cmd` of linux/nvme_ioctl.h."""

    _fields_ = [
        ("opcode", ctypes.c_uint8),
        ("flags", ctypes.c_uint8),
        ("reserved", ctypes.c_uint16),
        ("namespace", ctypes.c_uint32),
        ("cdw2", ctypes.c_uint32),
        ("cdw3", ctypes.c_uint32),
        ("metadata", ctypes.c_uint64),
        ("address", ctypes.c_uint64),
        ("metadata_length", ctypes.c_uint32),
        ("length", ctypes.c_uint32),
        *((f"cdw{n}", ctypes.c_uint32) for n in range(10, 16)),
        ("timeout_ms", ctypes.c_uint32),
        ("result", ctypes.c_uint32),
    ]


NVME_ADMIN_COMMAND = 0xC0484E41  # _IOWR('N', 0x41, struct nvme_admin_cmd)
GET_LOG_PAGE, HEALTH_LOG, ALL_NAMESPACES = 0x02, 0x02, 0xFFFFFFFF


def read_wear(device):
    """Return the health log of an NVMe controller. Saves the host a package for it."""
    log = ctypes.create_string_buffer(512)
    command = AdminCommand(
        opcode=GET_LOG_PAGE,
        namespace=ALL_NAMESPACES,
        address=ctypes.addressof(log),
        length=len(log),
        cdw10=(len(log) // 4 - 1) << 16 | HEALTH_LOG,
        timeout_ms=5000,
    )
    descriptor = os.open(device, os.O_RDONLY)
    try:
        status = fcntl.ioctl(descriptor, NVME_ADMIN_COMMAND, command)
    finally:
        os.close(descriptor)
    if status:
        raise OSError(f"{device} answered with NVMe status {status:#x}")
    return log.raw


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
        flags = parse(process["argv"]) if process else {}
        voters = {pubkey(key) for key in flags.get("--authorized-voter") or []} or {staked()}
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
        ("identity balance", lambda: check_identity_balance(rpc(cluster, "getBalance", [staked()])["value"])),
        (
            "blocks",
            lambda: check_blocks(rpc(cluster, "getBlockProduction", [{"identity": staked()}]), staked()),
        ),
        ("version", version),
        ("disk space", disks),
        ("clock", clock),
    ]
    if status["sidecar"]:
        checks.insert(1, ("sidecar", lambda: check_sidecar(status["sidecar"], enabled(SIDECAR))))
    for device in sorted(glob.glob("/dev/nvme[0-9]*")):
        if re.fullmatch(r"/dev/nvme\d+", device):
            name = os.path.basename(device)
            checks.append(
                (f"disk {name}", lambda device=device, name=name: check_wear(name, read_wear(device)))
            )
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
