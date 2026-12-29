#!/usr/bin/python
"""Measure from the host how far the BAM nodes are that its validator may use."""

DOCUMENTATION = r"""
module: bam_probe
short_description: Check that a BAM node is near enough
description:
  - Reads the registry and times a TCP handshake with each node, as the validator would rank them.
  - Fails when the validator could never connect, so that a deploy does not install it that way.
options:
  url: {description: The registry or node the validator is given., type: str, required: true}
  direct: {description: Whether the validator uses this node only., type: bool, default: false}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.bam import measure
except ImportError:  # ansible-doc and linters read the file outside of Ansible
    pass


def main():
    module = AnsibleModule(
        argument_spec={
            "url": {"type": "str", "required": True},
            "direct": {"type": "bool", "default": False},
        },
        supports_check_mode=True,
    )
    problem, lines = measure(module.params["url"], module.params["direct"])
    if problem:
        module.fail_json(msg=problem, nodes=lines, refusal="unsuitable_host")
    module.exit_json(changed=False, nodes=lines)


if __name__ == "__main__":
    main()
