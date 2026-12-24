#!/usr/bin/python
"""Find validators that sv-manager does not run, and compare one with the plan."""

import json
import pwd
import re

DOCUMENTATION = r"""
module: legacy
short_description: Find validators that sv-manager does not run
options:
  argv: {description: Planned command line to compare the running validator with., type: list, elements: str}
  user: {description: User of the new validator., type: str}
  accepted: {description: Flags whose change or loss is intended., type: list, elements: str, default: []}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import (
        compare,
        parse,
        processes,
        pubkey,
        units,
    )
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import RpcError, rpc
except ImportError:  # unit tests import the file directly
    from foreign import compare, parse, processes, pubkey, units

    from solana import RpcError, rpc

NOT_CARRIED = (
    "Environment",
    "CPUAffinity",
    "ExecStartPre",
    "ExecStartPost",
    "BoundBy",
    "ConsistsOf",
)


def main():
    module = AnsibleModule(
        argument_spec={
            "argv": {"type": "list", "elements": "str"},
            "user": {"type": "str"},
            "accepted": {"type": "list", "elements": "str", "default": []},
        },
        supports_check_mode=True,
    )

    def enabled(unit):
        return module.run_command(["systemctl", "is-enabled", unit])[1].strip() == "enabled"

    running = [p for p in processes() if p["unit"] != "sv-validator.service"]
    result = {
        "running": [f"{p['unit'] or 'no service'} (pid {p['pid']})" for p in running],
        "enabled": [unit for unit in units() if enabled(unit)],
    }
    if module.params["argv"] is None:
        module.exit_json(changed=False, **result)

    if len(running) != 1:
        module.fail_json(msg=f"Expected one validator to migrate, found {result['running']}.")
    old = running[0]
    if not old["unit"]:
        module.fail_json(msg="The validator does not run as a systemd service, so there is no way back.")
    flags = parse(old["argv"])
    if "--ledger" not in flags or "--rpc-port" not in flags:
        module.fail_json(msg="Only an Agave-based validator with --ledger and --rpc-port can be migrated.")
    if "--vote-account" in flags:
        flags["--vote-account"] = [pubkey(flags["--vote-account"][0])]
    try:
        identity = rpc(f"http://127.0.0.1:{flags['--rpc-port'][0]}", "getIdentity")["identity"]
    except RpcError as error:
        module.fail_json(msg=f"The running validator does not answer: {error}")

    notes, problems, inventory = compare(flags, parse(module.params["argv"]), module.params["accepted"])
    user = pwd.getpwuid(old["uid"]).pw_name
    if user != module.params["user"]:
        problems.append(f"user: {user} -> {module.params['user']}")
        inventory["sv_user"] = user
    for name in NOT_CARRIED:
        command = ["systemctl", "show", "--property", name, "--value", old["unit"]]
        value = module.run_command(command)[1].strip()
        if name == "Environment":  # values may be secrets
            value = " ".join(re.findall(r"(?:^|\s)\"?(\w+)=", value))
        if value:
            notes.append(f"{old['unit']} has {name} {value}, not carried over")
    module.exit_json(
        changed=False,
        **result,
        unit=old["unit"],
        identity=identity,
        boots_as=pubkey(flags["--identity"][0]),
        identity_file=flags["--identity"][0],
        authorized_voters=[pubkey(v) for v in flags.get("--authorized-voter", flags["--identity"])],
        notes=notes,
        problems=problems,
        inventory=json.dumps(inventory),
    )


if __name__ == "__main__":
    main()
