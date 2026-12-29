import argparse
import base64
import json
import subprocess

import bam_boost
import pytest
from bam import gauges
from bam_boost import claim_open, forward, unclaimed
from doctor import check_boost

ME, OTHER = "Me111", "Other111"
WALLET, MINT, ACCOUNT = "Wallet111", "J1toso1", "Account111"
TREES = "https://trees/{epoch}.json"


def trees(listed):
    """A fetch that lists ME in the epochs of `listed`, and publishes nothing past 105."""

    def fetch(url):
        epoch = int(url.split("/")[-1].removesuffix(".json"))
        return (
            None
            if epoch > 105
            else [{"pubkey": OTHER, "amount": 1}, *([{"pubkey": ME, "amount": epoch}] * (epoch in listed))]
        )

    return fetch


def test_each_listed_epoch_that_is_still_open_is_claimed():
    tried = []
    outcomes = {
        101: (0, "ok"),
        102: (1, "Error: ... has already been claimed."),
        103: (1, "Error: blockhash expired"),
    }

    def claim(epoch):
        tried.append(epoch)
        return outcomes.get(epoch, (0, ""))

    results = claim_open(ME, 106, TREES, claim, trees({86, 87, 101, 102, 103}))
    assert tried == [87, 101, 102, 103]  # 86 is too old, the rest do not list ME
    assert [(r["epoch"], r["status"]) for r in results] == [
        (87, "claimed"),
        (101, "claimed"),
        (102, "done"),
        (103, "failed"),
    ]
    assert results[-1]["error"] == "Error: blockhash expired"
    state = {"voting": True, "epoch": 106, "epochs": results}
    assert unclaimed(state) == (1, 103, 3)
    assert unclaimed({"voting": False}) is None


def test_the_current_epoch_counts():
    assert [r["epoch"] for r in claim_open(ME, 105, TREES, lambda e: (0, ""), trees({105}))] == [105]


def test_the_collector_reports_a_claim_only_where_it_votes():
    state = {
        "time": 7,
        "voting": True,
        "epoch": 106,
        "epochs": [{"epoch": 100, "lamports": 5, "status": "failed"}],
    }
    text = gauges({"stopped": False, "boost": state})
    assert "sv_bam_boost_unclaimed_epochs 1\n" in text and "sv_bam_boost_unclaimed_lamports 5\n" in text
    assert (
        "sv_bam_boost_oldest_unclaimed_age_epochs 6\n" in text
        and "sv_bam_boost_run_timestamp_seconds 7\n" in text
    )
    assert "boost" not in gauges({"stopped": False, "boost": {"time": 7, "voting": False}})
    assert "forward" not in text
    state["forward"] = {"to": WALLET, "sent": 0, "error": "Error: blockhash not found"}
    text = gauges({"stopped": False, "boost": state})
    assert "sv_bam_boost_forward_failed 1\n" in text and "sv_bam_boost_run_timestamp_seconds 7\n" in text
    del state["forward"]["error"]
    assert "sv_bam_boost_forward_failed 0\n" in gauges({"stopped": False, "boost": state})


def balance(amount):
    """A token account as getAccountInfo returns it in base64: mint, owner, then the amount."""
    data = bytes(64) + amount.to_bytes(8, "little") + bytes(93)
    return {
        "data": [base64.b64encode(data).decode(), "base64"],
        "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
    }


ARGS = argparse.Namespace(staked=ME, mint=MINT, forward_to=WALLET, keypair="/keys/staked.json")


def holding(amount):
    """A token CLI that derives ACCOUNT and logs its calls, and a read that finds `amount` in it."""
    calls = []

    def token(*words):
        calls.append(words)
        return json.dumps({"associatedTokenAddress": ACCOUNT}) if words[0] == "address" else "ok"

    def read(account):
        assert account == ACCOUNT
        return None if amount is None else balance(amount)

    return token, read, calls


def test_all_jitosol_of_the_identity_goes_on():
    token, read, calls = holding(14)
    assert forward(ARGS, token, read) == 14
    assert calls == [
        ("address", "--token", MINT, "--owner", ME, "--verbose", "--output", "json"),
        ("transfer", MINT, "ALL", WALLET, "--owner", "/keys/staked.json", "--fee-payer", "/keys/staked.json",
         "--fund-recipient"),
    ]  # fmt: skip


@pytest.mark.parametrize("amount", [None, 0])
def test_nothing_to_send_sends_nothing(amount):
    """No transaction for an account not created yet or empty: each would cost a fee daily."""
    token, read, calls = holding(amount)
    assert forward(ARGS, token, read) == 0 and [c[0] for c in calls] == ["address"]


def run_main(tmp_path, monkeypatch, identity, account):
    """Run the script with a token CLI whose transfer fails; return its exit code, state and token calls."""
    calls = []

    def run(command, **_):
        calls.append(command[1])
        if command[1] == "address":
            return subprocess.CompletedProcess(
                command, 0, json.dumps({"associatedTokenAddress": ACCOUNT}), ""
            )
        return subprocess.CompletedProcess(command, 1, "", "Error: unable to confirm transaction")

    answers = {"getIdentity": {"identity": identity}, "getEpochInfo": {"epoch": 105}}
    answers["getAccountInfo"] = {"value": account}
    monkeypatch.setattr(bam_boost.subprocess, "run", run)
    monkeypatch.setattr(bam_boost, "rpc", lambda url, method, params=None: answers[method])
    monkeypatch.setattr(
        bam_boost, "claim_open", lambda *_: [{"epoch": 105, "lamports": 5, "status": "claimed"}]
    )
    words = ["--cli", "c", "--keypair", "k", "--staked", ME, "--rpc", "r", "--cluster", "testnet"]
    words += ["--program", "p", "--trees", TREES, "--state", str(tmp_path / "state.json")]
    with pytest.raises(SystemExit) as code:
        bam_boost.main([*words, "--token-cli", "t", "--mint", MINT, "--forward-to", WALLET])
    return code.value.code, json.loads((tmp_path / "state.json").read_text()), calls


def test_a_failed_transfer_keeps_the_claims_and_fails_the_run(tmp_path, monkeypatch):
    code, state, _ = run_main(tmp_path, monkeypatch, ME, balance(5))
    assert code == 1 and [e["status"] for e in state["epochs"]] == ["claimed"]
    assert state["forward"] == {"to": WALLET, "sent": 0, "error": "Error: unable to confirm transaction"}


def test_an_answer_that_is_no_token_account_is_a_failure_too(tmp_path, monkeypatch):
    code, state, _ = run_main(tmp_path, monkeypatch, ME, {"data": ["AAAA", "base64"]})
    assert code == 1 and state["forward"]["error"] == "not a token account: 3 bytes"
    code, state, _ = run_main(tmp_path, monkeypatch, ME, {"data": {"parsed": {}}})
    assert code == 1 and state["forward"]["error"].startswith("getAccountInfo did not answer in base64")


def test_a_spare_sends_nothing(tmp_path, monkeypatch):
    """The voter sends; a spare with the same keypair would race it."""
    code, state, calls = run_main(tmp_path, monkeypatch, OTHER, balance(5))
    assert (code, calls) == (0, []) and "forward" not in state


DAY = 86400


def ran(epoch, *claims, time=3 * DAY - 1):
    epochs = [{"epoch": e, "lamports": lamports, "status": status} for e, lamports, status in claims]
    return {"time": time, "voting": True, "epoch": epoch, "epochs": epochs}


def sent(state, forward):
    return {**state, "forward": {"to": WALLET, **forward}}


@pytest.mark.parametrize(
    "state, level, text",
    [
        (None, "warning", "has not run yet"),
        ({"time": 0, "voting": False}, "ok", "where the staked identity votes"),
        (ran(9, time=0), "warning", "ran 3 days ago"),
        (ran(9, (5, 2 * 10**9, "failed")), "warning", "of 1 epochs, 2.000 JitoSOL, is not claimed"),
        (ran(19, (9, 1, "failed")), "problem", "Jito takes an epoch back after 20"),
        (ran(9, (8, 10**9, "done")), "ok", "of 1 open epochs is claimed, 1.000 JitoSOL"),
        (sent(ran(9), {"sent": 5}), "ok", "is claimed, 0.000 JitoSOL, and it goes on to Wallet111"),
        (sent(ran(9), {"sent": 0, "error": "x"}), "warning", "JitoSOL did not go on to Wallet111"),
        (
            sent(ran(19, (9, 1, "failed")), {"sent": 0, "error": "x"}),
            "problem",
            "Jito takes an epoch back after 20; the claimed JitoSOL did not go on to Wallet111. `journalctl",
        ),
    ],
)
def test_the_doctor_judges_the_claim(state, level, text):
    found = check_boost(state, 3 * DAY)
    assert found[0] == level and text in found[1]
