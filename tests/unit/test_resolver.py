import copy
import pathlib

import pytest

from resolver import PlanError, load_definitions, resolve, version_matches

ROOT = pathlib.Path(__file__).parents[2]
NODE = {
    "cluster": "testnet",
    "builder": "jito",
    "params": {
        "identity_link": "/k/identity.json",
        "staked_identity": "/k/staked.json",
        "vote_account": "Vote111111111111111111111111111111111111111",
        "ledger_dir": "/l",
        "accounts_dir": "/a",
        "snapshots_dir": "/s",
        "log_dir": "/log",
        "gossip_port": 8001,
        "port_range": "8000-8030",
        "rpc_port": 8899,
        "poh_core": None,
    },
}
SNAPPIE = "snappieAMus13pmFwd8aDPKDHTTVYWo6y41zSpasU8L"


def plan(paths=(), **changes):
    clients = load_definitions([ROOT / "clients"], None)
    builders = load_definitions([ROOT / "builders", *paths], "builder.yaml")
    return resolve({**copy.deepcopy(NODE), **changes}, clients, builders)


def value(argv, flag):
    return argv[argv.index(flag) + 1]


def problems(**changes):
    with pytest.raises(PlanError) as error:
        plan(**changes)
    return str(error.value)


def test_builder_picks_client_version_and_flags():
    result = plan()
    assert (result["client"], result["version"]) == ("jito", "4.5.2")
    assert result["release"]["url"].endswith("v4.5.2-jito_x86_64-unknown-linux-gnu.tar.bz2")
    assert len(result["release"]["sha256"]) == 64
    assert value(result["argv"], "--block-engine-url") == "https://testnet.block-engine.jito.wtf"
    assert result["argv"].count("--entrypoint") == 3
    assert result["sidecar"] is None


def test_unset_value_drops_its_flag():
    assert "--poh-pinned-cpu-core" not in plan()["argv"]


def test_native_has_tip_flags_but_no_block_engine():
    argv = plan(builder="native")["argv"]
    assert "--tip-payment-program-pubkey" in argv
    assert "--block-engine-url" not in argv


def test_cluster_changes_program_ids():
    assert value(plan(cluster="mainnet")["argv"], "--tip-payment-program-pubkey").startswith("T1pyy")


def known_validators(argv):
    return [argv[i + 1] for i, flag in enumerate(argv) if flag == "--known-validator"]


def test_snappie_is_a_known_validator_on_mainnet_only():
    argv = plan(cluster="mainnet")["argv"]
    mainnet = known_validators(argv)
    assert SNAPPIE in mainnet and len(mainnet) == 5 and "--only-known-rpc" in argv
    assert SNAPPIE not in known_validators(plan()["argv"])
    anza = [key for key in mainnet if key != SNAPPIE]
    assert known_validators(plan(cluster="mainnet", flags={"--known-validator": anza})["argv"]) == anza


def test_gravity_brings_a_sidecar_and_scheduler_bindings():
    result = plan(builder="gravity", builder_options={"relay_addrs": ["tcp://r:1"], "connector_core": 3})
    assert "--enable-scheduler-bindings" in result["argv"]
    assert value(result["argv"], "--block-engine-url") == "http://127.0.0.1:11226"
    assert result["sidecar"]["stop_post"].count("restore-tpu") == 1
    assert result["params"]["num_workers"] == 8


def test_all_problems_are_reported_together():
    text = problems(builder="gravity", builder_options={"num_workers": 0, "typo": 1})
    for part in ("relay_addrs", "connector_core", "num_workers", "typo"):
        assert part in text


def test_shared_cpu_core_is_rejected():
    params = {**NODE["params"], "poh_core": 3}
    text = problems(
        builder="gravity", params=params, builder_options={"relay_addrs": ["tcp://r:1"], "connector_core": 3}
    )
    assert "core 3" in text


def test_unpinned_poh_still_owns_core_zero():
    text = problems(builder="gravity", builder_options={"relay_addrs": ["tcp://r:1"], "connector_core": 0})
    assert "core 0" in text


def test_the_operator_can_decide_about_snapshots():
    assert "--no-snapshot-fetch" in plan()["warm_start"]["flags"]
    assert plan(flags={"--no-snapshot-fetch": True})["warm_start"] is None


def test_incompatible_version_is_rejected_even_when_untested_is_allowed():
    options = {"relay_addrs": ["tcp://r:1"], "connector_core": 3}
    text = problems(
        builder="gravity",
        builder_options=options,
        client_version="4.4.2",
        client_sha256="0" * 64,
        allow_untested=True,
    )
    assert ">=4.5.0" in text


def test_untested_version_needs_opt_in_and_a_checksum():
    assert "sv_allow_untested" in problems(client_version="4.5.1", client_sha256="0" * 64)
    assert "sha256" in problems(client_version="4.5.1", allow_untested=True)
    result = plan(client_version="4.5.1", client_sha256="0" * 64, allow_untested=True)
    assert result["release"]["sha256"] == "0" * 64


def test_tpu_modes():
    argv = plan(tpu={"mode": "relayer", "relayer_url": "http://r:1"})["argv"]
    assert value(argv, "--relayer-url") == "http://r:1"
    argv = plan(tpu={"mode": "custom", "address": "1.2.3.4:5", "forwards_address": "1.2.3.4:6"})["argv"]
    assert value(argv, "--public-tpu-address") == "1.2.3.4:5"
    assert "forwards_address" in problems(tpu={"mode": "custom", "address": "1.2.3.4:5"})
    assert "relayer" in problems(
        builder="gravity",
        builder_options={"relay_addrs": ["tcp://r:1"], "connector_core": 3},
        tpu={"mode": "relayer", "relayer_url": "http://r:1"},
    )


def test_operator_flags_replace_add_and_remove():
    argv = plan(flags={"--wal-recovery-mode": "x", "--only-known-rpc": None, "--new": True})["argv"]
    assert value(argv, "--wal-recovery-mode") == "x"
    assert argv.count("--wal-recovery-mode") == 1
    assert "--only-known-rpc" not in argv
    assert "--new" in argv


def test_xdp_is_off_until_it_is_configured():
    result = plan()
    assert "--no-xdp" in result["argv"] and result["xdp"] is None
    result = plan(xdp={"cores": "2-3,7", "interface": "eth0", "zero_copy": True})
    assert "--no-xdp" not in result["argv"] and "--xdp-zero-copy" in result["argv"]
    assert value(result["argv"], "--xdp-cpu-cores") == "2-3,7"
    assert value(result["argv"], "--xdp-interface") == "eth0"
    argv = plan(xdp={"cores": "auto"})["argv"]
    assert not [word for word in argv if "xdp" in word]


def test_xdp_settings_are_checked():
    assert "cores" in problems(xdp={"zero_copy": True})
    assert "cores" in problems(xdp={"cores": "2-"})
    assert "typo" in problems(xdp={"cores": 2, "typo": 1})
    assert "zero_copy" in problems(xdp={"cores": 2, "zero_copy": "yes"})
    params = {**NODE["params"], "poh_core": 3}
    assert "core 3" in problems(params=params, xdp={"cores": "2-4"})
    assert "sv_xdp" in problems(flags={"--no-xdp": None})


def test_allnodes_is_a_jito_client():
    result = plan(client="allnodes-jito")
    assert result["release"]["url"].startswith("https://github.com/allnodes/solana-jito/")
    assert "--tip-payment-program-pubkey" in result["argv"]
    assert result["clients"]["allnodes-jito"]["id"] == "JitoLabs"
    assert "agave-base" not in result["clients"]
    assert "client allnodes-jito cannot run" in problems(
        client="allnodes-jito", flags={"--xdp-chain-loading": True}
    )


def test_agave_is_compiled_as_its_archive_has_no_validator():
    result = plan(builder="native", client="agave")
    release = result["release"]
    assert release["url"] is None and release["sha256"] is None
    assert release["source"]["git"] == "https://github.com/anza-xyz/agave.git"
    assert release["source"]["commit"] == "cc3309b573fc46ea7e5beece3bcfb2b455cf3599"
    assert "--tip-payment-program-pubkey" not in result["argv"]
    assert result["clients"]["agave"]["id"] == "Agave"
    assert "no archive to check" in problems(builder="native", client="agave", client_sha256="0" * 64)
    assert "does not support client agave" in problems(client="agave")


def test_service_settings_go_into_the_unit_as_systemd_takes_them():
    assert plan()["service"] == {}
    service = {"Nice": -5, "MemorySwapMax": 0, "MemoryMax": "1000G", "CPUAffinity": "2-5,7"}
    assert plan(service=service)["service"] == {
        "Nice": "-5",
        "MemorySwapMax": "0",
        "MemoryMax": "1000G",
        "CPUAffinity": "2-5,7",
    }
    assert "User is not one of" in problems(service={"User": "root"})
    assert "Nice must be a number from -20 to 19" in problems(service={"Nice": 30})
    assert "MemoryMax: 'lots' is not a value systemd takes" in problems(service={"MemoryMax": "lots"})


def test_harmonic_takes_everything_from_its_region():
    result = plan(builder="harmonic", builder_options={"region": "slc"})
    assert result["client"] == "allnodes-harmonic"
    assert "/solana-harmonic-jito/" in result["release"]["url"]
    assert value(result["argv"], "--shred-receiver-address") == "64.130.53.76:8001"
    assert "--tip-payment-program-pubkey" in result["argv"]
    argv = result["sidecar"]["argv"]
    assert value(argv, "--block-engine-url") == "https://testnet.be.harmonic.gg"
    assert (value(argv, "--strategy"), value(argv, "--num-workers")) == ("fba", "8")
    assert result["chrony"] == "chrony.conf" and plan()["chrony"] is None
    assert result["sidecar_processes"] == {"harmonic-scheduler": "harmonic", "connector": "gravity"}
    argv = plan(builder="harmonic", cluster="mainnet", builder_options={"region": "fra"})["sidecar"]["argv"]
    assert value(argv, "--remote-tpu-url") == "https://fra.tpu.harmonic.gg"


def test_harmonic_mistakes_name_the_choices():
    assert "one of: slc" in problems(builder="harmonic", builder_options={"region": "fra"})
    assert "fba, fifo, mrev" in problems(
        builder="harmonic", builder_options={"region": "slc", "strategy": "x"}
    )
    assert "does not support client jito" in problems(
        builder="harmonic", client="jito", builder_options={"region": "slc"}
    )


def test_environment_names_and_types():
    assert "2X" in problems(environment={"names": ["2X"], "not_text": []})
    assert "FLAG" in problems(environment={"names": ["FLAG"], "not_text": ["FLAG"]})


def test_flag_a_builder_forbids_is_rejected():
    text = problems(
        builder="gravity",
        flags={"--bam-url": "http://b"},
        builder_options={"relay_addrs": ["tcp://r:1"], "connector_core": 3},
    )
    assert "--bam-url" in text


def test_unknown_names_list_the_choices():
    assert "gravity, harmonic, jito, native" in problems(builder="nope")
    assert "mainnet, testnet" in problems(cluster="devnet")


def test_private_builder_from_another_directory(tmp_path):
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine/builder.yaml").write_text(
        'default_client: jito\nclients: {jito: ">=4.4.0"}\nflags: {--mine: "{rpc_port}"}\n'
    )
    assert value(plan([tmp_path], builder="mine")["argv"], "--mine") == "8899"


@pytest.mark.parametrize(
    "definition, reason",
    [
        ("flag: {--x: 1}", "unknown key flag"),
        ('flags: {--x: "{reigon}"}', "nothing is called reigon"),
        ('flags: {--x: "http://{reigon}/"}', "nothing is called reigon"),
        ('clients: {jito: "4.4.0"}', "must look like"),
        ("sidecar: {binry: x}", "unknown key binry"),
    ],
)
def test_a_mistake_in_a_builder_file_is_named(tmp_path, definition, reason):
    (tmp_path / "mine").mkdir()
    start = "default_client: jito\n" + ("" if "clients" in definition else 'clients: {jito: ">=4.4.0"}\n')
    (tmp_path / "mine/builder.yaml").write_text(start + definition)
    with pytest.raises(PlanError, match=reason):
        plan([tmp_path], builder="mine")


SHA = "ab" * 32
PUBLISHED = f"""\
extends: jito
clients: {{jito: ">=4.4.0"}}
flags: {{--enable-scheduler-bindings: true}}
options:
  remote: {{type: str, default: "192.0.2.10:9000"}}
  program_sha256: {{type: str, default: {SHA}}}
sidecar:
  release: {{url: "{{dist}}/scheduler", sha256: "{{program_sha256}}", secrets: [dist]}}
  files: [client.crt, client.key]
  service: {{RestartPreventExitStatus: "78 79"}}
  environment: {{LOG_LEVEL: info}}
  flags:
    --remote: "{{remote}}"
    --identity: "{{identity}}"
    --cert: "{{files}}/client.crt"
    --stop-file: "{{stop_file}}"
    --rpc-url: "http://127.0.0.1:{{rpc_port}}"
"""


def published(tmp_path, text=PUBLISHED, name="published"):
    (tmp_path / name).mkdir()
    (tmp_path / name / "builder.yaml").write_text(text)
    return [tmp_path]


def test_a_builder_extends_another_and_adds_a_published_sidecar(tmp_path):
    result = plan(published(tmp_path), builder="published", builder_secrets=["dist"])
    assert value(result["argv"], "--block-engine-url") == value(plan()["argv"], "--block-engine-url")
    assert "--enable-scheduler-bindings" in result["argv"]
    sidecar = result["sidecar"]
    # The plan names the secret; its value only reaches the download.
    assert sidecar["release"] == {"url": "{dist}/scheduler", "sha256": SHA, "secrets": ["dist"]}
    assert sidecar["process"] == "scheduler" and result["sidecar_processes"]["scheduler"] == "published"
    assert value(sidecar["argv"], "--identity") == "{identity}"
    assert value(sidecar["argv"], "--cert") == "{files}/client.crt"
    assert value(sidecar["argv"], "--stop-file") == "{stop_file}"
    assert value(sidecar["argv"], "--remote") == "192.0.2.10:9000"
    assert value(sidecar["argv"], "--rpc-url") == "http://127.0.0.1:8899"
    assert sidecar["service"] == {"RestartPreventExitStatus": "78 79"}
    assert sidecar["environment"] == {"LOG_LEVEL": "info"}
    custom = plan([tmp_path], builder="published", builder_secrets=["dist"],
                  builder_options={"block_engine_url": "https://be.example.com"})  # fmt: skip
    assert value(custom["argv"], "--block-engine-url") == "https://be.example.com"


def test_an_extended_builder_keeps_its_files_where_they_are(tmp_path):
    options = {"relay_addrs": ["tcp://r:1"], "connector_core": 3}
    result = plan(published(tmp_path, "extends: gravity\n"), builder="published", builder_options=options)
    config = pathlib.Path(result["builder_dir"], result["sidecar"]["config"]).resolve()
    assert config == ROOT / "builders/gravity/config.toml.j2"


@pytest.mark.parametrize(
    "secrets, reason",
    [([], "sv_builder_secrets.dist is required"), (["dist", "x"], "sv_builder_secrets.x is unknown")],
)
def test_the_secrets_of_a_release_are_checked(tmp_path, secrets, reason):
    with pytest.raises(PlanError, match=reason):
        plan(published(tmp_path), builder="published", builder_secrets=secrets)


@pytest.mark.parametrize(
    "old, new, reason",
    [
        ('--remote: "{remote}"', '--remote: "{dist}"', "nothing is called dist"),
        ('sha256: "{program_sha256}"', 'sha256: "abc"', "needs the sha256"),
        ('url: "{dist}/scheduler"', 'url: "{dist}"', "must end with the program's name"),
        ("files: [client.crt, client.key]", "files: [../x]", "is not a file name"),
        ('Status: "78 79"', 'Status: "x"', "RestartPreventExitStatus: 'x' is not a value systemd takes"),
        ("environment: {LOG_LEVEL: info}", "environment: {2X: info}", "2X is not a valid variable name"),
        ("  release:", "  binary: bin/x\n  release:", "needs one of binary, source or release"),
        ("extends: jito", "extends: nope", "extends 'nope', which is unknown"),
        ('url: "{dist}/scheduler"', 'url: "{dist}/{identity}"', "nothing is called identity"),
        ("files: [client.crt, client.key]", "files: []", "uses {files} but lists no files"),
        ('Status: "78 79"', 'Status: "78 79", TimeoutStopSec: 1h', "TimeoutStopSec: '1h' is not a value"),
        ('Status: "78 79"', 'Status: "78 79", StartLimitBurst: x', "StartLimitBurst: 'x' is not a value"),
    ],
)
def test_a_mistake_in_a_published_sidecar_is_named(tmp_path, old, new, reason):
    assert PUBLISHED.count(old) == 1
    with pytest.raises(PlanError, match=reason):
        plan(published(tmp_path, PUBLISHED.replace(old, new)), builder="published", builder_secrets=["dist"])


def test_a_broken_builder_does_not_stop_the_plan_of_another(tmp_path):
    published(tmp_path, "sidecar: {release: {sha256: x}}\n", "broken")
    published(tmp_path, "extends: harmonic\n", "child")
    result = plan([tmp_path])
    assert "broken" not in result["sidecar_processes"].values()
    assert result["sidecar_processes"]["harmonic-scheduler"] in ("harmonic", "child")


def test_builders_that_extend_each_other_are_refused(tmp_path):
    published(tmp_path, "extends: b\n", "a")
    published(tmp_path, "extends: a\n", "b")
    with pytest.raises(PlanError, match="extends it in turn"):
        plan([tmp_path], builder="a")


def test_a_builder_file_needs_its_clients(tmp_path):
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine/builder.yaml").write_text("default_client: jito\n")
    with pytest.raises(PlanError, match="clients is missing"):
        plan([tmp_path], builder="mine")


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"user": "root"}, "sv_user"),
        ({"restart_idle_slots": -1}, "sv_restart_idle_slots"),
        ({"params": {**NODE["params"], "vote_account": "<vote account address>"}}, "sv_vote_account"),
        ({"params": {**NODE["params"], "port_range": "8000"}}, "sv_port_range"),
        ({"params": {**NODE["params"], "rpc_port": 99999}}, "sv_rpc_port"),
        ({"flags": {"rpc-port": 1}}, "must start with --"),
        ({"flags": {"--ledger": "/x"}}, "use sv_ledger_dir"),
        ({"flags": {"--identity": "/x"}}, "--identity"),
        ({"tpu": {"address": "1.2.3.4:5"}}, "sv_tpu.address has no meaning in mode own"),
    ],
)
def test_a_setting_that_cannot_work_is_refused(changes, reason):
    assert reason in problems(**changes)


def test_the_voter_may_differ_from_the_identity():
    assert value(plan(flags={"--authorized-voter": "/v.json"})["argv"], "--authorized-voter") == "/v.json"


@pytest.mark.parametrize(
    "version, wanted, expected",
    [
        ("4.5.2", ">=4.4.0", True),
        ("4.10.0", ">=4.9.0", True),
        ("4.5.0-rc.1", ">=4.5.0", False),
        ("4.5.0", ">=4.5.0-rc.1", True),
        ("4.6.0", ">=4.5.0,<4.6.0", False),
    ],
)
def test_versions(version, wanted, expected):
    assert version_matches(version, wanted) is expected


def patched(*names, **changes):
    return plan(patches=[{"name": n, "path": f"/p/{n}.patch", "sha256": n} for n in names], **changes)


def test_patches_make_another_release():
    plain, release = plan()["release"], patched("a", "b")["release"]
    assert plain["source"] is None and plain["id"] == plain["sha256"][:12]
    assert release["sha256"] == plain["sha256"] and len(release["source"]["commit"]) == 40
    ids = [plain["id"], release["id"], patched("b", "a")["release"]["id"], patched("a")["release"]["id"]]
    assert len(set(ids)) == 4
    assert patched("a", "b")["release"]["id"] == release["id"]


def test_an_untested_version_with_patches_needs_its_commit():
    untested = {"client_version": "4.5.9", "allow_untested": True, "client_sha256": "0" * 64}
    assert plan(**untested)["version"] == "4.5.9"
    with pytest.raises(PlanError, match="needs sv_client_commit"):
        patched("a", **untested)
    assert patched("a", client_commit="1" * 40, **untested)["release"]["source"]["commit"] == "1" * 40


@pytest.mark.parametrize("name", ["jito", "allnodes-jito", "allnodes-harmonic"])
def test_every_tested_version_can_be_patched(name):
    client = load_definitions([ROOT / "clients"], None)[name]
    assert set(client["source"]["commits"]) == set(client["release"]["tested"])


def test_a_commit_of_another_version_is_refused():
    with pytest.raises(PlanError, match="remove the setting"):
        patched("a", client_commit="1" * 40)


def test_another_release_does_not_inherit_the_source():
    from resolver import _inherit

    child = {"extends": "parent", "release": {"url": "x"}}
    parent = {"release": {"url": "y"}, "source": {"git": "y"}, "clusters": {}}
    assert "source" not in _inherit(child, {"parent": parent})
