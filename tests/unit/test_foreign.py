import hashlib
import json

import pytest

from foreign import (
    UNIT_SETTINGS,
    compare,
    compare_client,
    compare_environment,
    compare_sidecar,
    identify,
    missing_sidecar,
    parse,
    processes,
    pubkey,
    sidecars,
    unit_settings,
    units,
    xdp,
)
from handover import judge
from service import as_running, goes_back, is_same_file
from solana import Refused

OLD = {"--ledger": ["/l"], "--accounts": ["/a"], "--snapshots": ["/s"], "--identity": ["/k"]}


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def test_parse_understands_every_spelling():
    argv = ["run", "-l", "/l", "--entrypoint", "a", "--entrypoint=b", "--no-xdp", "--limit-ledger-size", "5"]
    assert parse(argv) == {
        "--ledger": ["/l"],
        "--entrypoint": ["a", "b"],
        "--no-xdp": [],
        "--limit-blockstore-size": ["5"],
    }


def test_equal_settings_need_nothing():
    assert compare(OLD, {**OLD, "--identity": ["/other"]}) == ([], [], {})


def test_a_lost_flag_is_a_problem_until_it_is_accepted():
    old = {**OLD, "--no-snapshots": [], "--shred-receiver-address": ["1:1", "2:2"]}
    _, problems, inventory = compare(old, OLD)
    assert len(problems) == 2
    assert inventory == {"sv_flags": {"--no-snapshots": True, "--shred-receiver-address": ["1:1", "2:2"]}}
    notes, problems, _ = compare(old, OLD, ["--no-snapshots", "--shred-receiver-address"])
    assert not problems and len(notes) == 2


def test_settings_with_a_variable_are_suggested_by_name():
    old = {**OLD, "--rpc-port": ["9999"], "--commission-bps": ["500"], "--relayer-url": ["http://r"]}
    _, problems, inventory = compare(old, {**OLD, "--rpc-port": ["8899"], "--commission-bps": ["800"]})
    assert len(problems) == 3
    assert inventory == {
        "sv_rpc_port": 9999,
        "sv_client_options": {"commission_bps": 500},
        "sv_tpu": {"mode": "relayer", "relayer_url": "http://r"},
    }


def test_the_vote_history_cannot_be_given_up():
    old, new = {**OLD, "--tower": ["/t"]}, {**OLD, "--ledger": ["/new"]}
    _, problems, _ = compare(old, new, ["--ledger", "--tower"])
    assert len(problems) == 2


def test_another_value_needs_a_decision_too():
    old = {**OLD, "--rpc-bind-address": ["0.0.0.0"], "--entrypoint": ["a"]}
    new = {**OLD, "--rpc-bind-address": ["127.0.0.1"], "--entrypoint": ["b"]}
    notes, problems, inventory = compare(old, new)
    assert len(notes) == 1 and len(problems) == 1
    assert inventory == {"sv_flags": {"--rpc-bind-address": "0.0.0.0"}}


def test_default_directories_count():
    _, _, inventory = compare({"--ledger": ["/l"]}, {**OLD})
    assert inventory == {"sv_accounts_dir": "/l/accounts", "sv_snapshots_dir": "/l"}


def test_an_unsupported_builder_is_named():
    _, problems, inventory = compare({**OLD, "--bam-url": ["x"]}, OLD)
    assert "Set sv_builder: bam" in problems[0] and inventory == {"sv_builder": "bam"}
    _, problems, inventory = compare({**OLD, "--rakurai-activation-program-id": ["x"]}, OLD)
    assert "Choose another sv_builder" in problems[0] and inventory == {}


REGISTRY = ["https://mainnet.registry.bam.jito.wtf/v1/nodes"]


@pytest.mark.parametrize(
    "url", ["http://frankfurt.mainnet.bam.jito.wtf", "http://mainnet.bam.jito.wtf:50055"]
)
def test_an_old_bam_address_becomes_the_registry(url):
    notes, problems, inventory = compare({**OLD, "--bam-url": [url]}, {**OLD, "--bam-url": REGISTRY})
    assert problems == [] and inventory == {} and "ends on 2027-02-01" in notes[0]


def test_a_fixed_or_private_bam_node_is_kept():
    old = {**OLD, "--bam-url": ["https://203.0.113.1:50056"], "--bam-direct": []}
    _, problems, inventory = compare(old, {**OLD, "--bam-url": REGISTRY})
    assert "this node only" in problems[0]
    assert inventory == {"sv_builder_options": {"node_url": "https://203.0.113.1:50056"}}
    _, _, inventory = compare(
        {**OLD, "--bam-url": ["https://r.example/v1/nodes"]}, {**OLD, "--bam-url": REGISTRY}
    )
    assert inventory == {"sv_builder_options": {"registry_url": "https://r.example/v1/nodes"}}
    notes, problems, _ = compare(old, {**OLD, "--bam-url": REGISTRY}, ["--bam-url"])
    assert problems == [] and notes[0].endswith("(accepted)")
    assert compare({**OLD, "--bam-url": REGISTRY}, {**OLD, "--bam-url": REGISTRY}) == ([], [], {})


CLIENTS = {"jito": {"id": "JitoLabs"}, "fork": {"id": "JitoLabs", "marker": "FORK_MARK"}}


@pytest.mark.parametrize(
    "content, reported, expected",
    [
        ("x", "JitoLabs", "jito"),
        ("x" * 5000 + "FORK_MARK", "JitoLabs", "fork"),
        ("x", "HarmonicAgave", "HarmonicAgave"),
    ],
)
def test_a_fork_is_told_apart_by_its_marker(tmp_path, content, reported, expected):
    binary = tmp_path / "agave-validator"
    binary.write_text(content)
    version = f"agave-validator 4.5.1 (src:0; feat:1, client:{reported})"
    assert identify(binary, version, CLIENTS) == (expected, "4.5.1")


def test_another_client_or_version_needs_a_decision():
    assert compare_client(("jito", "4.5.2"), ("jito", "4.5.2"), CLIENTS) == ([], [], {})
    _, problems, inventory = compare_client(("fork", "4.5.1"), ("jito", "4.5.2"), CLIENTS)
    assert len(problems) == 2
    assert inventory == {"sv_client": "fork", "sv_client_version": "4.5.1"}
    notes, problems, _ = compare_client(("fork", "4.5.1"), ("jito", "4.5.2"), CLIENTS, ["client", "version"])
    assert len(notes) == 2 and not problems


def test_a_client_without_a_file_is_not_suggested():
    _, problems, inventory = compare_client(("HarmonicAgave", "4.5.2"), ("jito", "4.5.2"), CLIENTS)
    assert "HarmonicAgave" in problems[0] and not inventory


@pytest.mark.parametrize(
    "argv, version, expected",
    [
        ([], "4.5.2", {"cores": "auto"}),
        ([], "4.1.9", {}),
        (["--no-xdp"], "4.5.2", {}),
        (["--no-xdp-zero-copy", "--xdp-cpu-cores", "2"], "4.5.2", {"cores": "2"}),
        (
            ["--experimental-retransmit-xdp-cpu-cores", "2", "--experimental-retransmit-xdp-zero-copy"],
            "4.0.0",
            {"cores": "2", "zero_copy": True},
        ),
    ],
)
def test_xdp_is_read_as_what_the_client_does(argv, version, expected):
    flags = parse(argv)
    assert xdp(flags, version) == expected
    assert flags == {}


def test_a_builder_process_is_found_and_compared(tmp_path):
    argv = ["--ledger", "/l", "--strategy", "mrev", "--relayer-url", "http://t", "--commission-bps", "1"]
    process(tmp_path, 1, ["/opt/harmonic-scheduler", *argv], "hs.service")
    process(tmp_path, 2, ["/bin/other"], "x.service")
    (found,) = sidecars(["harmonic-scheduler"], tmp_path)
    assert (found["name"], found["unit"], found["pid"]) == ("harmonic-scheduler", "hs.service", 1)
    new = ["--strategy", "fba", "--remote-tpu-url", "http://t"]
    _, problems, _ = compare_sidecar(found, "harmonic-scheduler", new, "harmonic")
    assert len(problems) == 1 and "mrev -> fba" in problems[0]
    assert not compare_sidecar(found, "harmonic-scheduler", new, "harmonic", ["--strategy"])[1]
    assert compare_sidecar(found, "", [], "harmonic")[2] == {"sv_builder": "harmonic"}
    assert not compare_sidecar(found, "", [], "harmonic", ["harmonic-scheduler"])[1]


def test_a_builder_process_without_flags_is_still_the_same():
    found = {"name": "connector", "unit": "c.service", "argv": ["config.toml"]}
    assert compare_sidecar(found, "connector", [], "gravity") == ([], [], {})


def test_losing_xdp_is_a_problem():
    _, problems, inventory = compare({**OLD}, {**OLD, "--no-xdp": []}, versions=("4.5.1", "4.5.2"))
    assert "XDP" in problems[0]
    assert inventory == {"sv_xdp": {"cores": "auto"}}
    notes, problems, _ = compare({**OLD}, {**OLD, "--no-xdp": []}, ["xdp"], versions=("4.5.1", "4.5.2"))
    assert notes and not problems


def test_environment_is_compared_without_showing_values():
    old = {"PATH": "/bin", "RUST_LOG": "info", "TOKEN": "secret", "GONE": "secret"}
    new = {"RUST_LOG": digest("info"), "TOKEN": digest("other")}
    notes, problems, _ = compare_environment(old, new)
    assert not notes and len(problems) == 2 and "secret" not in str(problems)
    notes, problems, _ = compare_environment(old, new, ["TOKEN", "GONE"])
    assert len(notes) == 2 and not problems
    notes, problems, _ = compare_environment(old, {**new, "ADDED": digest("secret")})
    assert notes == ["environment variable ADDED: new"] and len(problems) == 2


def test_pubkey(tmp_path):
    path = tmp_path / "vote.json"
    path.write_text(json.dumps([9] * 32 + [0] * 31 + [1]))
    assert pubkey(str(path)) == "1" * 31 + "2"
    assert pubkey("SomeAddress") == "SomeAddress"


def process(root, pid, words, group, parent=0):
    directory = root / str(pid)
    directory.mkdir()
    (directory / "cmdline").write_text("\0".join(words) + "\0")
    (directory / "cgroup").write_text(f"0::/system.slice/{group}\n")
    (directory / "stat").write_text(f"{pid} (a) b) c) S {parent} 1 1")


def test_processes_skips_clients_of_the_validator(tmp_path):
    process(tmp_path, 1, ["agave-validator", "--identity", "k", "--ledger", "l"], "solana-validator.service")
    process(tmp_path, 2, ["agave-validator", "--ledger", "l", "exit"], "ssh.service")
    process(tmp_path, 3, ["bash", "-c", "agave-validator --identity k"], "ssh.service")
    assert [(p["pid"], p["unit"]) for p in processes(tmp_path)] == [(1, "solana-validator.service")]


def test_firedancer_is_one_validator(tmp_path):
    run = ["/r/firedancer", "run", "--config", "/b/config.toml"]
    process(tmp_path, 8, run, "sv-validator.service", parent=7)
    process(tmp_path, 7, run, "sv-validator.service", parent=1)
    process(tmp_path, 9, ["/r/firedancer", "run1", "gossip"], "sv-validator.service", parent=8)
    assert [p["pid"] for p in processes(tmp_path)] == [7]


def test_units_looks_into_start_scripts(tmp_path):
    script = tmp_path / "start.sh"
    script.write_text('#!/bin/bash\nP=("--identity" "k")\nexec agave-validator "${P[@]}"\n')
    (tmp_path / "sol.service").write_text(f"[Service]\nExecStart={script}\n")
    for number, start in enumerate((f"/bin/bash {script}", f"/usr/bin/taskset -c 1 {script}")):
        (tmp_path / f"wrapped{number}.service").write_text(f"[Service]\nExecStart={start}\n")
    exporter = f"/bin/exporter --bin agave-validator --token {'x' * 300}"
    (tmp_path / "exporter.service").write_text(f"[Service]\nExecStart={exporter}\n")
    (tmp_path / "sv-validator.service").write_text(f"[Service]\nExecStart={script}\n")
    assert units([tmp_path]) == ["sol.service", "wrapped0.service", "wrapped1.service"]


NOBODY = {"current": [], "delinquent": []}


def test_a_handover_never_starts_another_voter():
    node = {
        "staked_pubkey": "New",
        "target_boots_as": "Old",
        "source": "a",
        "target": "b",
        "cluster_rpc": "c",
    }
    votes = {"current": [], "delinquent": [{"votePubkey": "V", "nodePubkey": "Old", "lastVote": 1}]}
    for running in ("New", "Unstaked", None):
        with pytest.raises(Refused, match="has a vote account"):
            judge(node, running, call=lambda *_: votes)
    assert judge(node, None, call=lambda *_: NOBODY)[0] is True


def test_a_handover_never_starts_voting():
    node = {"staked_pubkey": "Me", "target_boots_as": "Me", "source": "a", "target": "b"}
    with pytest.raises(Refused, match="would start as"):
        judge(node, "Other")


def test_a_handover_never_silences_an_unknown_voter():
    node = {"staked_pubkey": "Me", "target_boots_as": "Unstaked", "source": "a", "target": "b"}
    account = {"votePubkey": "V", "nodePubkey": "Other", "lastVote": 1}
    votes = {"current": [account], "delinquent": []}
    node |= {"local_rpc": "l", "cluster_rpc": "c", "votes_for": "V"}
    with pytest.raises(Refused, match="votes as Other"):
        judge(node, "Other", call=lambda *_: votes)
    account["nodePubkey"] = "Me"
    assert judge(node, "Other", call=lambda *_: votes)[0] is True


def test_the_running_process_knows_its_port_better_than_the_inventory():
    node = {"local_rpc": "http://127.0.0.1:1", "ledger": "/new", "vote_account": "New"}
    running = as_running(node, {"argv": ["--rpc-port", "8899", "--ledger", "/old", "--vote-account", "Old"]})
    assert running == {
        "local_rpc": "http://127.0.0.1:8899",
        "ledger": "/old",
        "vote_account": "New",
        "votes_for": "Old",
    }
    assert as_running(node, None) == {**node, "votes_for": "New"}


def test_a_replaced_program_is_not_the_running_one(tmp_path):
    for name in ("running", "replaced"):
        (tmp_path / name).write_text(name)
    (tmp_path / "exe").symlink_to(tmp_path / "running")
    assert is_same_file(tmp_path / "running", tmp_path / "exe")
    assert not is_same_file(tmp_path / "replaced", tmp_path / "exe")
    assert not is_same_file(tmp_path / "deleted", tmp_path / "exe")


def test_a_dead_source_is_replaced_only_if_nobody_votes():
    node = {"staked_pubkey": "Me", "target_boots_as": "Me", "source": "a", "target": "b"}

    def busy(*_):
        raise Refused("voting elsewhere")

    with pytest.raises(Refused, match="elsewhere"):
        judge(node, None, idle=busy)
    assert judge(node, None, idle=lambda *_: None)[0] is True


@pytest.mark.parametrize(
    "old, new, back", [("4.5.2", "4.4.1", True), ("4.5.2", "4.5.1", False), ("4.4.1", "4.5.2", False)]
)
def test_going_back_a_release_line_is_slow(tmp_path, old, new, back):
    def program(version):
        return f"/opt/sv-manager/releases/allnodes-jito-{version}-0123456789ab/bin/agave-validator"

    (tmp_path / "start.sh").write_text(f"exec {program(new)} --ledger /l")
    assert bool(goes_back({"program": program(old), "argv": []}, tmp_path)) is back


def test_a_validator_of_another_tool_has_no_known_release(tmp_path):
    (tmp_path / "start.sh").write_text("exec /x")
    assert goes_back({"program": "/usr/bin/agave-validator", "argv": []}, tmp_path) == ""


def test_unit_settings_that_sv_service_does_not_keep_are_differences():
    shown = {"Nice": "-5", "MemorySwapMax": "0", "MemoryMax": "1073741824000", "CPUAffinity": "2-5"}
    shown["ExecStartPre"] = "x"

    def show(name):
        return shown.get(name, UNIT_SETTINGS[name])

    kept = {"Nice": "-5", "MemoryMax": "1000G", "CPUAffinity": "2,3 4-5"}
    notes, problems, inventory = unit_settings("old.service", show, kept)
    assert notes == ["old.service has ExecStartPre x, not carried over"]
    assert problems == ["MemorySwapMax: 0 -> gone; see sv_service"]
    assert inventory == {"sv_service": {"MemorySwapMax": "0"}}
    notes, problems, _ = unit_settings("old.service", show, kept, ["MemorySwapMax"])
    assert not problems and "MemorySwapMax: 0 -> gone (accepted)" in notes
    _, problems, inventory = unit_settings("old.service", show, {})
    assert len(problems) == 4 and inventory["sv_service"]["Nice"] == -5
    notes, problems, _ = unit_settings("old.service", lambda name: UNIT_SETTINGS[name], {"Nice": "-5"})
    assert notes == ["Nice: new, -5"] and not problems
    unset = {"Nice": 0, "MemoryMax": "infinity"}
    assert unit_settings("old.service", lambda name: UNIT_SETTINGS[name], unset) == ([], [], {})


def test_a_sidecar_that_does_not_run_now_is_a_difference():
    assert missing_sidecar("scheduler", None) == (
        [],
        [
            "scheduler: not running -> runs beside the validator; accept it, "
            "or keep it off with `make builder-stop` first"
        ],
        {},
    )
    assert missing_sidecar("scheduler", None, ["scheduler"])[0] == [
        "scheduler: not running -> runs beside the validator (accepted)"
    ]
    stopped = {"since": "2026-12-30 10:00 UTC", "reason": "maintenance"}
    assert missing_sidecar("scheduler", stopped) == (
        ["scheduler: not running -> stays off since 2026-12-30 10:00 UTC: maintenance"],
        [],
        {},
    )


def test_the_environment_of_the_old_sidecar_is_compared():
    old = {"LANDED_CHECK": "0", "RUST_LOG": "info", "PATH": "/bin"}
    new = {"RUST_LOG": hashlib.sha256(b"info").hexdigest()}
    notes, problems, _ = compare_environment(old, new, (), "scheduler variable", "the sidecar's environment")
    assert problems == [
        "scheduler variable LANDED_CHECK: gone; its value belongs in the sidecar's environment"
    ]
    assert notes == []
