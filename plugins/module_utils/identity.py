"""Move the voting identity between running validators. Runs as the user of the validator."""

import json
import mmap
import os
import time

try:
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import (
        environment,
        parse,
        pubkey,
    )
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import VALIDATOR, process_of
except ImportError:  # unit tests import the file directly
    from foreign import environment, parse, pubkey
    from service import VALIDATOR, process_of

# `set-identity` returns before the voting thread has switched; this line says that it has.
SWITCHED = "set-identity: from {} to {}"
LEVELS = ("off", "error", "warn", "info", "debug", "trace")


class Unknown(Exception):
    """The validator does not say which identity it runs, or it did not answer in time."""


def logs_the_switch(rust_log):
    """Say whether a validator with this RUST_LOG writes warnings of its voting thread."""
    best, level = -1, "error"
    for directive in (rust_log or "solana=info,agave=info").split("/")[0].split(","):
        target, equals, wanted = directive.strip().partition("=")
        if not equals:
            target, wanted = ("", target) if target.lower() in LEVELS else (target, "trace")
        if "agave_votor::event_handler".startswith(target) and len(target) >= best:
            best, level = len(target), wanted.lower()
    return level in LEVELS[2:]


class Validator:
    """The running validator of this host, or `process` None."""

    def __init__(self, module):
        self.module, self.process = module, process_of(VALIDATOR)
        if self.process:
            flags = parse(self.process["argv"])
            self.ledger = flags["--ledger"][0]
            self.link = flags["--identity"][0]
            self.voters = sorted(pubkey(voter) for voter in flags.get("--authorized-voter", []))
            self.log = flags.get("--log", [""])[0]
            keys = os.path.dirname(self.link)
            self.staked, self.unstaked = f"{keys}/staked.json", f"{keys}/unstaked.json"

    def run(self, *arguments):
        command = ["timeout", "20", self.process["program"], "--ledger", self.ledger, *arguments]
        code, output, error = self.module.run_command(command)
        if code == 124:
            raise Unknown(f"no answer to `{arguments[0]}` within 20 s")
        return code, output, error

    def identity(self):
        code, output, error = self.run("contact-info", "--output", "json")
        if code != 0:
            raise Unknown(error.strip() or output.strip())
        return json.loads(output)["id"]

    def switch(self, keypair, *flags):
        """Return the problem, or an empty string once the validator runs `keypair`."""
        code, output, error = self.run("set-identity", *flags, keypair)
        if code == 0 and self.identity() == pubkey(keypair):
            return ""
        return error.strip() or output.strip() or "the validator kept its identity"

    def history(self, identity):
        """The votes it has cast, always in the ledger. Without them the next voter could contradict them."""
        return f"{self.ledger}/vote_history-{identity}.bin"

    def confirms_the_switch(self):
        """Say whether `wait_until_silent` can work with this release and its log settings."""
        if not self.log or not logs_the_switch(environment(self.process["pid"]).get("RUST_LOG")):
            return False
        text = SWITCHED.partition("{}")[0].encode()
        with (
            open(self.process["image"], "rb") as file,
            mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as content,
        ):
            return content.find(text) >= 0

    def log_size(self):
        return os.path.getsize(self.log) if os.path.exists(self.log) else 0

    def wait_until_silent(self, old, new, log_size, seconds=10):
        """Return whether the voting thread has left the identity `old`."""
        line, deadline = SWITCHED.format(old, new).encode(), time.monotonic() + seconds
        while time.monotonic() < deadline:
            if os.path.exists(self.log):  # log rotation takes it away and starts a new one
                with open(self.log, "rb") as log:
                    log.seek(log_size if os.fstat(log.fileno()).st_size >= log_size else 0)
                    if line in log.read():
                        return True
            time.sleep(0.05)
        now = process_of(VALIDATOR)
        return now is None or now["pid"] != self.process["pid"]  # it ended, and boots as `new`
