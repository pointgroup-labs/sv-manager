"""Find validators on a host and compare their settings with a plan."""

import hashlib
import json
import mmap
import os
import pathlib
import re

try:
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.bam import LEGACY_END, is_legacy
except ImportError:  # unit tests import the file directly
    from bam import LEGACY_END, is_legacy

NAMES = ("agave-validator", "solana-validator", "fdctl", "firedancer")
SHORT = {"-i": "--identity", "-l": "--ledger", "-o": "--log"}
RENAMED = {
    "--limit-ledger-size": "--limit-blockstore-size",
    "--experimental-poh-pinned-cpu-core": "--poh-pinned-cpu-core",
}
# Agave before 4.2 calls them experimental.
XDP_FLAGS = {
    f"--{prefix}xdp-{name}": key
    for prefix in ("", "experimental-retransmit-")
    for name, key in (("cpu-cores", "cores"), ("interface", "interface"), ("zero-copy", "zero_copy"))
}
# Set by systemd, the shell or the login, not by an operator for the validator.
USUAL_ENVIRONMENT = re.compile(
    "PATH|HOME|USER|LOGNAME|SHELL|LANG|LC_.*|PWD|OLDPWD|SHLVL|_|TERM|INVOCATION_ID|JOURNAL_STREAM"
    "|SYSTEMD_EXEC_PID|MEMORY_PRESSURE_.*|NOTIFY_SOCKET|MANAGERPID|[A-Z]+_DIRECTORY"
)
# Settings that have their own variable; the rest goes to sv_flags.
VARIABLES = {
    "--vote-account": "sv_vote_account",
    "--ledger": "sv_ledger_dir",
    "--accounts": "sv_accounts_dir",
    "--snapshots": "sv_snapshots_dir",
    "--rpc-port": "sv_rpc_port",
    "--gossip-port": "sv_gossip_port",
    "--dynamic-port-range": "sv_port_range",
    "--poh-pinned-cpu-core": "sv_poh_core",
    "--commission-bps": "sv_client_options.commission_bps",
    "--block-engine-url": "sv_builder_options.block_engine_url",
    "--relayer-url": "sv_tpu.relayer_url",
}
# The migration handles these itself.
HANDLED = ("--identity", "--authorized-voter", "--log")
# Two lists of public nodes serve the same purpose.
CLUSTER_FLAGS = ("--entrypoint", "--known-validator")
# The vote history lives here. Without it the validator could contradict its own votes.
NEVER_ACCEPTED = ("--ledger", "--tower")
# What a flag says about the block builder, and the builder of sv-manager that does the same.
BUILDERS = {
    "--bam-url": ("BAM", "bam"),
    "--rakurai-activation-program-id": ("Rakurai", None),
    "--enable-scheduler-bindings": ("an external scheduler, such as Harmonic", None),
}
TIP_FLAGS = (
    "--commission-bps",
    "--tip-payment-program-pubkey",
    "--tip-distribution-program-pubkey",
    "--merkle-root-upload-authority",
)
ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
# Settings of the old unit, as `systemctl show` gives them when unset. sv_service keeps the first four.
UNIT_SETTINGS = {
    "CPUAffinity": "",
    "Nice": "0",
    "MemoryMax": "infinity",
    "MemorySwapMax": "infinity",
    "ExecStartPre": "",
    "ExecStartPost": "",
    "BoundBy": "",
    "ConsistsOf": "",
}
CARRIED = ("CPUAffinity", "Nice", "MemoryMax", "MemorySwapMax")


def processes(proc="/proc"):
    """Return every running validator with its systemd unit, or None as the unit."""
    found = []
    for directory in pathlib.Path(proc).iterdir():
        if not directory.name.isdigit():
            continue
        try:
            words = (directory / "cmdline").read_text(errors="replace").rstrip("\0").split("\0")
            group = (directory / "cgroup").read_text()
            uid = directory.stat().st_uid
            parent = int((directory / "stat").read_text().rpartition(")")[2].split()[1])
        except OSError:
            continue  # it ended meanwhile
        position = next((i for i, word in enumerate(words[:2]) if os.path.basename(word) in NAMES), None)
        if position is None or not {"--identity", "-i", "run"} & set(words):
            continue  # `agave-validator exit` and other clients
        # The link works even after an upgrade deleted the file.
        program, image = words[position], words[position]
        try:
            target = os.readlink(directory / "exe").removesuffix(" (deleted)")
        except OSError:
            target = ""
        if os.path.basename(target) in NAMES:
            program, image = target, str(directory / "exe")
        unit = re.search(r"/([^/\n]+\.service)", group)
        found.append(
            {
                "pid": int(directory.name),
                "parent": parent,
                "unit": unit[1] if unit else None,
                "program": program,
                "image": image,
                "argv": words[position + 1 :],
                "uid": uid,
            }
        )
    # Firedancer has a second process with the same command line below the first.
    pids = {process["pid"] for process in found}
    return [process for process in found if process["parent"] not in pids]


def sidecars(names, proc="/proc"):
    """Return the running services among the programs `names`."""
    found = []
    for directory in pathlib.Path(proc).iterdir():
        try:
            words = (directory / "cmdline").read_text(errors="replace").rstrip("\0").split("\0")
            unit = re.search(r"/([^/\n]+\.service)", (directory / "cgroup").read_text())
        except OSError:
            continue
        for position, word in enumerate(words[:2]):  # a script comes after its interpreter
            if os.path.basename(word) in names and unit:
                found.append(
                    {
                        "name": os.path.basename(word),
                        "unit": unit[1],
                        "argv": words[position + 1 :],
                        "pid": int(directory.name),
                    }
                )
                break
    return found


def units(directories=("/etc/systemd/system", "/lib/systemd/system")):
    """Return the names of units that start a validator, directly or through a script."""
    names = set()
    for directory in directories:
        for path in pathlib.Path(directory).glob("*.service"):
            if not path.is_file() or path.name == "sv-validator.service":
                continue
            text = path.read_text(errors="replace")
            commands = re.findall(r"^ExecStart=[-@:+!]*(.+)", text, re.M)
            for word in " ".join(commands).split():
                script = pathlib.Path(word.strip("'\""))
                try:
                    small = script.is_file() and script.stat().st_size < 1_000_000
                    content = script.read_bytes() if small else b""
                except OSError:
                    continue  # not a path, such as a long token
                if content.startswith(b"#!"):
                    text += content.decode(errors="replace")
            starts_agave = re.search(r"\b(agave|solana)-validator\b", text) and "--identity" in text
            if starts_agave or re.search(r"\b(fdctl|firedancer)\b.*\brun\b", text):
                names.add(path.name)
    return sorted(names)


def parse(argv):
    """Turn a command line into `{flag: [values]}`; a bare flag has an empty list."""
    flags, current = {}, None
    for word in argv:
        if word.startswith("--") or word in SHORT:
            word, equals, value = word.partition("=")
            current = RENAMED.get(SHORT.get(word, word), SHORT.get(word, word))
            flags.setdefault(current, [])
            if equals:
                flags[current].append(value)
        elif current:
            flags[current].append(word)
    return flags


def pubkey(value):
    """Return an address unchanged and a keypair file as its address."""
    if not os.path.isfile(value):
        return value
    data = bytes(json.loads(pathlib.Path(value).read_text())[32:64])
    number, text = int.from_bytes(data, "big"), ""
    while number:
        number, digit = divmod(number, 58)
        text = ALPHABET[digit] + text
    return "1" * (len(data) - len(data.lstrip(b"\0"))) + text


def identify(image, reported, clients):
    """Return `(client, version)` of a binary, given the output of its `--version`."""
    version = re.search(r"\b(\d+\.\d+\.\d+[\w.-]*)", reported)
    client = re.search(r"\bclient:(\w+)", reported)
    client, version = client[1] if client else "unknown", version[1] if version else "unknown"
    with open(image, "rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as content:
        # A fork reports the id of its parent, so clients with a marker go first.
        for name, known in sorted(clients.items(), key=lambda item: "marker" not in item[1]):
            if known["id"] == client and content.find(known.get("marker", "").encode()) >= 0:
                return name, version
    return client, version


def unit_settings(unit, show, planned, accepted=()):
    """Like `compare`, for the old unit; `show(name)` reads one from systemd; `planned` is sv_service."""
    notes, problems, inventory = [], [], {}
    for name, unset in UNIT_SETTINGS.items():
        old, new = show(name), planned.get(name)
        if name not in CARRIED:
            if old != unset:
                notes.append(f"{unit} has {name} {old}, not carried over")
        elif _unit_value(old) == _unit_value(unset if new is None else new):
            continue
        elif old == unset:
            notes.append(f"{name}: new, {new}")
        elif name in accepted:
            notes.append(f"{name}: {old} -> {new if new is not None else 'gone'} (accepted)")
        else:
            problems.append(f"{name}: {old} -> {new if new is not None else 'gone'}; see sv_service")
            inventory.setdefault("sv_service", {})[name] = int(old) if name == "Nice" else old
    return notes, problems, inventory


def _unit_value(value):
    """Return a setting in one form: systemd shows 1000G as bytes and 2,3 as 2-3."""
    value = str(value).strip()
    size = re.fullmatch(r"(\d+)([KMGTP]?)", value)
    if size:
        return int(size[1]) * 1024 ** "_KMGTP".index(size[2] or "_")
    if re.fullmatch(r"\d+(-\d+)?([ ,]+\d+(-\d+)?)*", value):
        cpus = set()
        for part in re.split(r"[ ,]+", value):
            low, _, high = part.partition("-")
            cpus.update(range(int(low), int(high or low) + 1))
        return sorted(cpus)
    return value


def compare_sidecar(old, process, new, builder, accepted=()):
    """Like `compare`, for a builder's process. The plan runs `process` with the command line `new`."""
    if old["name"] != process:
        change = f"{old['name']}: runs beside this validator -> gone"
        if old["name"] in accepted:
            return [f"{change} (accepted)"], [], {}
        return [], [change], {"sv_builder": builder}
    notes, problems, new = [], [], parse(new)
    for flag, values in sorted(parse(old["argv"]).items()):
        flag = {"--relayer-url": "--remote-tpu-url"}.get(flag, flag)
        # Since Agave 4.4 the validator takes the tip flags; `compare` looks at them there.
        if flag in ("--ledger", "--log", *TIP_FLAGS) or new.get(flag) == values:
            continue
        change = f"{old['name']} {flag}: {' '.join(values)} -> {' '.join(new.get(flag, ['gone']))}"
        if flag in accepted:
            notes.append(f"{change} (accepted)")
        else:
            problems.append(f"{change}; see sv_builder_options")
    return notes, problems, {}


def missing_sidecar(process, stopped, accepted=()):
    """Like `compare`, for the builder's `process` that the plan runs and nothing runs now."""
    if stopped:
        return [f"{process}: not running -> stays off since {stopped['since']}: {stopped['reason']}"], [], {}
    change = f"{process}: not running -> runs beside the validator"
    if process in accepted:
        return [f"{change} (accepted)"], [], {}
    return [], [f"{change}; accept it, or keep it off with `make builder-stop` first"], {}


def compare_client(old, new, clients, accepted=()):
    """Return `(notes, problems, inventory)` for a move from `(client, version)` to another."""
    notes, problems, inventory = [], [], {}
    for what, before, after in zip(("client", "version"), old, new, strict=True):
        if before == after:
            continue
        if what in accepted:
            notes.append(f"{what}: {before} -> {after} (accepted)")
            continue
        problems.append(f"{what}: {before} -> {after}")
        if what == "version":
            inventory["sv_client_version"] = before
        elif before in clients:
            inventory["sv_client"] = before
    return notes, problems, inventory


def environment(pid):
    """Return the environment a process was started with."""
    words = pathlib.Path(f"/proc/{pid}/environ").read_text(errors="replace").split("\0")
    return dict(word.split("=", 1) for word in words if "=" in word)


def compare_environment(old, new, accepted=(), what="environment variable", where="sv_environment"):
    """Like `compare`. `new` holds SHA-256 sums; values may be secrets and are never shown."""
    notes, problems = [], []
    for name, value in sorted(old.items()):
        if USUAL_ENVIRONMENT.fullmatch(name) and name not in new:
            continue
        if new.get(name) == hashlib.sha256(value.encode()).hexdigest():
            continue
        change = f"{what} {name}: {'another value' if name in new else 'gone'}"
        if name in accepted:
            notes.append(f"{change} (accepted)")
        else:
            problems.append(f"{change}; its value belongs in {where}")
    notes += [f"{what} {name}: new" for name in sorted(set(new) - set(old))]
    return notes, problems, {}


def xdp(flags, version):
    """Take the XDP flags out of `flags` and return them as `sv_xdp`; empty means off."""
    found = {key: flags.pop(flag) for flag, key in XDP_FLAGS.items() if flag in flags}
    flags.pop("--no-xdp-zero-copy", None)
    on_by_default = tuple(map(int, version.split(".")[:2])) >= (4, 2)
    if flags.pop("--no-xdp", None) is not None or not ("cores" in found or on_by_default):
        return {}
    settings = {"cores": found["cores"][0] if "cores" in found else "auto"}
    if "interface" in found:
        settings["interface"] = found["interface"][0]
    if "zero_copy" in found:
        settings["zero_copy"] = True
    return settings


def compare_bam(old, new):
    """Take the BAM flags out of both; return `(notes, problems, inventory)` when both connect to BAM."""
    url, direct = (old.pop("--bam-url", None) or [""])[0], old.pop("--bam-direct", None) is not None
    planned = (new.pop("--bam-url", None) or [""])[0]
    new.pop("--bam-direct", None)
    change = f"--bam-url: {url} -> {planned}"
    if url == planned:
        return [], [], {}
    if direct:
        return [], [f"{change}; it used this node only"], {"sv_builder_options": {"node_url": url}}
    if is_legacy(url) or ".bam.jito.wtf" in url:
        return (
            [f"{change}, the registry, which picks the nearest node; the old address ends on {LEGACY_END}"],
            [],
            {},
        )
    return [], [change], {"sv_builder_options": {"registry_url": url}}


def compare(old, new, accepted=(), versions=("0.0", "0.0")):
    """Return `(notes, problems, inventory)` for a move from flags `old` to flags `new`."""
    old, new = dict(old), dict(new)
    ledger = old["--ledger"][0]
    old.setdefault("--accounts", [f"{ledger}/accounts"])
    old.setdefault("--snapshots", [ledger])
    notes, problems, inventory = [], [], {}

    def show(values):
        return " ".join(values) if values else "on"

    def suggest(flag, values):
        values = [int(v) if re.fullmatch("0|[1-9][0-9]*", v) else v for v in values]
        value = True if not values else values[0] if len(values) == 1 else values
        name, _, key = VARIABLES.get(flag, f"sv_flags.{flag}").partition(".")
        if not key:
            inventory[name] = value
            return
        inventory.setdefault(name, {})[key] = value
        if name == "sv_tpu":
            inventory[name]["mode"] = "relayer"

    if "--bam-url" in old and "--bam-url" in new:
        bam_notes, bam_problems, bam_inventory = compare_bam(old, new)
        notes += bam_notes
        if "--bam-url" in accepted:
            notes += [f"{problem} (accepted)" for problem in bam_problems]
        else:
            problems += bam_problems
            inventory.update(bam_inventory)

    old_xdp, new_xdp = xdp(old, versions[0]), xdp(new, versions[1])
    if old_xdp != new_xdp:
        change = (
            f"XDP: {json.dumps(old_xdp) if old_xdp else 'off'} -> {json.dumps(new_xdp) if new_xdp else 'off'}"
        )
        if "xdp" in accepted:
            notes.append(f"{change} (accepted)")
        else:
            problems.append(change)
            inventory["sv_xdp"] = old_xdp

    for flag, values in sorted(old.items()):
        if flag in HANDLED or sorted(new.get(flag, ["?"])) == sorted(values):
            continue
        change = f"{flag}: {show(values)} -> {show(new[flag]) if flag in new else 'gone'}"
        if flag in accepted and flag not in NEVER_ACCEPTED:
            notes.append(f"{change} (accepted)")
        elif flag in BUILDERS and flag not in new:
            builder, ours = BUILDERS[flag]
            problems.append(
                f"{flag}: this validator works with {builder}, the planned builder does not. "
                f"{f'Set sv_builder: {ours}' if ours else 'Choose another sv_builder'}, "
                f"or give it up with sv_migrate_accept: [{flag}]"
            )
            if ours:
                inventory["sv_builder"] = ours
        elif flag in CLUSTER_FLAGS and flag in new:
            notes.append(change)
        else:
            problems.append(change)
            suggest(flag, values)
    notes += [f"{flag}: new, {show(new[flag])}" for flag in sorted(set(new) - set(old) - set(HANDLED))]
    return notes, problems, inventory
