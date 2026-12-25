from solana import RpcError
from status import describe, read

NODE = {"local_rpc": "local", "cluster_rpc": "cluster", "votes_for": "V"}
ANSWERS = {
    "getIdentity": {"identity": "Me"},
    "getHealth": "ok",
    "getVoteAccounts": {
        "current": [{"votePubkey": "V", "nodePubkey": "Me", "lastVote": 90}],
        "delinquent": [],
    },
    "getClusterNodes": [{"pubkey": "Me", "gossip": "1.1.1.1:1", "tpuQuic": "2.2.2.2:2"}],
}


def answer(url, method, params=None):
    return {"local": 95, "cluster": 100}[url] if method == "getSlot" else ANSWERS[method]


def test_describe():
    lines = describe(read(NODE, answer))
    assert "identity: Me (staked)" in lines
    assert "slot: 95, 5 behind the cluster" in lines
    assert "last vote: 90, 10 slots ago" in lines
    assert any("another host" in line for line in lines)


def test_an_old_vote_is_delinquent():
    late = {
        **ANSWERS,
        "getVoteAccounts": {
            "current": [],
            "delinquent": [{"votePubkey": "V", "nodePubkey": "Me", "lastVote": 1}],
        },
    }
    report = read(NODE, lambda url, method, params=None: 500 if method == "getSlot" else late[method])
    assert report["delinquent"] and "last vote: 1, 499 slots ago, delinquent" in describe(report)


def test_a_failed_read_is_shown():
    def broken(*_):
        raise RpcError("down")

    assert all("unknown (down)" in line for line in describe(read(NODE, broken)))
