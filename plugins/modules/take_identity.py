#!/usr/bin/python
"""Start voting on this host with the votes that the previous host has cast."""

import base64
import os
import signal
import time

DOCUMENTATION = r"""
module: take_identity
short_description: Switch a validator to its staked identity after another one has given it away
options:
  identity: {description: Identity to take., type: str, required: true}
  votes: {description: Vote history of the other host. Empty keeps this host's., type: str, default: ""}
  watch_seconds: {description: How long to wait for the first vote., type: int, default: 60}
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
        read_vote,
        rpc,
    )
except ImportError:  # unit tests import the file directly
    from solana import VOTES_AHEAD, RpcError, read_vote, rpc


def store(path, content):
    """Write the file and prove it, because the client may take a damaged one for an empty one."""
    with open(f"{path}.new", "wb") as file:
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    os.replace(f"{path}.new", path)
    with open(path, "rb") as file:
        return file.read() == content


def votes_itself(node, deadline, call=rpc, sleep=time.sleep):
    """Wait for a vote on a slot that the previous voter cannot have voted on."""
    first = None
    while time.time() < deadline:
        try:
            if first is None:
                first = call(node["local_rpc"], "getSlot", [{"commitment": "processed"}]) + VOTES_AHEAD
            state = read_vote(node["local_rpc"], node["votes_for"], call)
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
            "votes": {"type": "str", "default": ""},
            "watch_seconds": {"type": "int", "default": 60},
        }
    )
    identity, votes, validator = module.params["identity"], module.params["votes"], validator_of(module)
    if validator.process is None or pubkey(validator.staked) != identity:
        module.fail_json(msg=f"No validator with the key of {identity} runs here.", took=False)
    node = as_running({}, validator.process)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # finish even if the SSH connection drops
    history = validator.history(identity)
    try:
        if votes and not store(history, base64.b64decode(votes)):
            module.fail_json(msg=f"{history} was not written correctly.", took=False)
    except OSError as error:
        module.fail_json(msg=f"The vote history could not be written: {error}", took=False)
    try:
        problem = validator.switch(validator.staked)
        if problem:
            took = validator.identity() == identity
            if votes and not took:
                os.unlink(history)  # it gets outdated as soon as the other host votes again
            module.fail_json(msg=f"The validator did not take the identity: {problem}", took=took)
    except Unknown as error:
        module.fail_json(msg=f"The validator may or may not have taken the identity: {error}")
    taken_at = time.time()
    voting = votes_itself(node, taken_at + module.params["watch_seconds"])
    module.exit_json(changed=True, taken_at=taken_at, voting=voting)


if __name__ == "__main__":
    main()
