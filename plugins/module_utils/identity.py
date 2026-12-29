"""Move the voting identity between running validators. Runs as the user of the validator."""

import json
import mmap
import os
import pwd
import re
import time

try:
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import environment, pubkey
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import (
        VALIDATOR,
        exits_by_command,
        process_of,
        settings,
    )
except ImportError:  # unit tests import the file directly
    from foreign import environment, pubkey
    from service import VALIDATOR, exits_by_command, process_of, settings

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


def validator_of(module):
    """Return the running validator of this host, or one whose `process` is None."""
    process = process_of(VALIDATOR)
    return (Agave if process is None or exits_by_command(process) else Firedancer)(module, process)


class Validator:
    """A running validator. `proven` says whether its votes have moved between real servers already."""

    proven = False

    def __init__(self, module, process):
        self.module, self.process = module, process
        if process:
            running = settings(process)
            self.ledger, self.link, self.log = running["ledger"], running["identity"], running["log"]
            self.voters = sorted(pubkey(voter) for voter in running["voters"])
            keys = os.path.dirname(self.link)
            self.staked, self.unstaked = f"{keys}/staked.json", f"{keys}/unstaked.json"

    def run(self, *arguments):
        command = ["timeout", "20", *self.command(*arguments)]
        if os.geteuid() == 0 and self.process["uid"] != 0:
            # Agave's client drops root's capabilities, and then cannot enter the owner's ledger (mode 0750).
            command = ["runuser", "-u", pwd.getpwuid(self.process["uid"]).pw_name, "--", *command]
        code, output, error = self.module.run_command(command)
        if code == 124:
            raise Unknown(f"no answer to `{arguments[0]}` within 20 s")
        return code, output, error

    def switch(self, keypair, *flags):
        """Return the problem, or an empty string once the validator runs `keypair`."""
        code, output, error = self.run("set-identity", *flags, keypair)
        self.switched_at = time.time()
        if code == 0 and self.identity() == pubkey(keypair):
            return ""
        return error.strip() or output.strip() or "the validator kept its identity"

    def history(self, identity):
        """The votes it has cast, always in the ledger. Without them the next voter could contradict them."""
        return f"{self.ledger}/vote_history-{identity}.bin"

    def final_history(self, identity):
        """The same, after it has switched away from `identity`."""
        return self.history(identity)


class Firedancer(Validator):
    """It finds the running validator by itself, through shared memory.

    It answers only between two commands, so an answer after a switch proves that every part has switched.
    """

    def command(self, *arguments):
        # Without its file even these commands plan for the default threads, and refuse if those do not fit.
        config = self.process["argv"][self.process["argv"].index("--config") + 1]
        return [self.process["program"], arguments[0], "--config", config, *arguments[1:]]

    def run(self, *arguments):
        code, output, error = super().run(*arguments)
        return code, output, "\n".join(re.findall(r"^ERR .*?\): (.+)", error, re.M)) or error

    def identity(self):
        code, output, error = self.run("get-identity")
        if code != 0:
            raise Unknown(error.strip())
        return output.strip()

    def start_voting(self, keypair):
        """Switch to `keypair` when nobody votes with it."""
        path = self.history(pubkey(keypair))
        # It renames the file when it switches away. An empty file cannot be read.
        history = next((p for p in (path, f"{path}.bak") if os.path.exists(p) and os.path.getsize(p)), None)
        return self.switch(keypair, *(["--vote-history-file", history] if history else []))

    def go_on(self, keypair):
        """Switch to `keypair` with the votes that are here."""
        path = self.history(pubkey(keypair))
        if not any(os.path.exists(p) and os.path.getsize(p) for p in (path, f"{path}.bak")):
            return f"{path} is missing"  # it would take that for a key that never voted
        return self.start_voting(keypair)

    def final_history(self, identity):
        return f"{self.history(identity)}.bak"

    def confirms_the_switch(self):
        return True

    def stop_voting(self, identity):
        return self.switch(self.unstaked)


class Agave(Validator):
    proven = True

    def command(self, *arguments):
        return [self.process["program"], "--ledger", self.ledger, *arguments]

    def identity(self):
        code, output, error = self.run("contact-info", "--output", "json")
        if code != 0:
            raise Unknown(error.strip() or output.strip())
        return json.loads(output)["id"]

    def start_voting(self, keypair):
        """Switch to `keypair` when nobody votes with it."""
        known = os.path.exists(self.history(pubkey(keypair)))
        return self.switch(keypair, *([] if known else ["--do-not-require-vote-history"]))

    def go_on(self, keypair):
        """Switch to `keypair` with the votes that are here; it refuses by itself without them."""
        return self.switch(keypair)

    def stop_voting(self, identity):
        """Return the problem, or an empty string once the voting thread has left `identity`."""
        log_size = self.log_size()
        code, output, error = self.run("set-identity", self.unstaked)
        if code != 0:
            return error.strip() or output.strip()
        if not self.wait_until_silent(identity, pubkey(self.unstaked), log_size):
            return f"{self.log} does not confirm that voting has stopped"
        return ""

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
            time.sleep(0.01)
        now = process_of(VALIDATOR)
        return now is None or now["pid"] != self.process["pid"]  # it ended, and boots as `new`
