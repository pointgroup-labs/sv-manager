import os

import pytest

from activate import check_nobody_votes, takeover_ends_in
from solana import Refused, RpcError, point_link

FINALIZED = [{"commitment": "finalized"}]
NODE = {
    "cluster_rpc": "cluster",
    "local_rpc": "local",
    "staked_pubkey": "Staked",
    "unstaked_pubkey": "Unstaked",
    "moved_from": "",
    "vote_account": "Vote",
    "watch_seconds": 20,
}


class Cluster:
    """Answers RPC calls; lists are consumed one item per call."""

    def __init__(self, **changes):
        self.slots = changes.get("slots", [1000, 1070])
        self.votes = changes.get("votes", [500, 500])
        self.finalized = changes.get("finalized", 1040)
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
            "getSlot": lambda: self.finalized if params == FINALIZED else self.slots.pop(0),
            "getClusterNodes": lambda: self.peers,
        }[method]()


def check(**changes):
    check_nobody_votes(NODE, call=Cluster(**changes), sleep=lambda _: None)


def test_idle_identity_is_allowed():
    check()


def test_a_stale_gossip_entry_can_be_overruled():
    peers = [{"pubkey": "Staked", "gossip": "2.2.2.2:8001"}]
    check_nobody_votes({**NODE, "moved_from": "2.2.2.2:8001"}, Cluster(peers=peers), lambda _: None)
    with pytest.raises(Refused, match="busy|voting"):
        cluster = Cluster(peers=peers, votes=[1, 2])
        check_nobody_votes({**NODE, "moved_from": "2.2.2.2:8001"}, cluster, lambda _: None)


def test_the_past_of_this_host_is_no_other_node():
    here = "3.3.3.3:8001"
    check(peers=[{"pubkey": "Staked", "gossip": here}, {"pubkey": "Unstaked", "gossip": here}])


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"votes": [500, 540]}, "is voting right now"),
        ({"peers": [{"pubkey": "Staked", "gossip": "2.2.2.2:8001"}]}, "2.2.2.2:8001"),
        ({"slots": [1000, 1003]}, "not advancing"),
        ({"owner": "Someone"}, "belongs to identity Someone"),
        ({"known": False}, "does not know vote account"),
        ({"genesis": "X"}, "another cluster"),
        ({"health": "behind"}, "not caught up"),
        ({"finalized": 1007}, "not finalized yet"),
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


@pytest.mark.parametrize(
    ("content", "seconds"), [("1000.0", 60), ("940.0", 0), ("1031.0", 0), ("", 0), (None, 0)]
)
def test_after_a_hotswap_the_other_host_may_still_start(tmp_path, content, seconds):
    if content is not None:
        (tmp_path / ".sv-manager-hotswap").write_text(content)
    assert takeover_ends_in(tmp_path, 1030.0) == seconds
