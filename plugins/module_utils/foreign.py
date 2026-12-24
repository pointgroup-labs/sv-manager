"""Find validators on a host and compare their settings with a plan."""

import json
import os
import pathlib
import re

NAMES = ("agave-validator", "solana-validator", "fdctl", "firedancer")
SHORT = {"-i": "--identity", "-l": "--ledger", "-o": "--log"}
RENAMED = {
    "--limit-ledger-size": "--limit-blockstore-size",
    "--experimental-poh-pinned-cpu-core": "--poh-pinned-cpu-core",
}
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
# The vote history lives here. Without it the validator could contradict its own votes.
NEVER_ACCEPTED = ("--ledger", "--tower")
BUILDERS = {
    "--bam-url": "BAM",
    "--rakurai-activation-program-id": "Rakurai",
    "--enable-scheduler-bindings": "an external scheduler, such as Harmonic",
}
ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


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
        except OSError:
            continue  # it ended meanwhile
        position = next((i for i, word in enumerate(words[:2]) if os.path.basename(word) in NAMES), None)
        if position is None or not {"--identity", "-i", "run"} & set(words):
            continue  # `agave-validator exit` and other clients
        try:
            program = os.readlink(directory / "exe").removesuffix(" (deleted)")
        except OSError:
            program = words[position]
        if os.path.basename(program) not in NAMES:
            program = words[position]
        unit = re.search(r"/([^/\n]+\.service)", group)
        found.append(
            {
                "pid": int(directory.name),
                "unit": unit[1] if unit else None,
                "program": program,
                "argv": words[position + 1 :],
                "uid": uid,
            }
        )
    return found


def units(directories=("/etc/systemd/system", "/lib/systemd/system")):
    """Return the names of units that start a validator, directly or through a script."""
    names = set()
    for directory in directories:
        for path in pathlib.Path(directory).glob("*.service"):
            if not path.is_file() or path.name == "sv-validator.service":
                continue
            text = path.read_text(errors="replace")
            for script in re.findall(r"^ExecStart=[-@:+!]*(\S+)", text, re.M):
                script = pathlib.Path(script)
                if script.is_file() and script.stat().st_size < 1_000_000:
                    content = script.read_bytes()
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


def compare(old, new, accepted=()):
    """Return `(notes, problems, inventory)` for a move from flags `old` to flags `new`."""
    old = dict(old)
    ledger = old["--ledger"][0]
    old.setdefault("--accounts", [f"{ledger}/accounts"])
    old.setdefault("--snapshots", [ledger])
    notes, problems, inventory = [], [], {}

    def show(values):
        return " ".join(values) if values else "on"

    def suggest(flag, values):
        value = True if not values else values[0] if len(values) == 1 else values
        name, _, key = VARIABLES.get(flag, f"sv_flags.{flag}").partition(".")
        if not key:
            inventory[name] = value
            return
        inventory.setdefault(name, {})[key] = value
        if name == "sv_tpu":
            inventory[name]["mode"] = "relayer"

    for flag, values in sorted(old.items()):
        if flag in HANDLED or sorted(new.get(flag, ["?"])) == sorted(values):
            continue
        change = f"{flag}: {show(values)} -> {show(new[flag]) if flag in new else 'gone'}"
        if flag in accepted and flag not in NEVER_ACCEPTED:
            notes.append(f"{change} (accepted)")
        elif flag in BUILDERS and flag not in new:
            problems.append(f"{flag}: this validator works with {BUILDERS[flag]}; choose a sv_builder for it")
        elif flag not in new or flag in VARIABLES or flag in NEVER_ACCEPTED:
            problems.append(change)
            suggest(flag, values)
        else:
            notes.append(change)
    notes += [f"{flag}: new, {show(new[flag])}" for flag in sorted(set(new) - set(old) - set(HANDLED))]
    return notes, problems, inventory
