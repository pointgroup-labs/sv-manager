"""Plan the change of a vote account, or with `changes` make it. Runs on the controller, never on a server."""

import json
import pathlib
import shlex
import subprocess

from ansible.plugins.action import ActionBase
from ansible.utils.display import Display
from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import RpcError
from ansible_collections.pointgroup.sv_manager.plugins.module_utils.vote_account import (
    Failed,
    Problem,
    apply,
    check_cli,
    check_settings,
    check_steps,
    command,
    plan,
    read_info,
    read_vote,
    settled,
    wanted,
)

display = Display()


def run(argv):
    try:
        # A Ledger waits until someone approves on the device.
        done = subprocess.run(
            argv, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600, check=False
        )
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, "no answer in 10 minutes"
    return done.returncode, done.stdout + done.stderr


def keygen(what, signer, refusal):
    code, output = run(["solana-keygen", what, signer])
    if code != 0:
        raise Problem(refusal, f"`solana-keygen {what} {signer}` failed: {output.strip()}")
    return output.strip()


def lines(changes, side):
    return "".join(f"{change[0]}: {json.dumps(change[side])}\n" for change in changes)


class ActionModule(ActionBase):
    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        result["changed"] = False
        try:
            result.update(self.vote_account(task_vars["inventory_hostname"], **self._task.args))
        except Problem as problem:
            result.update(failed=True, msg=f"Nothing changed: {problem}", refusal=problem.refusal)
        except Failed as failure:
            result.update(failed=True, msg=str(failure))
        except RpcError as error:
            result.update(failed=True, msg=f"The cluster's RPC did not answer: {error}")
        return result

    def vote_account(self, host, vote_account, identity, cluster_rpc, vote, info, withdrawer, changes=None):
        problems = check_settings(vote, info, withdrawer)
        if not pathlib.Path(identity).is_file():
            problems.append(f"{identity} is missing, the identity that the vote account follows")
        if problems:
            raise Problem("invalid_settings", "this configuration cannot run:\n- " + "\n- ".join(problems))
        check_cli(run)
        identity_key = keygen("pubkey", identity, "invalid_settings")
        bls = keygen("bls_pubkey", identity, "invalid_settings")

        def read():
            chain = read_vote(cluster_rpc, vote_account)
            want = wanted(vote, info, vote_account, identity_key, bls, chain)
            now = read_info(cluster_rpc, identity_key) if want["info"] else {}
            return chain, plan(chain, want, vote_account, now)

        chain, steps = read()
        signer = lambda: keygen("pubkey", withdrawer, "wrong_withdrawer")  # noqa: E731 a Ledger is asked only if needed
        check_steps(chain, steps, cluster_rpc, vote_account, withdrawer, signer)
        result = {
            "changes": [step["change"] for step in steps],
            "steps": [
                {
                    "text": step["text"],
                    "command": shlex.join(command(step, cluster_rpc, identity, withdrawer)),
                }
                for step in steps
            ],
        }
        if chain["withdrawer"] == identity_key:
            result["warnings"] = [
                f"The withdrawer of {vote_account} is the identity, so whoever controls a server with it "
                "can take the SOL. Give it to a key that stays offline with "
                "`solana vote-authorize-withdrawer-checked`."
            ]
        if changes is None:
            return result
        if json.dumps(result["changes"]) != json.dumps(changes):
            raise Problem(
                "plan_changed", "the vote account changed since the preview. Preview again with DRYRUN=1."
            )
        diff = {"before": lines(result["changes"], 1), "after": lines(result["changes"], 2)}
        result.update(changed=bool(steps), diff=diff)
        if self._task.check_mode or not steps:
            return result

        show = lambda text: display.display(f"{host}: {text}", stderr=True)  # noqa: E731
        apply(steps, cluster_rpc, identity, withdrawer, run, show)
        left = settled(lambda: read()[1])
        if left:
            texts = "; ".join(step["text"] for step in left)
            raise Failed(
                f"The cluster does not show: {texts}. `solana vote-account {vote_account}` tells more."
            )
        return result
