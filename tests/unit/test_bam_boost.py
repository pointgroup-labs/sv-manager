import pytest
from bam import gauges
from bam_boost import claim_open, unclaimed
from doctor import check_boost

ME, OTHER = "Me111", "Other111"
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


DAY = 86400


def ran(epoch, *claims, time=3 * DAY - 1):
    epochs = [{"epoch": e, "lamports": lamports, "status": status} for e, lamports, status in claims]
    return {"time": time, "voting": True, "epoch": epoch, "epochs": epochs}


@pytest.mark.parametrize(
    "state, level, text",
    [
        (None, "warning", "has not run yet"),
        ({"time": 0, "voting": False}, "ok", "where the staked identity votes"),
        (ran(9, time=0), "warning", "ran 3 days ago"),
        (ran(9, (5, 2 * 10**9, "failed")), "warning", "of 1 epochs, 2.000 JitoSOL, is not claimed"),
        (ran(19, (9, 1, "failed")), "problem", "Jito takes an epoch back after 20"),
        (ran(9, (8, 10**9, "done")), "ok", "of 1 open epochs is claimed, 1.000 JitoSOL"),
    ],
)
def test_the_doctor_judges_the_claim(state, level, text):
    found = check_boost(state, 3 * DAY)
    assert found[0] == level and text in found[1]
