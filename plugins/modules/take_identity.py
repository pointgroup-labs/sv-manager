"""Start voting on this host with the votes that the previous host has cast."""

import fcntl
import glob
import os
import signal
import time

DOCUMENTATION = r"""
module: take_identity
short_description: Switch a validator to its staked identity after another one has given it away
description:
  - With C(inbox) it creates this pipe, waits there for the votes of the other host, and switches at once.
    Everything slow happens before the other host stops to vote.
options:
  identity: {description: Identity to take., type: str, required: true}
  inbox: {description: Pipe for the vote history. Empty goes on with this host's., type: str, default: ""}
  wait_seconds: {description: How long to wait for the vote history., type: int, default: 60}
  watch_seconds: {description: How long to wait for the first vote., type: int, default: 60}
  cluster_rpc: {description: RPC of the cluster., type: str, required: true}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import pubkey
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.identity import Unknown, validator_of
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import as_running
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import (
        VOTES_AHEAD,
        RpcError,
        own_vote,
        rpc,
    )
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.votes import NoVotes, receive
except ImportError:  # unit tests import the file directly
    from solana import VOTES_AHEAD, RpcError, own_vote, rpc


def store(path, content):
    """Write the file and prove it, because the client may take a damaged one for an empty one."""
    with open(f"{path}.new", "wb") as file:
        file.write(content)
    os.replace(f"{path}.new", path)
    with open(path, "rb") as file:
        return file.read() == content


def wait_for_votes(ledger, inbox, deadline):
    """Return the votes from the pipe `inbox`, which exists only while this waits."""
    with open(f"{ledger}/.sv-manager-hotswap", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise NoVotes("another hotswap runs") from error
        for stale in glob.glob(f"{glob.escape(ledger)}/.sv-manager-votes-*"):
            os.unlink(stale)
        os.mkfifo(inbox, 0o600)
        try:
            return receive(inbox, deadline)
        finally:
            os.unlink(inbox)


def votes_itself(node, deadline, call=rpc, sleep=time.sleep):
    """Wait for a vote on a slot that the previous voter cannot have voted on."""
    first = None
    while time.time() < deadline:
        try:
            if first is None:
                first = call(node["local_rpc"], "getSlot", [{"commitment": "processed"}]) + VOTES_AHEAD
            state = own_vote(node, call)
            if state and state[1] > first:
                return True
        except RpcError:
            pass  # still unknown, so ask again
        sleep(1)
    return False


def main():
    module = AnsibleModule(
        argument_spec={
            "identity": {"type": "str", "required": True},
            "inbox": {"type": "str", "default": ""},
            "wait_seconds": {"type": "int", "default": 60},
            "watch_seconds": {"type": "int", "default": 60},
            "cluster_rpc": {"type": "str", "required": True},
        }
    )
    deadline = time.time() + module.params["wait_seconds"]
    identity, inbox, validator = module.params["identity"], module.params["inbox"], validator_of(module)
    if validator.process is None or pubkey(validator.staked) != identity:
        module.fail_json(msg=f"No validator with the key of {identity} runs here.", took=False)
    node = as_running({"cluster_rpc": module.params["cluster_rpc"]}, validator.process)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # finish even if the SSH connection drops
    history, votes = validator.history(identity), None
    try:
        if inbox:
            votes = wait_for_votes(validator.ledger, inbox, deadline)
            if not store(history, votes):
                raise NoVotes(f"{history} was not written correctly")
            if time.time() > deadline:  # this process was frozen, and the operator may have gone on
                raise NoVotes("the votes came too late")
    except (NoVotes, OSError) as error:
        if votes:
            os.unlink(history)
        module.fail_json(msg=f"It did not take the identity: {error}.", took=False)
    try:
        problem = validator.go_on(validator.staked)
        if problem:
            took = validator.identity() == identity
            if votes and not took:
                os.unlink(history)  # it gets outdated as soon as the other host votes again
            module.fail_json(msg=f"The validator did not take the identity: {problem}", took=took)
    except Unknown as error:
        module.fail_json(msg=f"The validator may or may not have taken the identity: {error}")
    taken_at = validator.switched_at
    voting = votes_itself(node, time.time() + module.params["watch_seconds"])
    module.exit_json(changed=True, taken_at=taken_at, voting=voting)


if __name__ == "__main__":
    main()
