import pytest
from vote_account import (
    IDENTITY,
    WITHDRAWER,
    Failed,
    Problem,
    apply,
    check_cli,
    check_settings,
    check_steps,
    plan,
    read_info,
    read_vote,
    wanted,
)

VOTE = "Vote111111111111111111111111111111111111111"
NODE, OTHER, COLD = (
    "Node111111111111111111111111111111111111111",
    "Other11111111111111111111111111111111111111",
    "Co1d111111111111111111111111111111111111111",
)
CHAIN = {
    "epoch": 100,
    "node": NODE,
    "withdrawer": COLD,
    "voter": NODE,
    "next_voter": NODE,
    "voter_locked": False,
    "bls": "B",
    "inflation_rewards_commission_bps": 500,
    "block_revenue_commission_bps": 10000,
    "inflation_rewards_collector": VOTE,
    "block_revenue_collector": NODE,
}


def steps(vote=None, info=None, chain=CHAIN, identity=NODE, bls="B", info_now=None):
    want = wanted(vote or {}, info or {}, VOTE, identity, bls, chain)
    return plan(chain, want, VOTE, info_now or {})


def test_an_account_that_matches_needs_nothing():
    assert steps({"inflation_rewards_commission_bps": 500, "block_revenue_collector": "identity"}) == []


def test_unset_settings_leave_the_account_as_it_is():
    chain = {**CHAIN, "inflation_rewards_commission_bps": 10000, "inflation_rewards_collector": OTHER}
    assert steps(chain=chain) == []


def test_a_commission_change_says_when_it_counts():
    (step,) = steps({"inflation_rewards_commission_bps": 0})
    assert step["text"] == "Commission on inflation rewards: 5 % → 0 %, from epoch 101"
    assert step["args"] == ["vote-update-commission-bps", VOTE, "inflation-rewards", "0", WITHDRAWER]
    assert step["change"] == ["inflation_rewards_commission_bps", 500, 0]


def test_collectors_take_names():
    (step,) = steps({"block_revenue_collector": "vote_account"})
    assert step["args"] == ["vote-update-commission-collector", VOTE, "block-revenue", VOTE, WITHDRAWER]
    assert step["text"] == f"Block fees go to the vote account instead of identity {NODE}, from epoch 102"


def test_a_missing_bls_key_is_registered_by_the_voter_alone():
    (step,) = steps(chain={**CHAIN, "bls": None})
    assert step["args"] == ["vote-authorize-voter-checked", VOTE, IDENTITY, IDENTITY, "--use-v2-instruction"]
    assert WITHDRAWER not in step["args"]


def test_a_new_identity_takes_the_account_its_votes_and_its_fees():
    texts = [step["text"] for step in steps(identity=OTHER, bls="B2")]
    fields = [step["change"][0] for step in steps(identity=OTHER, bls="B2")]
    assert fields == ["node", "voter", "block_revenue_collector"]
    assert "from epoch 102" in texts[1]
    voter = steps(identity=OTHER, bls="B2")[1]
    # The old voter cannot sign for the new one; the withdrawer can.
    assert voter["args"] == [
        "vote-authorize-voter-checked",
        VOTE,
        WITHDRAWER,
        IDENTITY,
        "--use-v2-instruction",
    ]


def test_fees_sent_elsewhere_stay_there_after_a_new_identity():
    chain = {**CHAIN, "block_revenue_collector": VOTE}
    assert "block_revenue_collector" not in [step["change"][0] for step in steps(chain=chain, identity=OTHER)]


def test_validator_info_is_published_whole_and_only_when_it_differs():
    info = {"name": "Mine", "website": "https://example.com"}
    assert steps(info=info, info_now={"name": "Mine", "website": "https://example.com"}) == []
    (step,) = steps(info=info, info_now={"name": "Old", "keybaseUsername": "k"})
    assert step["args"] == ["validator-info", "publish", "Mine", "-w", "https://example.com"]
    assert WITHDRAWER not in step["args"]


@pytest.mark.parametrize(
    ("vote", "info", "withdrawer", "problem"),
    [
        ({"inflation_rewards_commission_bps": 10001}, {}, "", "0 to 10000"),
        ({"inflation_rewards_commission_bps": "5"}, {}, "", "0 to 10000"),
        ({"block_revenue_collector": "cold"}, {}, "", "an address, vote_account or identity"),
        ({"commission": 5}, {}, "", "sv_vote.commission is unknown"),
        ({}, {"website": "https://example.com"}, "", "needs a name"),
        ({}, {"name": "x" * 81}, "", "at most 80 bytes"),
        ({}, {"name": "n", "website": "example.com"}, "", "http"),
        ({}, {}, "/no/such/keypair.json", "keypair file on this machine or usb://ledger"),
        ({}, {}, "prompt://", "keypair file on this machine or usb://ledger"),
    ],
)
def test_settings_that_cannot_work_are_refused(vote, info, withdrawer, problem):
    assert any(problem in text for text in check_settings(vote, info, withdrawer))


def test_settings_that_work_pass(tmp_path):
    keypair = tmp_path / "cold.json"
    keypair.write_text("[]")
    vote = {"inflation_rewards_commission_bps": 0, "block_revenue_collector": "vote_account"}
    assert check_settings(vote, {"name": "Mine", "icon_url": "https://example.com/i.png"}, str(keypair)) == []
    assert check_settings({}, {}, "usb://ledger?key=1") == []


def cli(missing=None, version="solana-cli 3.1.10"):
    def run(argv):
        if argv[:2] == ["solana", "--version"]:
            return 0, version
        if missing and missing in argv:
            return 2, "error: unrecognized subcommand"
        return 0, "--use-v2-instruction"

    return run


def test_an_old_cli_is_refused_with_the_way_to_a_new_one():
    with pytest.raises(Problem, match="solana-cli 3.1.10 on this machine.*release.anza.xyz") as error:
        check_cli(cli(missing="vote-update-commission-bps"))
    assert error.value.refusal == "old_cli"
    check_cli(cli())


def answer(vote_info, epoch=100):
    def call(url, method, params=None):
        if method == "getEpochInfo":
            return {"epoch": epoch}
        account = (
            None
            if vote_info is None
            else {
                "owner": "Vote111111111111111111111111111111111111111",
                "data": {"parsed": {"type": "vote", "info": vote_info}},
            }
        )
        return {"value": account}

    return call


def test_the_vote_account_is_read_with_the_voter_of_this_epoch():
    info = {
        "nodePubkey": NODE, "authorizedWithdrawer": COLD, "blsPubkeyCompressed": "B", "commission": 5,
        "inflationRewardsCommissionBps": 500, "blockRevenueCommissionBps": 10000,
        "inflationRewardsCollector": VOTE, "blockRevenueCollector": NODE,
        "authorizedVoters": [{"epoch": 102, "authorizedVoter": OTHER},
                             {"epoch": 90, "authorizedVoter": NODE}],
    }  # fmt: skip
    chain = read_vote("u", VOTE, answer(info))
    assert (chain["voter"], chain["next_voter"], chain["epoch"]) == (NODE, OTHER, 100)
    assert chain["voter_locked"]  # changed in epoch 100, for 102
    assert not read_vote("u", VOTE, answer(info, epoch=101))["voter_locked"]
    with pytest.raises(Problem, match="no vote account") as error:
        read_vote("u", VOTE, answer(None))
    assert error.value.refusal == "no_vote_account"


def test_validator_info_counts_only_when_the_identity_signed_it():
    def call(url, method, params):
        keys = [{"pubkey": "Va1idator1nfo111111111111111111111111111111", "signer": False}]
        unsigned = {
            "info": {"keys": [*keys, {"pubkey": NODE, "signer": False}], "configData": {"name": "fake"}}
        }
        signed = {"info": {"keys": [*keys, {"pubkey": NODE, "signer": True}], "configData": {"name": "Mine"}}}
        return [{"account": {"data": {"parsed": parsed}}} for parsed in (unsigned, signed)]

    assert read_info("u", NODE, call) == {"name": "Mine"}


def test_apply_signs_with_the_identity_and_stops_at_the_first_failure():
    ran = []

    def run(argv):
        ran.append(argv)
        return (1, "Error: custom program error: 0x3") if len(ran) == 2 else (0, "Signature: s")

    done = steps({"inflation_rewards_commission_bps": 0, "inflation_rewards_collector": OTHER})
    with pytest.raises(Failed, match=r"1 of 2 changes are done.*0x3"):
        apply(done, "http://rpc", "/k/identity.json", "usb://ledger", run, print)
    assert ran[0][:7] == [
        "solana",
        "--url",
        "http://rpc",
        "--keypair",
        "/k/identity.json",
        "--commitment",
        "confirmed",
    ]
    assert ran[0][-1] == "usb://ledger"


def cluster(accounts):
    def call(url, method, params):
        if method == "getMinimumBalanceForRentExemption":
            return 890880
        return {"value": accounts.get(params[0])}

    return call


FEATURE = {"owner": "Feature111111111111111111111111111111111111", "data": ["AQAAAAAAAAAA", "base64"]}
SYSTEM = {"owner": "11111111111111111111111111111111", "lamports": 10**9, "space": 0}


def check(vote, withdrawer="cold.json", accounts=None, key=COLD):
    todo = steps(vote)
    check_steps(CHAIN, todo, "u", VOTE, withdrawer, lambda: key, cluster(accounts or {}))


@pytest.mark.parametrize(
    ("vote", "withdrawer", "accounts", "key", "refusal"),
    [
        ({"block_revenue_commission_bps": 0}, "cold.json", {}, COLD, "not_on_cluster"),
        ({"inflation_rewards_collector": OTHER}, "cold.json", {}, COLD, "bad_collector"),
        (
            {"inflation_rewards_collector": OTHER},
            "cold.json",
            {OTHER: {**SYSTEM, "lamports": 1}},
            COLD,
            "bad_collector",
        ),
        ({"inflation_rewards_commission_bps": 0}, "", {}, COLD, "needs_withdrawer"),
        ({"inflation_rewards_commission_bps": 0}, "cold.json", {}, NODE, "wrong_withdrawer"),
    ],
)
def test_steps_the_cluster_would_refuse_are_refused_first(vote, withdrawer, accounts, key, refusal):
    with pytest.raises(Problem) as error:
        check(vote, withdrawer, accounts, key)
    assert error.value.refusal == refusal


def test_a_second_voter_change_in_one_epoch_waits_for_the_next():
    chain = {**CHAIN, "voter_locked": True}
    with pytest.raises(Problem, match="takes the next change in epoch 101") as error:
        check_steps(
            chain, steps(chain=chain, identity=OTHER), "u", VOTE, "cold.json", lambda: COLD, cluster({})
        )
    assert error.value.refusal == "wait"


def test_steps_the_cluster_takes_pass():
    accounts = {"BSJU9mabq6RAZb9cYsunqts1LfZ4Fp9GDAZxFWwevumX": FEATURE, OTHER: SYSTEM}
    check({"block_revenue_commission_bps": 0, "inflation_rewards_collector": OTHER}, accounts=accounts)
    # The identity signs for BLS alone; nobody asks for the withdrawer.
    check_steps({**CHAIN, "bls": None}, steps(chain={**CHAIN, "bls": None}), "u", VOTE, "", None, cluster({}))
