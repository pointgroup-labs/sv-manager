"""Read a validator through its admin socket and JSON-RPC."""

import json
import urllib.request


class RpcError(Exception):
    pass


def rpc(url, method, params=None, timeout=15):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []})
    request = urllib.request.Request(url, body.encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            answer = json.load(response)
    except (OSError, ValueError) as error:
        raise RpcError(f"{method}: {error}") from error
    if "result" not in answer:
        raise RpcError(f"{method}: {answer.get('error', answer)}")
    return answer["result"]


def vote_state(accounts, vote_account):
    """Return `(node_pubkey, last_vote)` from a getVoteAccounts result, or None."""
    for account in accounts["current"] + accounts["delinquent"]:
        if account["votePubkey"] == vote_account:
            return account["nodePubkey"], account["lastVote"]
    return None
