import pytest
from doctor import (
    ADMISSION_FEE,
    check_admission,
    check_blocks,
    check_cpu,
    check_disks,
    check_identity_balance,
    check_keys,
    check_service,
    check_sidecar,
    check_sync,
    check_version,
    check_votes,
    check_wear,
    judge,
    known,
)

from solana import RpcError

RENT = 10_016_750
VOTE = {
    "nodePubkey": "Me",
    "authorizedWithdrawer": "Cold",
    "authorizedVoters": [{"epoch": 8, "authorizedVoter": "Old"}, {"epoch": 9, "authorizedVoter": "Me"}],
    "blsPubkeyCompressed": "key",
    "pendingDelegatorRewards": "0",
}


@pytest.mark.parametrize(
    ("lamports", "level"),
    [
        (RENT + ADMISSION_FEE - 1, "problem"),
        (RENT + ADMISSION_FEE, "warning"),
        (RENT + 5 * ADMISSION_FEE, "ok"),
    ],
)
def test_admission_needs_rent_and_fee(lamports, level):
    assert check_admission(VOTE, lamports, RENT, 9)[0] == level


def test_admission_names_the_missing_sum_and_the_lost_epoch():
    text = check_admission(VOTE, RENT + ADMISSION_FEE // 2, RENT, 9)[1]
    assert "0.40 SOL or more before epoch 10" in text and "epoch 11" in text


def test_rewards_of_delegators_do_not_pay_the_fee():
    vote = {**VOTE, "pendingDelegatorRewards": "1"}
    assert check_admission(vote, RENT + ADMISSION_FEE, RENT, 9)[0] == "problem"


def test_admission_needs_a_bls_key():
    level, text = check_admission({**VOTE, "blsPubkeyCompressed": None}, 10**12, RENT, 9)
    assert level == "problem" and "BLS" in text


def test_keys():
    assert check_keys(VOTE, 9, "Me", {"Me"})[0] == "ok"
    assert check_keys(VOTE, 8, "Me", {"Me"})[0] == "problem"  # the change takes effect in the next epoch
    assert check_keys(VOTE, 9, "Other", {"Me"})[0] == "problem"
    assert check_keys(VOTE, 9, "Me", {"Other"})[0] == "problem"


def test_a_withdrawer_on_the_server_is_a_risk():
    level, text = check_keys({**VOTE, "authorizedWithdrawer": "Me"}, 9, "Me", {"Me"})
    assert level == "warning" and "offline" in text


def test_service():
    active = {"service": "active"}
    assert check_service(active, 0, True)[0] == "ok"
    assert check_service(active, 3, True)[0] == "warning"
    assert check_service(active, 0, False)[0] == "problem"
    assert check_service({"service": "activating"}, 9, True)[0] == "problem"


def test_a_sidecar_stopped_on_purpose_is_only_a_warning():
    stopped = {"since": "2026-12-30 10:00 UTC", "reason": "tripped at unix 1: lost the link"}
    assert check_sidecar("inactive", stopped) == (
        "warning",
        "the block builder's sidecar is off since 2026-12-30 10:00 UTC: tripped at unix 1: lost the link; "
        "`make builder-start` turns it on",
    )
    assert check_sidecar("inactive", None)[0] == "problem"
    assert check_sidecar("activating", None)[0] == "problem"


def test_only_a_staked_node_must_keep_up():
    late = {"slots_behind": 900, "errors": {"health": "behind"}}
    assert check_sync({**late, "staked": True})[0] == "problem"
    assert check_sync({**late, "staked": False})[0] == "warning"
    assert check_sync({"slots_behind": 3, "health": "ok", "staked": True, "errors": {}})[0] == "ok"


def test_a_spare_reports_that_nobody_votes():
    level, text = check_votes({"last_vote_age": 500, "delinquent": True, "staked": False})
    assert level == "problem" and "make activate" in text


def version_of(mine, others, **me):
    nodes = [{"pubkey": "Me", "version": mine, "clientId": "Jito", **me}]
    nodes += [{"pubkey": f"P{i}", "version": v, "clientId": c} for i, (v, c, _) in enumerate(others)]
    accounts = {
        "current": [{"nodePubkey": f"P{i}", "activatedStake": s} for i, (_, _, s) in enumerate(others)]
    }
    return check_version(nodes, accounts, "Me")[0]


def test_version_compares_with_the_same_client_only():
    assert version_of("4.5.1", [("4.5.2", "Jito", 60), ("4.5.1", "Jito", 40)]) == "warning"
    assert version_of("4.5.1", [("4.5.2", "Jito", 40), ("4.5.1", "Jito", 60)]) == "ok"
    assert version_of("4.5.1", [("26.11.5", "Firedancer", 90), ("4.5.1", "Jito", 10)]) == "ok"
    assert version_of("4.10.0", [("4.9.9", "Jito", 90)]) == "ok"
    assert version_of("4.5.1", []) == "ok"


def test_blocks():
    def level(slots, blocks):
        return check_blocks({"value": {"byIdentity": {"Me": [slots, blocks]}}}, "Me")[0]

    assert level(4, 1) == "ok"  # one bad slot group says little
    assert level(8, 4) == "warning"
    assert level(400, 390) == "ok"
    assert check_blocks({"value": {"byIdentity": {}}}, "Me")[0] == "ok"


def test_disks_and_balance_and_cpu():
    assert check_disks({"/": (50, 50), "/data": (91, 9)})[0] == "warning"
    assert check_disks({"/": (95, 5)})[0] == "problem"
    assert check_identity_balance(1)[0] == "warning"
    assert check_cpu({("powersave", "performance"), ("performance", "")})[0] == "ok"
    assert check_cpu({("powersave", "balance_performance")})[0] == "warning"


def test_wear():
    def log(warning=0, spare=100, limit=10, used=0):
        return bytes([warning, 0, 0, spare, limit, used]) + bytes(506)

    assert check_wear("nvme0", log())[0] == "ok"
    assert check_wear("nvme0", log(used=95))[0] == "warning"
    assert check_wear("nvme0", log(spare=5))[0] == "problem"
    assert check_wear("nvme0", log(warning=0b1000))[0] == "problem"
    assert check_wear("nvme0", log(warning=0b0010))[0] == "ok"  # temperature


def test_what_cannot_be_read_is_unknown():
    def broken():
        raise RpcError("down")

    assert judge("x", broken) == {"check": "x", "level": "unknown", "message": "could not check: down"}
    missing = judge("x", lambda: check_sync(known({"errors": {"slot": "down"}}, "slot")))
    assert missing["level"] == "unknown"
