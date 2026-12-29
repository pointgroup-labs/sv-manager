import datetime

import pytest
from bam import from_metrics, is_legacy, is_registry, measure, parse_metrics, scheduled, stopped
from bam_switch import commands
from doctor import check_bam, check_identity_balance
from test_status import ANSWERS, NODE

from solana import RpcError
from status import describe, read

REGISTRY = "https://testnet.registry.bam.jito.wtf/v1/nodes"
TODAY = datetime.date(2026, 12, 29)
METRICS = """# HELP bam_is_healthy Whether ...
bam_is_enabled{kind="bam",kind_id="0"} 1
bam_is_healthy{kind="bam",kind_id="0"} 1
bam_is_registry_enabled{kind="bam",kind_id="0"} 1
bam_registry_selected_ip{kind="bam",kind_id="0"} 3405803777
bam_registry_selected_port{kind="bam",kind_id="0"} 50056
bam_registry_selected_rtt_nanos{kind="bam",kind_id="0"} 2345000
pack_bam_x 7
"""


def node(**changes):
    return {**NODE, "bam_url": REGISTRY, "bam_stopped": False, "firedancer": False, **changes}


def answer(leads=True, tpu="2.2.2.2:2"):
    def call(url, method, params=None):
        if method == "getLeaderSchedule":
            if not leads:
                raise RpcError("Invalid identity", code=-32022)
            return {"Me": [5, 6]}
        if method == "getClusterNodes":
            return [{"pubkey": "Me", "gossip": "1.1.1.1:1", "tpuQuic": tpu}]
        return {"local": 95, "cluster": 100}[url] if method == "getSlot" else ANSWERS[method]

    return call


def bam_line(report):
    return next(line for line in describe(report) if line.startswith("bam: "))


def test_registry_and_legacy_addresses():
    assert is_registry(REGISTRY) and not is_registry("https://203.0.113.1:50056")
    assert is_legacy("http://mainnet.bam.jito.wtf:50055") and is_legacy("http://ams.mainnet.bam.jito.wtf")
    assert is_legacy("203.0.113.1:50055")
    assert not is_legacy(REGISTRY) and not is_legacy("https://203.0.113.1:50056")


def test_agave_is_connected_while_it_gossips_the_tpu_of_bam():
    report = read(node(), answer())
    assert report["bam"]["connected"] and bam_line(report) == "bam: connected, TPU 2.2.2.2:2"
    report = read(node(), answer(tpu="1.1.1.1:8009"))
    assert not report["bam"]["connected"] and "not connected" in bam_line(report)
    report = read(node(public_tpu="3.3.3.3:8003"), answer(tpu="3.3.3.3:8009"))
    assert not report["bam"]["connected"]  # its own address on another host, which `sv_tpu` set


def test_a_spare_without_leader_slots_waits():
    report = read(node(), answer(leads=False, tpu="1.1.1.1:8009"))
    assert report["bam"]["scheduled"] is False and "waits" in bam_line(report)
    assert scheduled(lambda *_: {}, "Me") is False
    with pytest.raises(RpcError):
        scheduled(lambda *_: (_ for _ in ()).throw(RpcError("timed out")), "Me")


def test_a_stop_by_the_operator_is_said(tmp_path):
    report = read(node(bam_stopped=True), answer())
    assert "make builder-start" in bam_line(report) and "scheduled" not in report["bam"]
    (tmp_path / "bam-stopped").write_text("41\n")
    assert stopped(tmp_path, 41) and not stopped(tmp_path, 42) and not stopped(tmp_path / "x", 41)


def test_firedancer_reports_its_node():
    report = read(node(firedancer=True), answer(), metrics=lambda: parse_metrics(METRICS))
    assert report["bam"]["node"] == "203.0.113.1:50056" and report["bam"]["rtt_ms"] == 2.3
    assert bam_line(report) == "bam: connected to 203.0.113.1:50056, 2.3 ms"
    old = from_metrics({"bam_is_healthy": 0.0}, "http://mainnet.bam.jito.wtf:50055")
    assert old == {"connected": False, "registry": False, "node": "http://mainnet.bam.jito.wtf:50055"}
    with pytest.raises(RpcError, match="no BAM metrics"):
        from_metrics({}, REGISTRY)


def test_a_failed_read_is_unknown():
    def broken(*_):
        raise RpcError("down")

    assert bam_line(read(node(firedancer=True), answer(), metrics=broken)) == "bam: unknown (down)"
    assert not any(line.startswith("bam: ") for line in describe(read(NODE, answer())))


@pytest.mark.parametrize(
    "state, level, text",
    [
        ({"stopped": True}, "warning", "make builder-start"),
        ({"stopped": False, "scheduled": False}, "ok", "waits"),
        ({"stopped": False, "scheduled": True, "connected": False}, "problem", "not connected"),
        ({"stopped": False, "scheduled": True, "connected": True, "tpu": "2.2.2.2:2"}, "ok", "connected"),
        (
            {
                "stopped": False,
                "scheduled": True,
                "connected": True,
                "node": "http://mainnet.bam.jito.wtf:50055",
            },
            "warning",
            "in 34 days",
        ),
    ],
)
def test_the_doctor_judges_bam(state, level, text):
    found = check_bam({"url": REGISTRY, **state}, TODAY)
    assert found[0] == level and text in found[1]


def test_bam_asks_for_more_sol_on_the_identity():
    assert check_identity_balance(10**9, 2)[0] == "warning"
    assert "Jito" in check_identity_balance(10**9, 2)[1]
    assert check_identity_balance(3 * 10**9, 2)[0] == "ok"
    assert check_identity_balance(10**9, None)[0] == "ok"


def test_the_nearest_node_must_be_within_30_ms():
    listed = [("203.0.113.1:50056", "fra"), ("203.0.113.2:50056", "ams"), ("203.0.113.3:50056", "tyo")]
    far = {"203.0.113.1": 31.0, "203.0.113.2": 45.0, "203.0.113.3": None}
    problem, lines = measure(REGISTRY, False, lambda host, port: far[host], lambda url: listed)
    assert "fra), is 31 ms away" in problem and lines[-1] == "203.0.113.3:50056 (tyo): no answer"
    near = {**far, "203.0.113.2": 2.0}
    problem, lines = measure(REGISTRY, False, lambda host, port: near[host], lambda url: listed)
    assert problem == "" and lines[0] == "203.0.113.2:50056 (ams): 2.0 ms"
    problem, _ = measure(REGISTRY, False, lambda host, port: None, lambda url: listed)
    assert "port 50056" in problem
    problem, _ = measure(REGISTRY, False, lambda *_: 1.0, lambda url: [])
    assert "lists no node" in problem


def test_a_fixed_node_or_an_old_address_is_measured_itself():
    ports = []
    problem, lines = measure(
        "http://mainnet.bam.jito.wtf", False, lambda host, port: ports.append(port) or 5.0
    )
    assert problem == "" and ports == [50055]
    problem, _ = measure("https://203.0.113.1", True, lambda host, port: ports.append(port))
    assert "does not answer on port 50056" in problem


def test_an_unreadable_registry_is_named():
    def unreadable(url):
        raise OSError("timed out")

    assert "Cannot read the BAM registry" in measure(REGISTRY, False, lambda *_: 1.0, unreadable)[0]


def test_the_switch_speaks_each_clients_command():
    registry, node = (
        {"bam_url": REGISTRY, "bam_direct": False},
        {"bam_url": "http://203.0.113.1", "bam_direct": True},
    )
    assert commands(False, registry, False) == ["set-bam-config", "--bam-url"]  # empty turns it off
    assert commands(False, registry, True) == ["set-bam-config", "--bam-url", REGISTRY]
    assert commands(False, node, True) == [
        "set-bam-config",
        "--bam-url",
        "http://203.0.113.1",
        "--bam-direct",
    ]
    assert commands(True, registry, True) == ["set-bam", "--enable", "--url", REGISTRY]
    assert commands(True, registry, False) == ["set-bam", "--disable"]
