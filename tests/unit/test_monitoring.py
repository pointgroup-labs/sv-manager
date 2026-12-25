"""`make doctor` and the alert rules must agree on what is wrong."""

import pathlib

import doctor
import yaml

ROOT = pathlib.Path(__file__).parents[2]
RULES = {
    rule["alert"]: rule["expr"]
    for rule in yaml.safe_load((ROOT / "monitoring/alerts.yml").read_text())["groups"][0]["rules"]
}
RENT = 0.0101  # of a vote account, rounded up


def limits(name):
    words = RULES[name].replace("(", " ").replace(")", " ").split()
    return [float(words[i + 1]) for i, word in enumerate(words) if word in ("<", ">", ">=")]


def test_the_alerts_use_the_limits_of_doctor():
    fee = doctor.ADMISSION_FEE / doctor.SOL
    assert limits("VoteAccountEmpty") == [fee + RENT]
    assert limits("VoteAccountLow") == [doctor.FEW_EPOCHS * fee + RENT, fee + RENT]
    assert limits("IdentityLow") == [doctor.LOW_IDENTITY / doctor.SOL]
    assert limits("ValidatorBehind") == [doctor.MAX_BEHIND]
    assert limits("DiskAlmostFull") == [doctor.DISK_WARNING]
    assert limits("DiskWorn") == [doctor.WORN_OUT]
    assert limits("SkipsBlocks") == [doctor.LEADER_WINDOW - 0.5, doctor.MAX_SKIPPED]
