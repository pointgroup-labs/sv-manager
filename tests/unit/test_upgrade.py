import pytest
from pair import Problem
from upgrade import order as choose

RUNS = {"runs": True, "staked": "S", "votes_for": "V", "proven": True, "voters": ["S"], "genesis": "G"}
# It boots staked now; with `sv_resume_staked: false` the upgrade installs the other link first.
VOTES = {**RUNS, "identity": "S", "unstaked": "U1", "boots_staked": True, "history": True, "confirms": True}
IDLE = {**RUNS, "identity": "U2", "unstaked": "U2", "boots_staked": False, "history": False, "confirms": True}
DOWN = {"runs": False, "identity": None, "boots_staked": False}


def order(found, vote_accounts, staked_boot=(), untested=()):
    return choose(
        found,
        vote_accounts,
        {host: host in staked_boot for host in found},
        {host: host in untested for host in found},
    )


def test_the_spare_takes_over_and_the_voter_follows():
    assert order({"a": VOTES, "b": IDLE}, {"a": "V", "b": "V"}) == {
        "a": {"role": "source", "to": "b"},
        "b": {"role": "target", "from": "a"},
    }


def test_a_running_spare_is_preferred():
    found = {"a": VOTES, "b": DOWN, "c": IDLE}
    assert order(found, dict.fromkeys(found, "V")) == {
        "a": {"role": "source", "to": "c"},
        "b": {"role": "spare"},
        "c": {"role": "target", "from": "a"},
    }


def test_without_a_spare_the_voter_restarts_alone():
    assert order({"a": VOTES}, {"a": "V"}, staked_boot=["a"]) == {"a": {"role": "alone"}}


def test_a_voter_alone_that_boots_unstaked_needs_make_activate():
    assert order({"a": VOTES}, {"a": "V"}) == {"a": {"role": "alone", "activate": True}}


def test_when_nobody_votes_one_host_is_named_for_make_activate():
    roles = order({"a": DOWN, "b": IDLE}, {"a": "V", "b": "V"})
    assert roles == {"a": {"role": "spare"}, "b": {"role": "spare", "activate": True}}


def test_each_vote_account_is_upgraded_on_its_own():
    found = {"a": VOTES, "b": IDLE, "c": VOTES}
    assert order(found, {"a": "V", "b": "V", "c": "W"}, staked_boot=["c"]) == {
        "a": {"role": "source", "to": "b"},
        "b": {"role": "target", "from": "a"},
        "c": {"role": "alone"},
    }


def test_every_host_of_the_vote_account_takes_part():
    with pytest.raises(Problem, match=r"^c also has the vote account V\. .*: NODE=a,c$") as error:
        order({"a": VOTES}, {"a": "V", "b": "W", "c": "V"})
    assert error.value.refusal == "needs_node"


def test_two_voters_stop_everything():
    with pytest.raises(Problem, match="^a and b run S at the same time") as error:
        order({"a": VOTES, "b": VOTES}, {"a": "V", "b": "V"})
    assert error.value.refusal == "not_safe"


def test_a_host_that_may_vote_stops_everything():
    with pytest.raises(Problem, match="^The validator on b runs but does not say") as error:
        order({"a": VOTES, "b": {"runs": True, "identity": None}}, {"a": "V", "b": "V"})
    assert error.value.refusal == "not_safe"


@pytest.mark.parametrize("voter", [VOTES, IDLE])
def test_no_host_of_two_may_boot_staked(voter):
    with pytest.raises(Problem, match="^Set `sv_resume_staked: false` for b ") as error:
        order({"a": voter, "b": IDLE}, {"a": "V", "b": "V"}, staked_boot=["b"])
    assert error.value.refusal == "invalid_settings"


def test_the_hotswap_is_checked_before_anything_restarts():
    with pytest.raises(Problem, match="^a has no vote history") as error:
        order({"a": {**VOTES, "history": False}, "b": IDLE}, {"a": "V", "b": "V"})
    assert error.value.refusal == "unsuitable_host"
    with pytest.raises(Problem, match="^b runs Firedancer"):
        order({"a": VOTES, "b": {**IDLE, "proven": False}}, {"a": "V", "b": "V"})
    assert order({"a": VOTES, "b": {**IDLE, "proven": False}}, {"a": "V", "b": "V"}, untested=["b"])


def test_a_spare_that_does_not_run_is_checked_after_its_restart():
    roles = order({"a": {**VOTES, "history": False}, "b": DOWN}, {"a": "V", "b": "V"})
    assert roles["b"] == {"role": "target", "from": "a"}
