from report import GUARD, Report


def report(dry_run=False):
    return Report("deploy", dry_run)


def test_a_preview_offers_its_code():
    run = report(dry_run=True)
    run.play = GUARD
    run.ok("a", "Name the change", "set_fact", {"ansible_facts": {"sv_code": "abc"}})
    run.play = "Install"
    run.ok("a", "Write", "copy", {"changed": True}, "+new")
    run.ok("a", "Next step", "debug", {"msg": "make restart"})
    result = run.summary()
    assert (result["outcome"], result["confirm"]) == ("ok", "abc")
    assert result["hosts"]["a"] == {
        "outcome": "ok",
        "changes": [{"task": "Write", "diff": "+new"}],
        "messages": [],
        "next": "make restart",
    }


def test_a_failed_preview_has_no_code():
    run = report(dry_run=True)
    run.ok("a", "Name the change", "set_fact", {"ansible_facts": {"sv_code": "abc"}})
    run.failed("a", "Check", {"msg": "no"}, "unsuitable_host")
    assert "confirm" not in run.summary()


def test_a_host_that_only_passed_the_guard_did_not_run():
    run = report()
    run.play = GUARD
    run.ok("a", "Check", "assert", {})
    run.ok("b", "Check", "assert", {})
    run.play = "Install"
    run.failed("a", "Copy", {"msg": "disk full"})
    result = run.summary()
    assert result["outcome"] == "failed"
    assert [host["outcome"] for host in result["hosts"].values()] == ["failed", "not_run"]


def test_waiting_says_when_to_repeat():
    run = report()
    run.ok("a", "Look", "restart", {"wait_seconds": 900})
    run.failed("a", "Refuse", {"msg": "leader slot"}, "wait")
    host = run.summary()["hosts"]["a"]
    assert (host["outcome"], host["reason"], host["retry_after_seconds"]) == ("waiting", "wait", 900)


def test_the_module_knows_its_reason_better_than_the_task():
    run = report()
    run.failed("a", "Switch", {"msg": "votes elsewhere", "refusal": "not_safe"}, "wait")
    assert run.summary()["hosts"]["a"]["reason"] == "not_safe"


def test_a_loop_names_the_item_that_failed():
    run = report()
    items = [{"msg": "All assertions passed"}, {"failed": True, "msg": "Needs 256 GB"}]
    run.failed("a", "Check", {"msg": "One or more items failed", "results": items})
    assert run.summary()["hosts"]["a"]["message"] == "Needs 256 GB"


def test_no_host_is_a_failure():
    assert report().summary()["outcome"] == "failed"


def test_a_run_without_tasks_is_not_a_success():
    assert report().summary()["outcome"] != "ok"


def test_a_missed_moment_is_waiting():
    run = report()
    run.failed("a", "Restart", {"ready": False, "reason": "the next gap is in 9 min"})
    assert run.summary()["hosts"]["a"]["outcome"] == "waiting"
