#!/usr/bin/python
"""Turn the running validator's connection to BAM off or on again, without a restart."""

import os
import pathlib

DOCUMENTATION = r"""
module: bam_switch
short_description: Turn BAM off or on in the running validator
description:
  - Does nothing for a validator that was started without BAM.
  - A validator started later has BAM on again, as its launch files say.
options:
  root: {description: sv-manager directory on the host., type: path, required: true}
  state: {description: Whether BAM should be on., type: str, choices: ["on", "off"], required: true}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.bam import STOPPED, stopped
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.identity import validator_of
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import settings
except ImportError:  # ansible-doc and linters read the file outside of Ansible
    pass


def commands(firedancer, running, on):
    """Return the command after the program; jito-solana 4.5 and FireBAM 26.11 have them."""
    if firedancer:
        return ["set-bam", "--enable", "--url", running["bam_url"]] if on else ["set-bam", "--disable"]
    direct = ["--bam-direct"] if running["bam_direct"] else []
    # An empty --bam-url turns BAM off.
    return ["set-bam-config", "--bam-url", *([running["bam_url"], *direct] if on else [])]


def main():
    module = AnsibleModule(
        argument_spec={
            "root": {"type": "path", "required": True},
            "state": {"type": "str", "choices": ["on", "off"], "required": True},
        },
        supports_check_mode=True,
    )
    validator, on = validator_of(module), module.params["state"] == "on"
    marker = pathlib.Path(module.params["root"], STOPPED)
    if validator.process is None:
        module.exit_json(changed=False, msg="The validator does not run.")
    running = settings(validator.process)
    if not running["bam_url"]:
        module.exit_json(changed=False, msg="The validator runs without BAM.")
    if on != stopped(module.params["root"], validator.process["pid"]):
        module.exit_json(changed=False, msg=f"BAM is {'on' if on else 'off'} already.")
    if not module.check_mode:
        firedancer = os.path.basename(validator.process["program"]) == "firedancer"
        code, output, error = validator.run(*commands(firedancer, running, on))
        if code != 0:
            module.fail_json(msg=f"The validator refused: {(error or output).strip()}")
        if on:
            marker.unlink(missing_ok=True)
        else:
            marker.write_text(f"{validator.process['pid']}\n")
    module.exit_json(changed=True, msg=f"BAM is {'on' if on else 'off'}; the validator kept running.")


if __name__ == "__main__":
    main()
