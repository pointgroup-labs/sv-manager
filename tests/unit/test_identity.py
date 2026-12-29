import json
import pwd

import identity
import pytest
from identity import Agave, Firedancer, Unknown

from foreign import pubkey
from service import as_running, goes_back, settings
from solana import RpcError, ask

LOG = 'Log at "{}"\nWARNING 12-25 22:55:29.4 main      fd_boot.c(256): slow\n'


class Module:
    """Runs no program: `answers` has the result of each command by its name."""

    def __init__(self, **answers):
        self.answers, self.commands = answers, []

    def run_command(self, command):
        words = command[2:]  # without `timeout 20`
        self.commands.append(words[1:])
        name = next(word for word in words if word in self.answers)
        return self.answers[name]


@pytest.fixture
def running(tmp_path):
    """A Firedancer started from a bundle, with real key files."""
    for number, name in enumerate(("staked", "unstaked"), 1):
        (tmp_path / f"{name}.json").write_text(json.dumps([number] * 64))
    node = {
        "identity": str(tmp_path / "identity.json"),
        "ledger": str(tmp_path),
        "log": "/l",
        "rpc_port": 8898,
        "vote_account": "V",
        "voters": [str(tmp_path / "staked.json")],
    }
    (tmp_path / "node.json").write_text(json.dumps(node))
    config = str(tmp_path / "config.toml")
    return {"program": "/r/firedancer", "argv": ["run", "--config", config], "pid": 1, "uid": 0}


def switched_to(keypair):
    return {"set-identity": (0, "", ""), "get-identity": (0, f"{pubkey(keypair)}\n", "")}


def test_both_families_describe_themselves_alike(running, tmp_path):
    agave = {"argv": ["--ledger", "/l", "--rpc-port", "1", "--identity", "/k", "--vote-account", "V"]}
    assert settings(agave).keys() == settings(running).keys()
    node = as_running({"vote_account": "X"}, running)
    assert (node["local_rpc"], node["votes_for"]) == ("http://127.0.0.1:8898", "V")
    assert node["ledger"] == str(tmp_path)


@pytest.mark.parametrize(
    "files, used",
    [
        ({}, None),
        ({".bin": "votes", ".bin.bak": "older"}, ".bin"),
        ({".bin.bak": "votes"}, ".bin.bak"),
        ({".bin": "", ".bin.bak": "votes"}, ".bin.bak"),
        ({".bin": ""}, None),
    ],
)
def test_firedancer_goes_on_with_the_votes_it_has(running, tmp_path, files, used):
    keypair = str(tmp_path / "staked.json")
    for ending, text in files.items():
        (tmp_path / f"vote_history-{pubkey(keypair)}{ending}").write_text(text)
    module = Module(**switched_to(keypair))
    assert Firedancer(module, running).start_voting(keypair) == ""
    history = ["--vote-history-file", f"{tmp_path}/vote_history-{pubkey(keypair)}{used}"] if used else []
    assert module.commands[0] == ["set-identity", "--config", running["argv"][-1], *history, keypair]


def test_firedancer_that_keeps_its_identity_is_a_problem(running, tmp_path):
    answers = switched_to(str(tmp_path / "unstaked.json"))
    problem = Firedancer(Module(**answers), running).start_voting(str(tmp_path / "staked.json"))
    assert "kept its identity" in problem


def test_firedancer_leaves_its_last_votes_in_the_backup(running, tmp_path):
    module = Module(**switched_to(str(tmp_path / "unstaked.json")))
    validator = Firedancer(module, running)
    assert validator.stop_voting("S") == ""
    assert module.commands[0][-1] == str(tmp_path / "unstaked.json") and len(module.commands[0]) == 4
    assert validator.final_history("S") == f"{tmp_path}/vote_history-S.bin.bak"


def test_firedancer_never_goes_on_without_votes(running, tmp_path):
    """It would take a missing file for a key that never voted."""
    keypair = str(tmp_path / "staked.json")
    module = Module(**switched_to(keypair))
    path = tmp_path / f"vote_history-{pubkey(keypair)}.bin"
    path.write_text("")
    assert "is missing" in Firedancer(module, running).go_on(keypair)
    assert module.commands == []
    path.write_text("votes")
    assert Firedancer(module, running).go_on(keypair) == ""
    assert module.commands[0][3:5] == ["--vote-history-file", str(path)]


def test_an_error_of_firedancer_is_one_line(running):
    error = (
        LOG.format("/var/log/x") + "ERR     12-25 22:55:31.3 main      adminctl_client.c(92): Nobody runs.\n"
    )
    with pytest.raises(Unknown, match="^Nobody runs.$"):
        Firedancer(Module(**{"get-identity": (1, "", error)}), running).identity()
    with pytest.raises(Unknown, match="within 20 s"):
        Firedancer(Module(**{"get-identity": (124, "", "")}), running).identity()


def test_a_logged_identity_is_no_identity(running):
    """Whatever it prints besides goes to standard error."""
    answers = {"get-identity": (0, "Me\n", LOG.format("/tmp/fd-1_a"))}
    assert Firedancer(Module(**answers), running).identity() == "Me"


def test_agave_is_told_when_there_is_no_history(running, tmp_path):
    keypair = str(tmp_path / "staked.json")
    process = {
        "program": "/r/agave-validator",
        "argv": ["--ledger", str(tmp_path), "--identity", str(tmp_path / "identity.json")],
    }
    module = Module(
        **{"set-identity": (0, "", ""), "contact-info": (0, json.dumps({"id": pubkey(keypair)}), "")}
    )
    assert Agave(module, process).start_voting(keypair) == ""
    assert "--do-not-require-vote-history" in module.commands[0]
    (tmp_path / f"vote_history-{pubkey(keypair)}.bin").write_text("votes")
    Agave(module, process).start_voting(keypair)
    assert "--do-not-require-vote-history" not in module.commands[2]


def test_no_warning_about_a_saved_state_that_firedancer_lacks(running, tmp_path):
    (tmp_path / "start.sh").write_text("/o/releases/jito-4.5.2-0123456789ab/bin/agave-validator")
    running["program"] = "/o/releases/firedancer-26.11.5-0123456789ab/bin/firedancer"
    assert goes_back(running, tmp_path) == ""


def test_only_a_missing_method_is_asked_elsewhere():
    def call(url, method, params):
        if url == "local":
            raise RpcError(method, code=code)
        return url

    node = {"local_rpc": "local", "cluster_rpc": "cluster"}
    code = 501
    assert ask(node, "getVoteAccounts", call=call) == "cluster"
    code = None
    with pytest.raises(RpcError):
        ask(node, "getVoteAccounts", call=call)


def test_root_asks_the_validator_as_its_owner(monkeypatch):
    calls = []

    class Recorder:
        def run_command(self, command):
            calls.append(command)
            return 0, "", ""

    argv = ["--ledger", "/l", "--identity", "/k/i.json"]
    process = {"program": "/r/agave-validator", "argv": argv, "uid": 1}
    monkeypatch.setattr(identity.os, "geteuid", lambda: 0)
    asked = ["set-bam-config", "--bam-url"]
    Agave(Recorder(), process).run(*asked)
    assert calls[0][:4] == ["runuser", "-u", pwd.getpwuid(1).pw_name, "--"]
    assert calls[0][4:] == ["timeout", "20", "/r/agave-validator", "--ledger", "/l", *asked]
