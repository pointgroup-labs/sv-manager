from take_identity import votes_itself

from solana import RpcError

NODE = {"local_rpc": "local", "votes_for": "Vote"}


def watch(votes, slot=1000):
    votes = iter(votes)

    def call(url, method, params):
        if method == "getSlot":
            return slot
        vote = next(votes)
        if vote is None:
            raise RpcError("busy")
        return {"current": [{"votePubkey": "Vote", "nodePubkey": "S", "lastVote": vote}], "delinquent": []}

    try:
        return votes_itself(NODE, float("inf"), call, lambda _: None)
    except StopIteration:
        return False


def test_only_a_vote_that_the_previous_host_cannot_have_cast_counts():
    assert watch([990, 1001, 1008]) is False
    assert watch([990, 1008, 1009]) is True


def test_a_failed_read_proves_nothing():
    assert watch([None, 1000]) is False
    assert watch([None, 1020]) is True
