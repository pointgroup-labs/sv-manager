"""Print one JSON object about the whole run on stdout, and progress on stderr."""

import json
import sys

from ansible import context
from ansible.plugins.callback import CallbackBase

DOCUMENTATION = r"""
name: report
type: stdout
short_description: One JSON object per run, for programs and AI agents
description:
  - C(make <command> OUTPUT=json) selects it. docs/agents.md describes the fields.
author: Point Group Labs (@pointgroup-labs)
"""

GUARD = "Guard"  # the play in playbooks/confirm.yml, which changes nothing
WORST_FIRST = ("failed", "unreachable", "refused", "waiting", "not_run", "ok")


def message_of(result):
    """Return why a task failed; a loop hides it in its items."""
    failed = [item for item in result.get("results", []) if isinstance(item, dict) and item.get("failed")]
    if failed:
        return "\n".join(message_of(item) for item in failed)
    hidden = "the output is hidden, because it could show a secret" if "censored" in result else None
    message = result.get("msg") or result.get("reason") or hidden or "failed without a message"
    if isinstance(message, list):
        message = "\n".join(map(str, message))
    detail = str(result.get("stderr") or "").strip()
    return f"{message}\n{detail[-2000:]}" if detail and detail not in str(message) else str(message)


class Report:
    """Collects what happened. Knows nothing about Ansible's objects."""

    def __init__(self, command, dry_run):
        self.command, self.dry_run = command, dry_run
        self.play, self.confirm, self.hosts, self.worked = None, None, {}, set()

    def host(self, name):
        if self.play != GUARD:
            self.worked.add(name)
        return self.hosts.setdefault(name, {"outcome": "ok", "changes": [], "messages": []})

    def ok(self, name, task, action, result, diff=""):
        host = self.host(name)
        facts = result.get("ansible_facts") or {}
        self.confirm = facts.get("sv_code", self.confirm)
        if "report" in result:
            host["report"] = result["report"]
        if "wait_seconds" in result:
            host["retry_after_seconds"] = max(60, result["wait_seconds"])
        if action == "debug" and "msg" in result:
            message = result["msg"]
            message = "\n".join(message) if isinstance(message, list) else str(message)
            if task == "Next step":
                host["next"] = message
            elif message:
                host["messages"].append(message)
        if result.get("changed"):
            host["changes"].append({"task": task, **({"diff": diff} if diff else {})})

    def failed(self, name, task, result, reason=None):
        reason = result.get("refusal") or reason
        if result.get("ready") is False:  # it used up its attempts
            reason = "wait"
        outcome = {None: "failed", "wait": "waiting"}.get(reason, "refused")
        host = self.host(name)
        host.update(outcome=outcome, task=task, message=message_of(result))
        if outcome == "waiting":
            host.setdefault("retry_after_seconds", 60)
        if reason:
            host["reason"] = reason

    def unreachable(self, name, result):
        self.host(name).update(outcome="unreachable", message=message_of(result))

    def summary(self):
        outcomes = {host["outcome"] for host in self.hosts.values()}
        if outcomes - {"ok"}:
            for name, host in self.hosts.items():
                if host["outcome"] == "ok" and self.play and name not in self.worked:
                    host["outcome"] = "not_run"
        for host in self.hosts.values():
            if host["outcome"] != "waiting":
                host.pop("retry_after_seconds", None)
        # Nothing matched NODE, or the run ended before the first task.
        outcome = min(outcomes, key=WORST_FIRST.index) if outcomes else "failed"
        if outcome == "ok" and not self.worked:
            outcome = "not_run"  # such as with --tags
        result = {"schema": 1, "command": self.command, "dry_run": self.dry_run, "outcome": outcome}
        if self.dry_run and outcome == "ok" and self.confirm:
            result["confirm"] = self.confirm
        return {**result, "hosts": self.hosts}


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "stdout"
    CALLBACK_NAME = "pointgroup.sv_manager.report"

    # The names with an underscore work in ansible-core 2.18 as well.
    def __init__(self):
        super().__init__()
        # Modules such as `pause` print to stdout themselves, which would break the JSON.
        self._stdout, sys.stdout = sys.stdout, sys.stderr
        playbook = context.CLIARGS.get("args", ("",))[0]
        command = playbook.rpartition(".")[2].replace("_", "-")
        self.report = Report(command, bool(context.CLIARGS.get("check")))

    def _say(self, text):
        print(text, file=sys.stderr, flush=True)

    def v2_playbook_on_play_start(self, play):
        self.report.play = play.get_name()

    def v2_playbook_on_task_start(self, task, is_conditional):
        self._say(task.get_name())

    def v2_playbook_on_handler_task_start(self, task):
        self._say(task.get_name())

    def v2_runner_retry(self, result):
        self._say(f"  {result._host.get_name()}: not yet, attempt {result._result.get('attempts')}")

    def v2_runner_on_ok(self, result):
        data, task = result._result, result._task
        items = [item for item in data.get("results", [data]) if isinstance(item, dict)]
        diff = "".join(self._get_diff(item["diff"]) for item in items if item.get("diff"))
        action = task.action.rpartition(".")[2]
        self.report.ok(result._host.get_name(), task.name, action, data, diff)

    def v2_runner_on_failed(self, result, ignore_errors=False):
        if not ignore_errors:
            task = result._task
            reason = (task.vars or {}).get("sv_refusal")
            if task.action.endswith("validate_argument_spec"):
                reason = "invalid_settings"
            self.report.failed(result._host.get_name(), task.name, result._result, reason)

    def v2_runner_on_unreachable(self, result):
        if not result._task.ignore_unreachable:
            self.report.unreachable(result._host.get_name(), result._result)

    def v2_playbook_on_stats(self, stats):
        print(json.dumps(self.report.summary(), indent=2, default=str), file=self._stdout, flush=True)
