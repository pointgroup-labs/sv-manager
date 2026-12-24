import json

import pytest
from foreign import compare, parse, processes, pubkey, units
from handover import judge

from solana import Refused

OLD = {"--ledger": ["/l"], "--accounts": ["/a"], "--snapshots": ["/s"], "--identity": ["/k"]}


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
        "sv_rpc_port": "9999",
        "sv_client_options": {"commission_bps": "500"},
        "sv_tpu": {"mode": "relayer", "relayer_url": "http://r"},
    }


def test_the_vote_history_cannot_be_given_up():
    old, new = {**OLD, "--tower": ["/t"]}, {**OLD, "--ledger": ["/new"]}
    _, problems, _ = compare(old, new, ["--ledger", "--tower"])
    assert len(problems) == 2


def test_default_directories_count():
    _, _, inventory = compare({"--ledger": ["/l"]}, {**OLD})
    assert inventory == {"sv_accounts_dir": "/l/accounts", "sv_snapshots_dir": "/l"}


def test_an_unsupported_builder_is_named():
    _, problems, _ = compare({**OLD, "--bam-url": ["x"]}, OLD)
    assert "BAM" in problems[0]


def test_pubkey(tmp_path):
    path = tmp_path / "vote.json"
    path.write_text(json.dumps([9] * 32 + [0] * 31 + [1]))
    assert pubkey(str(path)) == "1" * 31 + "2"
    assert pubkey("SomeAddress") == "SomeAddress"


def process(root, pid, words, group):
    directory = root / str(pid)
    directory.mkdir()
    (directory / "cmdline").write_text("\0".join(words) + "\0")
    (directory / "cgroup").write_text(f"0::/system.slice/{group}\n")


def test_processes_skips_clients_of_the_validator(tmp_path):
    process(tmp_path, 1, ["agave-validator", "--identity", "k", "--ledger", "l"], "solana-validator.service")
    process(tmp_path, 2, ["agave-validator", "--ledger", "l", "exit"], "ssh.service")
    process(tmp_path, 3, ["bash", "-c", "agave-validator --identity k"], "ssh.service")
    assert [(p["pid"], p["unit"]) for p in processes(tmp_path)] == [(1, "solana-validator.service")]


def test_units_looks_into_start_scripts(tmp_path):
    script = tmp_path / "start.sh"
    script.write_text('#!/bin/bash\nP=("--identity" "k")\nexec agave-validator "${P[@]}"\n')
    (tmp_path / "sol.service").write_text(f"[Service]\nExecStart={script}\n")
    (tmp_path / "exporter.service").write_text("[Service]\nExecStart=/bin/exporter --bin agave-validator\n")
    (tmp_path / "sv-validator.service").write_text(f"[Service]\nExecStart={script}\n")
    assert units([tmp_path]) == ["sol.service"]


def test_a_handover_never_starts_voting():
    node = {"staked_pubkey": "Me", "target_boots_as": "Me", "source": "a", "target": "b"}
    with pytest.raises(Refused, match="would start as"):
        judge(node, "Other")


def test_a_dead_source_is_replaced_only_if_nobody_votes():
    node = {"staked_pubkey": "Me", "target_boots_as": "Me", "source": "a", "target": "b"}

    def busy(*_):
        raise Refused("voting elsewhere")

    with pytest.raises(Refused, match="elsewhere"):
        judge(node, None, idle=busy)
    assert judge(node, None, idle=lambda *_: None)[0] is True
