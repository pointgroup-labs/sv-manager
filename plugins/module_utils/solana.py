"""Read a validator through its admin socket and JSON-RPC."""

import json
import os
import time
import urllib.request

MIN_SLOTS_SEEN = 10


class RpcError(Exception):
    """A call without a result. `refused` means that nothing listens on the port."""

    def __init__(self, message, code=None, refused=False):
        super().__init__(message)
        self.code, self.refused = code, refused


class Refused(Exception):
    """The operation is not provably safe."""


def rpc(url, method, params=None, timeout=15):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []})
    request = urllib.request.Request(url, body.encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            answer = json.load(response)
    except (OSError, ValueError) as error:
        refused = isinstance(getattr(error, "reason", error), ConnectionRefusedError)
        raise RpcError(f"{method}: {error}", refused=refused) from error
    if "result" not in answer:
        problem = answer.get("error") or {}
        raise RpcError(f"{method}: {problem.get('message', answer)}", code=problem.get("code"))
    return answer["result"]


def vote_state(accounts, vote_account):
    """Return `(node_pubkey, last_vote)` from a getVoteAccounts result, or None."""
    for account in accounts["current"] + accounts["delinquent"]:
        if account["votePubkey"] == vote_account:
            return account["nodePubkey"], account["lastVote"]
    return None


def _sample(call, url, vote_account):
    accounts = call(url, "getVoteAccounts", [{"votePubkey": vote_account, "keepUnstakedDelinquents": True}])
    state = vote_state(accounts, vote_account)
    if state is None:
        raise Refused(f"the cluster does not know vote account {vote_account}")
    return {"slot": call(url, "getSlot"), "node": state[0], "last_vote": state[1]}


def check_vote_is_idle(node, identity, call=rpc, sleep=time.sleep):
    """Raise Refused unless the cluster advances while the vote account stays silent."""
    cluster = node["cluster_rpc"]
    try:
        before = _sample(call, cluster, node["vote_account"])
        sleep(node["watch_seconds"])
        after = _sample(call, cluster, node["vote_account"])
    except RpcError as error:
        raise Refused(f"cannot prove that {identity} is idle: {error}") from error
    if after["node"] != identity:
        raise Refused(
            f"vote account {node['vote_account']} belongs to identity {after['node']}, not to {identity}"
        )
    if after["slot"] - before["slot"] < MIN_SLOTS_SEEN:
        raise Refused("the cluster is not advancing, so a silent vote account proves nothing")
    if after["last_vote"] != before["last_vote"]:
        raise Refused(
            f"{identity} is voting on another node right now "
            f"(last vote moved {before['last_vote']} -> {after['last_vote']})"
        )


def point_link(link, target):
    """Replace the symlink atomically. Returns whether it changed."""
    if os.path.islink(link) and os.readlink(link) == target:
        return False
    temporary = f"{link}.new"
    if os.path.lexists(temporary):
        os.unlink(temporary)
    os.symlink(target, temporary)
    os.replace(temporary, link)
    return True
