"""Read a validator through its admin socket and JSON-RPC."""

import json
import os
import time
import urllib.request

MIN_SLOTS_SEEN = 10
# A node votes at most for the leader window it is in and the next one.
VOTES_AHEAD = 8
IDENTITY_NOT_IN_SCHEDULE = -32022
NOT_IMPLEMENTED = 501


# Proxies from the environment only: macOS looks up its own in a way that kills a forked Ansible worker.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler(urllib.request.getproxies_environment()))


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
        with OPENER.open(request, timeout=timeout) as response:
            answer = json.load(response)
    except (OSError, ValueError) as error:
        refused = isinstance(getattr(error, "reason", error), ConnectionRefusedError)
        raise RpcError(f"{method}: {error}", getattr(error, "code", None), refused) from error
    if "result" not in answer:
        problem = answer.get("error") or {}
        raise RpcError(f"{method}: {problem.get('message', answer)}", code=problem.get("code"))
    return answer["result"]


def ask(node, method, params=None, call=rpc):
    """Ask the validator, or the cluster for a method that this client does not have."""
    try:
        return call(node["local_rpc"], method, params)
    except RpcError as error:
        if error.code != NOT_IMPLEMENTED:
            raise
        return call(node["cluster_rpc"], method, params)


def vote_state(accounts, vote_account):
    """Return `(node_pubkey, last_vote)` from a getVoteAccounts result, or None."""
    for account in accounts["current"] + accounts["delinquent"]:
        if account["votePubkey"] == vote_account:
            return account["nodePubkey"], account["lastVote"]
    return None


def _only(vote_account):
    return [{"votePubkey": vote_account, "keepUnstakedDelinquents": True}]


def read_vote(url, vote_account, call=rpc):
    """Return `(node_pubkey, last_vote)` of a vote account, or None."""
    return vote_state(call(url, "getVoteAccounts", _only(vote_account)), vote_account)


def own_vote(node, call=rpc):
    """Return the same for the vote account of the running validator, as that validator sees it."""
    return vote_state(ask(node, "getVoteAccounts", _only(node["votes_for"]), call), node["votes_for"])


def is_voter(node, running, call=rpc):
    """Say whether the identity `running` votes for the vote account, whatever the inventory calls it."""
    state = own_vote(node, call)
    return running == node["staked_pubkey"] or bool(state and state[0] == running)


def votes_anywhere(node, identity, call=rpc):
    """Say whether the cluster knows any vote account of `identity`."""
    accounts = call(node["cluster_rpc"], "getVoteAccounts", [{"keepUnstakedDelinquents": True}])
    return any(a["nodePubkey"] == identity for a in accounts["current"] + accounts["delinquent"])


def _sample(call, url, vote_account):
    state = read_vote(url, vote_account, call)
    if state is None:
        raise Refused(f"the cluster does not know vote account {vote_account}")
    return {
        "slot": call(url, "getSlot", [{"commitment": "processed"}]),
        "node": state[0],
        "last_vote": state[1],
    }


def check_vote_is_idle(node, identity, call=rpc, sleep=time.sleep):
    """Raise Refused unless the cluster advances while the vote account stays silent.

    Returns the slot at the start.
    """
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
            f"{identity} is voting right now (last vote moved {before['last_vote']} -> {after['last_vote']})"
        )
    return before["slot"]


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


def next_gap(slot, last, leader_slots, need):
    """Return `(slots until a gap of `need` slots starts, largest gap)`; the first is None without one."""
    start, largest = slot, 0
    for leader in [*sorted(s for s in leader_slots if s >= slot), last + 1]:
        largest = max(largest, leader - start)
        if leader - start >= need:
            return start - slot, largest
        start = leader + 1
    return None, largest


def duration(seconds):
    return f"{seconds} s" if seconds < 120 else f"{seconds // 60} min"


def leader_gap(node, identity, call=rpc):
    """Say whether `identity` leads no slot soon: `(ready, reason, seconds until then)`."""
    local = node["local_rpc"]
    epoch = call(local, "getEpochInfo")
    first = epoch["absoluteSlot"] - epoch["slotIndex"]
    try:
        schedule = call(local, "getLeaderSchedule", [first, {"identity": identity}])
    except RpcError as error:
        if error.code != IDENTITY_NOT_IN_SCHEDULE:
            raise
        schedule = {}
    if schedule is None:
        raise RpcError("getLeaderSchedule: no schedule for this epoch")
    mine = schedule.get(identity, [])
    last = epoch["slotsInEpoch"] - 1
    wait, largest = next_gap(epoch["slotIndex"], last, mine, node["idle_slots"])
    if wait != 0:
        sample = ask(node, "getRecentPerformanceSamples", [1], call)[0]
        slot_seconds = sample["samplePeriodSecs"] / max(1, sample["numSlots"])
        slots = wait if wait is not None else last + 1 - epoch["slotIndex"]
        seconds = int(slots * slot_seconds)
        reason = (
            f"the next gap of {node['idle_slots']} slots without a leader slot starts in {duration(seconds)}"
            if wait is not None
            else f"no gap of {node['idle_slots']} slots is left in this epoch, the largest is {largest}; "
            f"the next epoch starts in {duration(seconds)}"
        )
        return False, reason, seconds
    return True, "no leader slot is near", 0


def moment(node, identity, call=rpc):
    """Say whether the voting validator `identity` can stop now: `(ready, reason, seconds until it may)`."""
    local = node["local_rpc"]
    ready, reason, seconds = leader_gap(node, identity, call)
    if not ready:
        return ready, reason, seconds
    try:
        call(local, "getHealth")
    except RpcError as error:
        return False, f"the validator is not healthy: {error}", 0
    accounts = ask(node, "getVoteAccounts", call=call)
    current, delinquent = (sum(a["activatedStake"] for a in accounts[k]) for k in ("current", "delinquent"))
    percent = 100 * delinquent / max(1, current + delinquent)
    if percent > node["max_delinquent"]:
        return False, f"{percent:.1f} % of the cluster's stake is delinquent", 0
    return ready, reason, seconds
