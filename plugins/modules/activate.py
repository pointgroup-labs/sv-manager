#!/usr/bin/python
"""Switch a running validator to its staked identity, if nobody else votes with it."""

import os
import time

DOCUMENTATION = r"""
module: activate
short_description: Switch a running validator to its staked identity
description:
  - Refuses unless every check proves that no other node votes with the identity.
options:
  staked_keypair: {description: Staked identity keypair on the host., type: path, required: true}
  unstaked_keypair: {description: Unstaked identity keypair on the host., type: path, required: true}
  staked_pubkey: {description: Public key of the staked keypair., type: str, required: true}
  unstaked_pubkey: {description: Public key of the unstaked keypair., type: str, required: true}
  vote_account: {description: Vote account address., type: str, required: true}
  identity_link: {description: Symlink the validator boots from., type: path, required: true}
  moved_from: {description: Gossip address of a stopped node that gossip still shows., type: str, default: ""}
  resume_staked: {description: Keep the staked identity after a restart., type: bool, default: true}
  local_rpc: {description: RPC of this validator., type: str, required: true}
  cluster_rpc: {description: Independent RPC of the cluster., type: str, required: true}
  watch_seconds: {description: How long to watch the vote account., type: int, default: 20}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.identity import Unknown, validator_of
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import as_running
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import (
        VOTES_AHEAD,
        Refused,
        RpcError,
        check_vote_is_idle,
        point_link,
        rpc,
    )
except ImportError:  # unit tests import the file directly
    from identity import Unknown, validator_of

    from service import as_running
    from solana import VOTES_AHEAD, Refused, RpcError, check_vote_is_idle, point_link, rpc


# The other host of a hotswap waits a minute for the votes, and its `set-identity` may take 20 s more.
TAKEOVER_SECONDS = 90


def takeover_ends_in(ledger, now):
    """Return for how many seconds the host that got the votes of this one may still start to vote."""
    try:
        with open(f"{ledger}/.sv-manager-hotswap") as file:
            passed = now - float(file.read())
    except (OSError, ValueError):
        return 0
    return round(TAKEOVER_SECONDS - passed) if 0 <= passed < TAKEOVER_SECONDS else 0


def check_nobody_votes(node, call=rpc, sleep=time.sleep):
    """Raise Refused unless the identity is provably idle. Unknown counts as busy."""
    cluster, identity = node["cluster_rpc"], node["staked_pubkey"]
    try:
        if call(node["local_rpc"], "getHealth") != "ok":
            raise Refused("this validator has not caught up")
        # Reads both, so a stale or foreign cluster RPC cannot vouch for the wrong network.
        if call(cluster, "getGenesisHash") != call(node["local_rpc"], "getGenesisHash"):
            raise Refused(f"{cluster} serves another cluster than this validator")

        seen = check_vote_is_idle(node, identity, call, sleep)
        # Its votes may be on the other node only. They bind nobody once those slots are finalized.
        if call(node["local_rpc"], "getSlot", [{"commitment": "finalized"}]) < seen + VOTES_AHEAD:
            raise Refused("the slots it last voted on are not finalized yet, try again later")
        # Gossip keeps a staked node for about an epoch after it stopped, also this host's own past.
        peers = call(node["local_rpc"], "getClusterNodes")
        here = {peer.get("gossip") for peer in peers if peer["pubkey"] == node["unstaked_pubkey"]}
        for peer in call(cluster, "getClusterNodes"):
            address = peer.get("gossip")
            if peer["pubkey"] == identity and address not in here | {node["moved_from"]}:
                raise Refused(
                    f"gossip shows {identity} at {address}. Stop the validator there and disable its "
                    "service, or a reboot makes both vote. Gossip forgets a stopped node only after about "
                    "an epoch; if you are sure that it is off, repeat with "
                    f"ARGS='-e sv_moved_from={address}'"
                )
    except RpcError as error:
        raise Refused(f"cannot prove that {identity} is idle: {error}") from error


def main():
    module = AnsibleModule(
        argument_spec={
            "staked_keypair": {"type": "path", "required": True, "no_log": False},
            "unstaked_keypair": {"type": "path", "required": True, "no_log": False},
            "staked_pubkey": {"type": "str", "required": True},
            "unstaked_pubkey": {"type": "str", "required": True},
            "vote_account": {"type": "str", "required": True},
            "identity_link": {"type": "path", "required": True},
            "moved_from": {"type": "str", "default": ""},
            "resume_staked": {"type": "bool", "default": True},
            "local_rpc": {"type": "str", "required": True},
            "cluster_rpc": {"type": "str", "required": True},
            "watch_seconds": {"type": "int", "default": 20},
        },
        supports_check_mode=True,
    )
    validator = validator_of(module)
    if validator.process is None:
        module.fail_json(msg="The validator does not run.")
    node = as_running(module.params, validator.process)

    if node["votes_for"] != node["vote_account"]:
        module.fail_json(
            msg=f"Nothing changed: the validator runs with vote account {node['votes_for']}, "
            f"the inventory names {node['vote_account']}. Run `make restart` first.",
            refusal="restart_first",
        )

    try:
        identity = validator.identity()
    except Unknown as error:
        module.fail_json(msg=f"Cannot read the running identity: {error}")
    already_active = identity == node["staked_pubkey"]
    if not already_active:
        if identity != node["unstaked_pubkey"]:
            module.fail_json(
                msg=f"Nothing changed: the validator runs {identity}, which is neither the staked nor the "
                "unstaked identity of this host. Run `make restart` to boot from the configured one, "
                "then repeat.",
                refusal="restart_first",
            )
        wait = takeover_ends_in(validator.ledger, time.time())
        if wait:
            module.fail_json(
                msg="Nothing changed: a hotswap has just taken the identity from here, and the other host "
                f"may still start to vote. Repeat in {wait} s.",
                refusal="wait",
            )
        try:
            check_nobody_votes(node)
        except Refused as refusal:
            module.fail_json(msg=f"Refused, nothing changed: {refusal}", refusal="not_safe")
        if module.check_mode:
            module.exit_json(changed=True, identity=identity)
        try:
            problem = validator.start_voting(node["staked_keypair"])
        except Unknown as error:
            module.fail_json(msg=f"The validator may or may not vote now, see `make status`: {error}")
        if problem:
            module.fail_json(msg=f"The identity was not switched: {problem}")

    link = node["identity_link"]
    boot = node["staked_keypair" if node["resume_staked"] else "unstaked_keypair"]
    if module.check_mode:
        link_changed = not (os.path.islink(link) and os.readlink(link) == boot)
    else:
        link_changed = point_link(link, boot)
    module.exit_json(changed=not already_active or link_changed, identity=node["staked_pubkey"])


if __name__ == "__main__":
    main()
