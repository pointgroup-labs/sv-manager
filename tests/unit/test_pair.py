import pytest
from identity import logs_the_switch
from pair import Problem, choose_source

HERE = {
    "identity": "U1",
    "runs": True,
    "proven": True,
    "boots_staked": False,
    "voters": ["S"],
    "staked": "S",
    "unstaked": "U1",
    "votes_for": "V",
    "genesis": "G",
}
THERE = {**HERE, "identity": "S", "unstaked": "U2", "history": True, "confirms": True}
IDLE = {**THERE, "identity": "U3", "unstaked": "U3"}


def choose(here=HERE, others=None, staked_boot=(), **options):
    others = others or {"b": THERE}
    boots = {host: host in staked_boot for host in ("a", *others)}
    return choose_source("a", here, others, "V", boots, **options)


@pytest.mark.parametrize("host", ["a", "b"])
def test_an_unproven_client_needs_a_decision(host):
    here, there = ({**one, "proven": name != host} for name, one in (("a", HERE), ("b", THERE)))
    with pytest.raises(Problem, match=f"^{host} runs Firedancer.* `make activate` for a") as error:
        choose(here, {"b": there})
    assert error.value.refusal == "unsuitable_host"
    assert choose(here, {"b": there}, allow_untested=True) == "b"


def test_the_voting_host_is_found():
    assert choose() == "b"
    assert (
        choose(others={"b": IDLE, "c": THERE, "d": {"identity": None, "runs": False, "boots_staked": False}})
        == "c"
    )


def test_a_sick_source_can_be_replaced():
    assert choose(others={"b": {k: v for k, v in THERE.items() if k != "genesis"}}) == "b"


def test_a_repeat_has_nothing_to_do():
    assert choose({**HERE, "identity": "S"}, {"b": IDLE}) is None


@pytest.mark.parametrize(
    "here, there, refusal",
    [
        ({"identity": None}, {}, "restart_first"),
        ({"votes_for": "Other"}, {}, "restart_first"),
        ({"identity": "Foreign"}, {}, "restart_first"),
        ({"identity": "S"}, {}, "not_safe"),
        ({}, {"identity": "U2"}, "nobody_votes"),
        ({}, {"votes_for": "Other"}, "unsuitable_host"),
        ({}, {"genesis": "X"}, "unsuitable_host"),
        ({}, {"unstaked": "U1"}, "unsuitable_host"),
        ({}, {"unstaked": None}, "unsuitable_host"),
        ({}, {"identity": None}, "not_safe"),
        ({}, {"boots_staked": True}, "invalid_settings"),
        ({"voters": ["Other"]}, {}, "unsuitable_host"),
        ({}, {"history": False}, "unsuitable_host"),
        ({}, {"confirms": False}, "unsuitable_host"),
    ],
)
def test_everything_else_is_refused(here, there, refusal):
    with pytest.raises(Problem) as problem:
        choose({**HERE, **here}, {"b": {**THERE, **there}})
    assert problem.value.refusal == refusal


@pytest.mark.parametrize("host", ["a", "b"])
def test_no_host_of_the_pair_may_boot_staked(host):
    with pytest.raises(Problem, match=f"for {host} and run"):
        choose(staked_boot=[host])


def test_two_voters_are_an_alarm():
    with pytest.raises(Problem, match="b and c run S at the same time"):
        choose(others={"b": THERE, "c": THERE})


@pytest.mark.parametrize(
    "rust_log, answer",
    [
        (None, True),
        ("info", True),
        ("warn,solana_metrics=error", True),
        ("solana=info,agave=info", True),
        ("agave_votor=debug", True),
        ("error", False),
        ("solana=info", False),
        ("info,agave_votor=error", False),
        ("info,agave_votor::event_handler=off", False),
    ],
)
def test_the_log_must_show_warnings_of_the_voting_thread(rust_log, answer):
    assert logs_the_switch(rust_log) is answer
