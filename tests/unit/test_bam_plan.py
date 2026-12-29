import json
import tomllib

import pytest
from test_resolver import plan, problems, value

REGISTRY = "https://testnet.registry.bam.jito.wtf/v1/nodes"
WALLET = "Wa11et1111111111111111111111111111111111111"


def bam(**changes):
    return plan(**{"builder": "bam", **changes})


def firebam(**changes):
    return bam(**{"client": "firebam", "user": "solana", **changes})


def test_the_validator_follows_the_registry_as_in_jitos_example():
    result = bam()
    argv = result["argv"]
    assert (result["client"], value(argv, "--bam-url")) == ("jito", REGISTRY)
    assert value(argv, "--block-engine-url") == "https://testnet.block-engine.jito.wtf"
    assert value(argv, "--shred-receiver-address") == "shredstream.testnet.block-engine.jito.wtf:1002"
    assert "--bam-direct" not in argv and result["min_identity_sol"] == 2
    assert value(bam(cluster="mainnet")["argv"], "--bam-url") == REGISTRY.replace("testnet", "mainnet")
    assert plan()["min_identity_sol"] is None


def test_a_fixed_node_is_direct_and_another_registry_is_not():
    argv = bam(builder_options={"node_url": "https://203.0.113.1:50056"})["argv"]
    assert value(argv, "--bam-url") == "https://203.0.113.1:50056" and "--bam-direct" in argv
    argv = bam(builder_options={"registry_url": "https://r.example/v1/nodes"})["argv"]
    assert value(argv, "--bam-url") == "https://r.example/v1/nodes" and "--bam-direct" not in argv


def test_an_option_adds_its_flags_only_when_set(tmp_path):
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine/builder.yaml").write_text(
        'default_client: jito\nclients: {jito: ">=4.4.0"}\n'
        "options: {pin: {type: str, flags: {--pinned: true}}}\n"
    )
    assert "--pinned" not in plan([tmp_path], builder="mine")["argv"]
    assert "--pinned" in plan([tmp_path], builder="mine", builder_options={"pin": "x"})["argv"]


def test_the_boost_claim_is_planned_only_when_asked():
    assert bam()["boost"] is None and plan()["boost"] is None
    boost = bam(builder_options={"boost": True})["boost"]
    assert boost["program"] == "BoostxbPp2ENYHGcTLYt1obpcY13HE4NojdqNWdzqSSb"
    assert boost["source"]["commit"].startswith("1fbca8059eb1") and "{epoch}" in boost["trees"]
    assert boost["forward_to"] is None and boost["token_cli"]["artifact"] == "target/release/spl-token"


def test_the_jitosol_goes_on_to_the_wallet_given():
    boost = bam(builder_options={"boost": True, "boost_forward_to": WALLET})["boost"]
    assert (boost["forward_to"], boost["mint"]) == (WALLET, "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn")


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"builder_options": {"boost": "yes"}}, "builder_options.boost must be of type bool"),
        ({"client_version": "4.5.0", "allow_untested": True}, "needs jito >=4.5.1"),
        ({"client": "firedancer"}, "does not support client firedancer"),
        ({"flags": {"--enable-scheduler-bindings": True}}, "cannot run with --enable-scheduler-bindings"),
        ({"tpu": {"mode": "relayer", "relayer_url": "http://r:1"}}, "sv_tpu.mode 'relayer'"),
        ({"builder_options": {"region": "fra"}}, "builder_options.region is unknown"),
        ({"builder_options": {"boost_forward_to": WALLET}}, "boost_forward_to needs boost: true"),
        (
            {"builder_options": {"boost": True, "boost_forward_to": "my-wallet"}},
            "builder_options.boost_forward_to must be an address, got 'my-wallet'",
        ),
    ],
)
def test_what_bam_cannot_run_with(changes, reason):
    assert reason in problems(**{"builder": "bam", "user": "solana", **changes})


def test_allnodes_jito_runs_bam_too():
    assert bam(client="allnodes-jito")["client"] == "allnodes-jito"


def test_firebam_keeps_the_address_its_mainnet_release_knows():
    result = firebam(cluster="mainnet")
    config = tomllib.loads(result["config"])
    assert config["tiles"]["bam"] == {"enabled": True, "url": "http://mainnet.bam.jito.wtf:50055"}
    assert config["tiles"]["bundle"]["enabled"] is True
    assert result["node"]["bam_url"] == "http://mainnet.bam.jito.wtf:50055"
    assert result["release"]["source"]["git"] == "https://github.com/jito-foundation/firebam.git"
    pinned = firebam(builder_options={"node_url": "https://203.0.113.1:50056"})
    assert tomllib.loads(pinned["config"])["tiles"]["bam"]["url"] == "https://203.0.113.1:50056"
    assert firebam(client_version="26.12.1")["version"] == "26.12.1"


def test_firedancer_without_bam_keeps_its_node_file():
    node = plan(client="firedancer", user="solana")["node"]
    assert "bam_url" not in node and json.dumps(node)


def test_firebam_needs_the_builder_bam():
    assert "does not support client firebam" in problems(client="firebam", user="solana")


def test_the_plan_says_where_bam_is_for_the_checks_before_a_start():
    assert plan()["bam"] is None and firebam()["bam"] == {
        "url": "http://testnet.bam.jito.wtf:50055",
        "direct": False,
    }
    assert bam()["bam"] == {"url": REGISTRY, "direct": False}
    assert bam(builder_options={"node_url": "https://203.0.113.1:50056"})["bam"]["direct"] is True
