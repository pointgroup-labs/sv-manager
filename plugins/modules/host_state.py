#!/usr/bin/python
"""Read what sv-manager has set up on a host and which validator runs there."""

import os
import pathlib

DOCUMENTATION = r"""
module: host_state
short_description: Read the state that a confirmation code belongs to
options:
  links: {description: Symlinks to read., type: list, elements: path, required: true}
  keypair: {description: Staked identity keypair on the host., type: path, required: true}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import processes, pubkey
except ImportError:  # ansible-doc and linters read the file outside of Ansible
    pass


def main():
    module = AnsibleModule(
        argument_spec={
            "links": {"type": "list", "elements": "path", "required": True},
            "keypair": {"type": "path", "required": True, "no_log": False},
        },
        supports_check_mode=True,
    )
    keypair = module.params["keypair"]

    def read(link):
        # `make restart` renews the time of `current`, so one confirmation cannot restart twice.
        return [os.readlink(link), os.lstat(link).st_mtime_ns] if os.path.islink(link) else None

    module.exit_json(
        changed=False,
        state={
            "machine": pathlib.Path("/etc/machine-id").read_text().strip(),
            "links": [read(link) for link in module.params["links"]],
            "identity": pubkey(keypair) if os.path.isfile(keypair) else None,
            # Without the pid, which changes all the time while a validator keeps crashing.
            "running": sorted(process["unit"] or "" for process in processes()),
        },
    )


if __name__ == "__main__":
    main()
