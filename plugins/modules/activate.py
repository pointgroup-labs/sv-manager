#!/usr/bin/python
"""Switch a running validator to its staked identity, if nobody else votes with it."""

import json
import os
import time

DOCUMENTATION = r"""
module: activate
short_description: Switch a running validator to its staked identity
description:
  - Refuses unless every check proves that no other node votes with the identity.
options:
  validator: {description: Path of the agave-validator binary., type: path, required: true}
  ledger: {description: Ledger directory., type: path, required: true}
  staked_keypair: {description: Staked identity keypair on the host., type: path, required: true}
  staked_pubkey: {description: Public key of that keypair., type: str, required: true}
  unstaked_pubkey: {description: Identity the validator starts with., type: str, required: true}
  vote_account: {description: Vote account address., type: str, required: true}
  identity_link: {description: Symlink the validator boots from., type: path, required: true}
  resume_staked: {description: Keep the staked identity after a restart., type: bool, default: true}
  local_rpc: {description: RPC of this validator., type: str, required: true}
  cluster_rpc: {description: Independent RPC of the cluster., type: str, required: true}
  watch_seconds: {description: How long to watch the vote account., type: int, default: 20}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import (
        RpcError,
        rpc,
        vote_state,
    )
except ImportError:  # unit tests import the file directly
    from solana import RpcError, rpc, vote_state

MIN_SLOTS_SEEN = 10


class Refused(Exception):
    pass


def check_nobody_votes(node, call=rpc, sleep=time.sleep):
    """Raise Refused unless the identity is provably idle. Unknown counts as busy."""
    cluster, identity = node["cluster_rpc"], node["staked_pubkey"]
    try:
        if call(node["local_rpc"], "getHealth") != "ok":
            raise Refused("this validator has not caught up")
        # Reads both, so a stale or foreign cluster RPC cannot vouch for the wrong network.
        if call(cluster, "getGenesisHash") != call(node["local_rpc"], "getGenesisHash"):
            raise Refused(f"{cluster} serves another cluster than this validator")

        before = _sample(call, cluster, node["vote_account"])
        sleep(node["watch_seconds"])
        after = _sample(call, cluster, node["vote_account"])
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
        for peer in call(cluster, "getClusterNodes"):
            if peer["pubkey"] == identity:
                raise Refused(
                    f"gossip shows {identity} running at {peer.get('gossip')}; stop that "
                    "node or switch it to an unstaked identity, then retry in a minute"
                )
    except RpcError as error:
        raise Refused(f"cannot prove that {identity} is idle: {error}") from error


def _sample(call, url, vote_account):
    accounts = call(url, "getVoteAccounts", [{"votePubkey": vote_account, "keepUnstakedDelinquents": True}])
    state = vote_state(accounts, vote_account)
    if state is None:
        raise Refused(f"the cluster does not know vote account {vote_account}")
    return {"slot": call(url, "getSlot"), "node": state[0], "last_vote": state[1]}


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


def main():
    module = AnsibleModule(
        argument_spec={
            "validator": {"type": "path", "required": True},
            "ledger": {"type": "path", "required": True},
            "staked_keypair": {"type": "path", "required": True, "no_log": False},
            "staked_pubkey": {"type": "str", "required": True},
            "unstaked_pubkey": {"type": "str", "required": True},
            "vote_account": {"type": "str", "required": True},
            "identity_link": {"type": "path", "required": True},
            "resume_staked": {"type": "bool", "default": True},
            "local_rpc": {"type": "str", "required": True},
            "cluster_rpc": {"type": "str", "required": True},
            "watch_seconds": {"type": "int", "default": 20},
        },
        supports_check_mode=True,
    )
    node = module.params

    def validator(*arguments):
        return module.run_command([node["validator"], "--ledger", node["ledger"], *arguments])

    def running_identity():
        code, output, error = validator("contact-info", "--output", "json")
        if code != 0:
            module.fail_json(msg=f"cannot read the running identity: {error.strip() or output.strip()}")
        return json.loads(output)["id"]

    identity = running_identity()
    already_active = identity == node["staked_pubkey"]
    if not already_active:
        if identity != node["unstaked_pubkey"]:
            module.fail_json(msg=f"the validator runs an identity sv-manager does not know: {identity}")
        try:
            check_nobody_votes(node)
        except Refused as refusal:
            module.fail_json(msg=f"Refused, nothing changed: {refusal}")
        if module.check_mode:
            module.exit_json(changed=True, identity=identity)
        code, output, error = validator("set-identity", node["staked_keypair"])
        now = running_identity()
        if code != 0 or now != node["staked_pubkey"]:
            module.fail_json(
                msg=f"set-identity failed, the validator now runs {now}: {error.strip() or output.strip()}"
            )

    link_changed = False
    if node["resume_staked"] and not module.check_mode:
        link_changed = point_link(node["identity_link"], node["staked_keypair"])
    module.exit_json(changed=not already_active or link_changed, identity=node["staked_pubkey"])


if __name__ == "__main__":
    main()
