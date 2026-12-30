#!/usr/bin/python
"""Find validators that sv-manager does not run, and compare one with the plan."""

import json
import pwd

DOCUMENTATION = r"""
module: legacy
short_description: Find validators that sv-manager does not run
options:
  argv: {description: Planned command line to compare the running validator with., type: list, elements: str}
  user: {description: User of the new validator., type: str}
  client: {description: Name and version of the planned client., type: list, elements: str}
  clients: {description: How to recognise each known client., type: dict}
  sidecar: {description: Program of the planned builder's process., type: str, default: ""}
  sidecar_argv: {description: Flags of the planned builder's process., type: list, elements: str, default: []}
  sidecar_processes: {description: Known builder processes and their builders., type: dict, default: {}}
  sidecar_environment: {description: SHA-256 of each planned sidecar variable., type: dict, default: {}}
  environment: {description: SHA-256 of each planned environment variable., type: dict, default: {}}
  service: {description: Planned settings of the validator's systemd service., type: dict, default: {}}
  accepted:
    description: Intended differences, that is flags, variables, programs, unit settings, client, version or
      xdp.
    type: list
    elements: str
    default: []
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import (
        TIP_FLAGS,
        compare,
        compare_client,
        compare_environment,
        compare_sidecar,
        environment,
        identify,
        missing_sidecar,
        parse,
        processes,
        pubkey,
        sidecars,
        unit_settings,
        units,
    )
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import (
        SIDECAR_STATE,
        SIDECAR_STOP,
        VALIDATOR,
        run_as_owner,
        sidecar_stopped,
    )
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import RpcError, rpc
except ImportError:  # ansible-doc and linters read the file outside of Ansible
    pass


def main():
    module = AnsibleModule(
        argument_spec={
            "argv": {"type": "list", "elements": "str"},
            "user": {"type": "str"},
            "client": {"type": "list", "elements": "str"},
            "clients": {"type": "dict"},
            "sidecar": {"type": "str", "default": ""},
            "sidecar_argv": {"type": "list", "elements": "str", "default": []},
            "sidecar_processes": {"type": "dict", "default": {}},
            "sidecar_environment": {"type": "dict", "default": {}},
            "environment": {"type": "dict", "default": {}},
            "service": {"type": "dict", "default": {}},
            "accepted": {"type": "list", "elements": "str", "default": []},
        },
        supports_check_mode=True,
    )

    def enabled(unit):
        return module.run_command(["systemctl", "is-enabled", unit])[1].strip() == "enabled"

    running = [p for p in processes() if p["unit"] != VALIDATOR]
    result = {
        "running": [f"{p['unit'] or 'no service'} (pid {p['pid']})" for p in running],
        "enabled": [unit for unit in units() if enabled(unit)],
    }
    if module.params["argv"] is None:
        module.exit_json(changed=False, **result)

    if not running:
        module.fail_json(
            msg="No validator runs outside of sv-manager. If a migration was interrupted, "
            "`make migrate-back` starts the old service again."
        )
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

    accepted, new = module.params["accepted"], tuple(module.params["client"])
    reported = run_as_owner(module, old, "--version")[1]
    client = identify(old["image"], reported, module.params["clients"])
    if "unknown" in client:
        module.fail_json(
            msg=f"Cannot tell which client runs, `{old['program']} --version` says {reported!r}."
        )
    known = module.params["sidecar_processes"]
    beside = sidecars(known)
    if len({p["unit"] for p in beside}) > 1:
        module.fail_json(msg=f"Expected one builder process, found {[p['unit'] for p in beside]}.")
    # The tip flags of Harmonic before 4.4 count as flags of the validator.
    for flag, values in parse(beside[0]["argv"]).items() if beside else ():
        if flag in TIP_FLAGS:
            flags.setdefault(flag, values)

    staked = pubkey(flags.get("--authorized-voter", flags["--identity"])[0])
    host = {"{identity}": staked, "{state_dir}": SIDECAR_STATE, "{stop_file}": SIDECAR_STOP}
    planned = []
    for word in module.params["sidecar_argv"]:
        for name, value in host.items():
            word = word.replace(name, value)
        planned.append(word)

    def show(name):
        return module.run_command(["systemctl", "show", "-P", name, old["unit"]])[1].strip()

    results = (
        *(
            compare_sidecar(p, module.params["sidecar"], planned, known[p["name"]], accepted)
            for p in beside[:1]
        ),
        *(
            compare_environment(
                environment(p["pid"]),
                module.params["sidecar_environment"],
                accepted,
                f"{p['name']} variable",
                "the environment of the builder's sidecar",
            )
            for p in beside[:1]
        ),
        *(
            [missing_sidecar(module.params["sidecar"], sidecar_stopped(), accepted)]
            if module.params["sidecar"] and not beside
            else []
        ),
        compare_client(client, new, module.params["clients"], accepted),
        compare_environment(environment(old["pid"]), module.params["environment"], accepted),
        compare(flags, parse(module.params["argv"]), accepted, versions=(client[1], new[1])),
        unit_settings(old["unit"], show, module.params["service"], accepted),
    )
    notes = [note for part in results for note in part[0]]
    problems = [problem for part in results for problem in part[1]]
    inventory = {name: value for part in results for name, value in part[2].items()}
    user = pwd.getpwuid(old["uid"]).pw_name
    if user != module.params["user"]:
        problems.append(f"user: {user} -> {module.params['user']}")
        inventory["sv_user"] = user
    module.exit_json(
        changed=False,
        **result,
        unit=old["unit"],
        sidecar=beside[0]["unit"] if beside else "",
        identity=identity,
        boots_as=pubkey(flags["--identity"][0]),
        authorized_voters=[pubkey(v) for v in flags.get("--authorized-voter", flags["--identity"])],
        notes=notes,
        problems=problems,
        inventory=json.dumps(inventory),
        report={"differences": problems, "notes": notes, "inventory": inventory},
    )


if __name__ == "__main__":
    main()
