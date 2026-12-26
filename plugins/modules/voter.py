#!/usr/bin/python
"""Describe the running validator of a host for `make hotswap`."""

import os
import pathlib

DOCUMENTATION = r"""
module: voter
short_description: Describe the running validator of a host
options:
  identity_link: {description: Symlink the validator boots from., type: path, required: true}
  leader: {description: Identity whose leader slots have to be far away., type: str, default: ""}
  idle_slots: {description: Slots without a leader slot that a switch needs., type: int, default: 300}
  cluster_rpc: {description: RPC of the cluster., type: str, required: true}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import pubkey
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.identity import Unknown, validator_of
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import (
        as_running,
        release_version,
    )
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import (
        RpcError,
        leader_gap,
        rpc,
    )
except ImportError:  # ansible-doc and linters read the file outside of Ansible
    pass


def main():
    module = AnsibleModule(
        argument_spec={
            "identity_link": {"type": "path", "required": True},
            "leader": {"type": "str", "default": ""},
            "idle_slots": {"type": "int", "default": 300},
            "cluster_rpc": {"type": "str", "required": True},
        },
        supports_check_mode=True,
    )
    validator = validator_of(module)
    link = module.params["identity_link"]
    found = {
        "machine": pathlib.Path("/etc/machine-id").read_text().strip(),
        "runs": validator.process is not None,
        "identity": None,
        "proven": validator.proven,
        "boots_staked": os.path.realpath(link) == os.path.realpath(f"{os.path.dirname(link)}/staked.json"),
    }

    def answer(ready, reason, wait_seconds=0):
        module.exit_json(changed=False, voter=found, ready=ready, reason=reason, wait_seconds=wait_seconds)

    if validator.process is None:
        answer(False, "no validator runs")
    try:
        found["identity"] = validator.identity()
    except Unknown as problem:
        answer(False, str(problem))

    node = as_running({"cluster_rpc": module.params["cluster_rpc"]}, validator.process)
    found.update(
        votes_for=node["votes_for"],
        staked=pubkey(validator.staked) if os.path.isfile(validator.staked) else None,
        unstaked=pubkey(validator.unstaked) if os.path.isfile(validator.unstaked) else None,
        version=release_version(validator.process["program"]) or "unknown",
        voters=validator.voters,
        ledger=validator.ledger,
        history=os.path.isfile(validator.history(found["identity"])),
        confirms=validator.confirms_the_switch(),
    )
    try:
        found["genesis"] = rpc(node["local_rpc"], "getGenesisHash")
        rpc(node["local_rpc"], "getHealth")
        ready, reason, seconds = True, "it has caught up", 0
        if module.params["leader"]:
            node["idle_slots"] = module.params["idle_slots"]
            ready, reason, seconds = leader_gap(node, module.params["leader"])
    except RpcError as problem:
        ready, reason, seconds = False, f"the validator has not caught up: {problem}", 0
    answer(ready, reason, seconds)


if __name__ == "__main__":
    main()
