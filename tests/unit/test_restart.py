import os

import pytest

from service import changes_only_sidecar, sidecar_stopped
from solana import RpcError, moment, next_gap

NODE = {"local_rpc": "local", "idle_slots": 100, "max_delinquent": 5}


@pytest.mark.parametrize(
    "slot, leader_slots, expected",
    [
        (10, [], (0, 990)),
        (10, [5], (0, 990)),
        (10, [110], (0, 100)),
        (10, [109], (100, 890)),
        (10, [10, 11, 12, 13], (4, 986)),  # leading right now
        (10, [50, 90, 300], (81, 209)),
        (850, [900], (None, 99)),  # nothing left before the epoch ends
        (950, [], (None, 50)),
    ],
)
def test_next_gap(slot, leader_slots, expected):
    assert next_gap(slot, 999, leader_slots, 100) == expected


def answers(**changes):
    results = {
        "getEpochInfo": {"absoluteSlot": 5010, "slotIndex": 10, "slotsInEpoch": 1000},
        "getLeaderSchedule": {"Me": []},
        "getRecentPerformanceSamples": [{"samplePeriodSecs": 60, "numSlots": 120}],
        "getHealth": "ok",
        "getVoteAccounts": {"current": [{"activatedStake": 99}], "delinquent": [{"activatedStake": 1}]},
        **changes,
    }

    def call(url, method, params=None):
        if isinstance(results[method], Exception):
            raise results[method]
        return results[method]

    return call


def test_ready_without_leader_slots():
    assert moment(NODE, "Me", answers())[0] is True


def test_an_identity_outside_the_schedule_leads_nothing():
    assert moment(NODE, "Me", answers(getLeaderSchedule=RpcError("x", code=-32022)))[0] is True


def test_waits_for_a_gap():
    ready, reason, seconds = moment(NODE, "Me", answers(getLeaderSchedule={"Me": [50, 129]}))
    assert (ready, seconds) == (False, 60)
    assert "starts in 60 s" in reason


def test_names_the_largest_gap_when_none_fits():
    ready, reason, seconds = moment({**NODE, "idle_slots": 995}, "Me", answers())
    assert (ready, seconds) == (False, 495)
    assert "largest is 990" in reason


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"getHealth": RpcError("behind by 200 slots")}, "not healthy"),
        (
            {"getVoteAccounts": {"current": [{"activatedStake": 9}], "delinquent": [{"activatedStake": 1}]}},
            "10.0 %",
        ),
    ],
)
def test_a_bad_moment(changes, reason):
    ready, text, _ = moment(NODE, "Me", answers(**changes))
    assert not ready and reason in text


@pytest.mark.parametrize(
    "changes", [{"getLeaderSchedule": None}, {"getLeaderSchedule": RpcError("timed out")}]
)
def test_an_unknown_schedule_is_an_error(changes):
    with pytest.raises(RpcError):
        moment(NODE, "Me", answers(**changes))


def bundle(path, files):
    path.mkdir()
    for name, text in files.items():
        (path / name).write_text(text)
    return path


UNIT = "sv-builder.service"


@pytest.mark.parametrize(
    "new, expected",
    [
        ({"start.sh": "a", UNIT: "flags 2"}, True),
        ({"start.sh": "a", UNIT: "flags 1", "builder.conf": "x"}, True),
        ({"start.sh": "b", UNIT: "flags 2"}, False),  # the validator changes too
        ({"start.sh": "a", UNIT: "flags 1"}, False),  # nothing changes
        ({"start.sh": "a"}, True),  # the sidecar goes away
    ],
)
def test_a_bundle_that_changes_only_the_sidecar(tmp_path, new, expected):
    old = bundle(tmp_path / "old", {"start.sh": "a", UNIT: "flags 1"})
    assert changes_only_sidecar(old, bundle(tmp_path / "new", new)) is expected


def test_the_stop_file_says_why_and_since_when(tmp_path):
    stop = tmp_path / "stop"
    assert sidecar_stopped(stop) is None
    stop.write_text("tripped at unix 1: lost the link\n")
    os.utime(stop, (0, 0))
    assert sidecar_stopped(stop) == {
        "reason": "tripped at unix 1: lost the link",
        "since": "1970-01-01 00:00 UTC",
    }
    stop.write_text("")
    assert sidecar_stopped(stop)["reason"] == "no reason given"
