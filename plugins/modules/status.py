#!/usr/bin/python
"""Summarise one node: service, bundle, identity, sync, votes and TPU."""

import os

DOCUMENTATION = r"""
module: status
short_description: Summarise the state of a node
options:
  root: {description: sv-manager directory on the host., type: path, required: true}
  identity_link: {description: Symlink the validator boots from., type: path, required: true}
  vote_account: {description: Vote account address., type: str, required: true}
  local_rpc: {description: RPC of this validator., type: str, required: true}
  cluster_rpc: {description: RPC of the cluster., type: str, required: true}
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


def host_of(address):
    return (address or "").rpartition(":")[0]


def describe(node, call=rpc):
    """Return `label: value` lines. A failed read is shown, never guessed."""
    lines = []

    def show(label, read):
        try:
            lines.append(f"{label}: {read()}")
        except (RpcError, StopIteration, KeyError) as error:
            lines.append(f"{label}: unknown ({error or 'not in gossip'})")

    def identity():
        running = call(node["local_rpc"], "getIdentity")["identity"]
        state = vote_state(
            call(
                node["cluster_rpc"],
                "getVoteAccounts",
                [{"votePubkey": node["vote_account"], "keepUnstakedDelinquents": True}],
            ),
            node["vote_account"],
        )
        role = "staked" if state and state[0] == running else "unstaked"
        return f"{running} ({role})"

    def slots():
        local = call(node["local_rpc"], "getSlot")
        return f"{local}, {max(0, call(node['cluster_rpc'], 'getSlot') - local)} behind the cluster"

    def last_vote():
        state = vote_state(
            call(
                node["cluster_rpc"],
                "getVoteAccounts",
                [{"votePubkey": node["vote_account"], "keepUnstakedDelinquents": True}],
            ),
            node["vote_account"],
        )
        if state is None:
            return "vote account not found"
        return f"{state[1]}, {call(node['cluster_rpc'], 'getSlot') - state[1]} slots ago"

    def tpu():
        running = call(node["local_rpc"], "getIdentity")["identity"]
        peer = next(p for p in call(node["local_rpc"], "getClusterNodes") if p["pubkey"] == running)
        address = peer.get("tpuQuic")
        if host_of(address) == host_of(peer["gossip"]):
            return f"{address} (this host)"
        return f"{address} (another host: staked-node overrides here have no effect)"

    show("identity", identity)
    show("health", lambda: call(node["local_rpc"], "getHealth"))
    show("slot", slots)
    show("last vote", last_vote)
    show("tpu", tpu)
    return lines


def main():
    module = AnsibleModule(
        argument_spec={
            "root": {"type": "path", "required": True},
            "identity_link": {"type": "path", "required": True},
            "vote_account": {"type": "str", "required": True},
            "local_rpc": {"type": "str", "required": True},
            "cluster_rpc": {"type": "str", "required": True},
        },
        supports_check_mode=True,
    )
    node = module.params

    def link(path):
        return os.path.basename(os.readlink(path)) if os.path.islink(path) else "none"

    def unit(name):
        return module.run_command(["systemctl", "is-active", name])[1].strip()

    current, staged = link(f"{node['root']}/current"), link(f"{node['root']}/staged")
    lines = [
        f"validator: {unit('sv-validator.service')}",
        f"bundle: {current}"
        + ("" if staged == current else f" ({staged} is staged, apply it with `make restart`)"),
        f"after a restart: {link(node['identity_link'])}",
    ]
    if os.path.exists("/etc/systemd/system/sv-builder.service"):
        lines.append(f"builder sidecar: {unit('sv-builder.service')}")
    module.exit_json(changed=False, lines=lines + describe(node))


if __name__ == "__main__":
    main()
