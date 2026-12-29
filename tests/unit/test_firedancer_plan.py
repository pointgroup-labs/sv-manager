import tomllib

import pytest
from test_resolver import NODE, SNAPPIE, plan, problems


def firedancer(**changes):
    return plan(**{"client": "firedancer", "user": "solana", **changes})


def refused(**changes):
    return problems(**{"client": "firedancer", "user": "solana", **changes})


def test_the_plan_is_a_file_and_no_command_line():
    result = firedancer()
    config = tomllib.loads(result["config"])
    assert result["argv"] == [] and result["family"] == "firedancer"
    assert config["paths"]["base"] == "/l" and config["paths"]["accounts"] == "/a/accounts.db"
    assert config["snapshots"]["sources"]["gossip"]["allow_any"] is False
    assert len(config["snapshots"]["sources"]["gossip"]["allow_list"]) == 5
    assert config["tiles"]["bundle"]["url"] == "https://testnet.block-engine.jito.wtf"
    assert config["telemetry"] is False and config["failover"]["enabled"] is False
    assert result["node"]["voters"] == ["/k/staked.json"]
    assert plan()["config"] is None


def test_snappie_serves_mainnet_snapshots_through_gossip():
    def allow_list(**changes):
        return tomllib.loads(firedancer(**changes)["config"])["snapshots"]["sources"]["gossip"]["allow_list"]

    mainnet = allow_list(cluster="mainnet")
    assert SNAPPIE in mainnet and SNAPPIE not in allow_list()
    anza = [key for key in mainnet if key != SNAPPIE]
    config = {"snapshots": {"sources": {"gossip": {"allow_list": anza}}}}
    assert allow_list(cluster="mainnet", config=config) == anza


def test_the_native_builder_connects_to_nobody():
    assert "bundle" not in tomllib.loads(firedancer(builder="native")["config"])["tiles"]


def test_every_port_is_inside_the_range_the_firewall_opens():
    params = {**NODE["params"], "port_range": "9000-9011", "gossip_port": "9001", "rpc_port": "8899"}
    text = firedancer(params=params)["config"]
    config = tomllib.loads(text)
    ports = [
        config["gossip"]["port"],
        *config["tiles"]["quic"].values(),
        *config["tiles"]["shred"].values(),
        *config["tiles"]["repair"].values(),
        *config["tiles"]["rserve"].values(),
        *config["development"]["votor"].values(),
    ]
    assert len(set(ports)) == 8 and all(9000 <= port <= 9011 for port in ports)
    assert "needs 12 ports" in refused(params={**params, "port_range": "9000-9010"})
    assert "sv_gossip_port" in refused(params={**params, "gossip_port": 9003})
    assert "sv_rpc_port" in refused(params={**params, "rpc_port": 9010})


def test_sv_config_adds_replaces_and_removes():
    changes = {"layout": {"verify_tile_count": 6}, "telemetry": True, "tiles": {"bundle": None}}
    config = tomllib.loads(firedancer(config=changes)["config"])
    assert config["layout"] == {"verify_tile_count": 6}
    assert config["telemetry"] is True and "bundle" not in config["tiles"]
    assert config["tiles"]["rpc"]["rpc_listen_port"] == 8899


@pytest.mark.parametrize(
    "config, reason",
    [
        ({"paths": {"base": "/x"}}, "use sv_ledger_dir instead of paths.base"),
        ({"paths": None}, "use sv_ledger_dir instead of paths.base"),
        ({"paths": {"identity_key": "/x"}}, "managed by sv-manager"),
        ({"user": "root"}, "use sv_user instead of user"),
        ({"tiles": {"shred": {"shred_listen_port": 1}}}, "use sv_port_range"),
        ({"failover": {"enabled": True}}, "failover.enabled cannot be changed"),
        ({"failover": {"enabled": None}}, "failover.enabled cannot be changed"),  # its own default is on
        ({"failover": None}, "failover.enabled cannot be changed"),
        ({"tiles": {"rpc": {"enabled": False}}}, "tiles.rpc.enabled cannot be changed"),
        ({"tiles": {"rpc": {"rpc_listen_address": "10.0.0.1"}}}, "rpc_listen_address cannot be changed"),
        ({"paths": {"vote_history": "/new"}}, "use sv_ledger_dir instead of paths.vote_history"),
        ({"tiles.shred": 1}, "nested settings"),
    ],
)
def test_what_sv_manager_relies_on_cannot_be_changed(config, reason):
    assert reason in refused(config=config)


def test_settings_of_the_other_family_are_refused():
    assert "use sv_config" in refused(flags={"--x": 1})
    assert "layout" in refused(params={**NODE["params"], "poh_core": 3})
    assert "use sv_flags" in problems(config={"x": 1})
    assert "sv_xdp" in refused(xdp={"cores": 2})


def test_it_is_compiled_from_a_pinned_commit():
    release = firedancer()["release"]
    assert release["url"] is None and release["sha256"] is None and len(release["id"]) == 12
    assert release["source"]["output"] == "build" and release["source"]["patches"] == []
    patched = firedancer(patches=[{"name": "a", "path": "/p/a.patch", "sha256": "a"}])["release"]
    assert patched["id"] != release["id"]
    untested = {"client_version": "26.12.0", "allow_untested": True}
    assert "is not tested" in refused(client_version="26.12.0")
    assert "needs sv_client_commit" in refused(**untested)
    assert firedancer(**untested, client_commit="1" * 40)["release"]["source"]["commit"] == "1" * 40
    assert "no archive" in refused(client_sha256="0" * 64)


@pytest.mark.parametrize(
    "changes",
    [
        {"builder": "harmonic", "builder_options": {"region": "slc"}},
        {"builder": "gravity", "builder_options": {"relay_addrs": ["tcp://r:1"], "connector_core": 3}},
    ],
)
def test_builders_that_need_agave_are_refused(changes):
    assert "does not support client firedancer" in refused(**changes)


def test_transactions_arrive_at_the_validator_itself():
    assert "sv_tpu.mode 'relayer'" in refused(tpu={"mode": "relayer", "relayer_url": "http://r:1"})
