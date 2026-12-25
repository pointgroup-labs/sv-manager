#!/usr/bin/python
"""Read whether the validator service runs and whether it has caught up."""

import time

DOCUMENTATION = r"""
module: probe
short_description: Read whether a validator runs and has caught up
options:
  local_rpc: {description: RPC of this validator., type: str, required: true}
  unit: {description: Its systemd unit., type: str, default: sv-validator.service}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import as_running, process_of
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import RpcError, rpc
except ImportError:  # ansible-doc and linters read the file outside of Ansible
    pass


def main():
    module = AnsibleModule(
        argument_spec={
            "local_rpc": {"type": "str", "required": True},
            "unit": {"type": "str", "default": "sv-validator.service"},
        },
        supports_check_mode=True,
    )

    def show(name):
        command = ["systemctl", "show", "--property", name, "--value", module.params["unit"]]
        return module.run_command(command, check_rc=True)[1].strip()

    try:
        health = rpc(as_running(module.params, process_of(module.params["unit"]))["local_rpc"], "getHealth")
    except RpcError as error:
        health = str(error)
    module.exit_json(
        changed=False,
        active=show("ActiveState") in ("active", "activating"),
        restarts=int(show("NRestarts") or 0),
        healthy=health == "ok",
        health=health,
        now=time.time(),
    )


if __name__ == "__main__":
    main()
