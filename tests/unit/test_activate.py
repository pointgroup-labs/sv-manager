import os

import pytest

from activate import Refused, check_nobody_votes, point_link
from solana import RpcError

NODE = {
    "cluster_rpc": "cluster",
    "local_rpc": "local",
    "staked_pubkey": "Staked",
    "vote_account": "Vote",
    "watch_seconds": 20,
}


class Cluster:
    """Answers RPC calls; lists are consumed one item per call."""

    def __init__(self, **changes):
        self.slots = changes.get("slots", [1000, 1070])
        self.votes = changes.get("votes", [500, 500])
        self.owner = changes.get("owner", "Staked")
        self.peers = changes.get("peers", [{"pubkey": "Other", "gossip": "1.1.1.1:1"}])
        self.health = changes.get("health", "ok")
        self.genesis = {"local": "G", "cluster": changes.get("genesis", "G")}
        self.known = changes.get("known", True)
        self.broken = changes.get("broken")

    def __call__(self, url, method, params=None):
        if method == self.broken:
            raise RpcError(f"{method}: timed out")
        if method == "getVoteAccounts":
            account = {"votePubkey": "Vote", "nodePubkey": self.owner, "lastVote": self.votes.pop(0)}
            return {"current": [], "delinquent": [account] if self.known else []}
        return {
            "getHealth": lambda: self.health,
            "getGenesisHash": lambda: self.genesis[url],
            "getSlot": lambda: self.slots.pop(0),
            "getClusterNodes": lambda: self.peers,
        }[method]()


def check(**changes):
    check_nobody_votes(NODE, call=Cluster(**changes), sleep=lambda _: None)


def test_idle_identity_is_allowed():
    check()


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"votes": [500, 540]}, "is voting on another node"),
        ({"peers": [{"pubkey": "Staked", "gossip": "2.2.2.2:8001"}]}, "2.2.2.2:8001"),
        ({"slots": [1000, 1003]}, "not advancing"),
        ({"owner": "Someone"}, "belongs to identity Someone"),
        ({"known": False}, "does not know vote account"),
        ({"genesis": "X"}, "another cluster"),
        ({"health": "behind"}, "not caught up"),
    ],
)
def test_anything_suspicious_is_refused(changes, reason):
    with pytest.raises(Refused, match=reason):
        check(**changes)


@pytest.mark.parametrize(
    "method", ["getHealth", "getGenesisHash", "getVoteAccounts", "getSlot", "getClusterNodes"]
)
def test_a_failed_check_is_a_refusal(method):
    with pytest.raises(Refused, match="cannot prove"):
        check(broken=method)


def test_link_is_replaced_once(tmp_path):
    link = tmp_path / "identity.json"
    os.symlink("/unstaked.json", link)
    assert point_link(str(link), "/staked.json") is True
    assert os.readlink(link) == "/staked.json"
    assert point_link(str(link), "/staked.json") is False
