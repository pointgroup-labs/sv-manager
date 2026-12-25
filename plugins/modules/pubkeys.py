#!/usr/bin/python
"""Read the public keys of keypair files."""

import os

DOCUMENTATION = r"""
module: pubkeys
short_description: Read the public keys of keypair files
options:
  keypairs: {description: Files to read; a missing one gives null, type: list, elements: path, required: true}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import pubkey
except ImportError:  # ansible-doc and linters read the file outside of Ansible
    pass


def main():
    module = AnsibleModule(
        argument_spec={"keypairs": {"type": "list", "elements": "path", "required": True, "no_log": False}},
        supports_check_mode=True,
    )
    paths = module.params["keypairs"]
    module.exit_json(
        changed=False, pubkeys=[pubkey(path) if os.path.isfile(path) else None for path in paths]
    )


if __name__ == "__main__":
    main()
