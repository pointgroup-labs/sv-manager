#!/usr/bin/python
"""Stop voting on this host and return the votes that it has cast."""

import base64
import fcntl
import os
import signal
import time

DOCUMENTATION = r"""
module: give_identity
short_description: Switch a voting validator to its unstaked identity
description:
  - Returns the vote history only after the voting thread has stopped to use the identity.
  - Takes the identity back if that cannot be confirmed.
options:
  identity: {description: Identity that the validator runs and gives away., type: str, required: true}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import pubkey
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.identity import Unknown, validator_of
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import point_link
except ImportError:  # ansible-doc and linters read the file outside of Ansible
    pass


def main():
    module = AnsibleModule(argument_spec={"identity": {"type": "str", "required": True}})
    identity, validator = module.params["identity"], validator_of(module)
    if validator.process is None:
        module.fail_json(msg="Nothing changed: the validator does not run.")
    lock = open(f"{validator.ledger}/.sv-manager-hotswap", "w")  # noqa: SIM115, held until the module ends
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # two at once would give the identity to two hosts
        if validator.identity() != identity:
            module.fail_json(msg=f"Nothing changed: the validator no longer runs {identity}.")
    except (BlockingIOError, Unknown) as error:
        module.fail_json(msg=f"Nothing changed: another hotswap runs, or the validator is silent: {error}")
    history = validator.history(identity)
    if not os.path.isfile(history):
        module.fail_json(msg=f"Nothing changed: {history} is missing.")

    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # finish even if the SSH connection drops
    stopped_at = time.time()
    try:
        point_link(validator.link, validator.unstaked)  # first, so that a crash cannot vote again
        os.utime(validator.link, follow_symlinks=False)  # part of the confirmation code
        log_size = validator.log_size()
        problem = validator.switch(validator.unstaked)
        if not problem and not validator.wait_until_silent(identity, pubkey(validator.unstaked), log_size):
            problem = f"{validator.log} does not confirm that voting has stopped"
        if not problem:
            with open(history, "rb") as file:
                votes = base64.b64encode(file.read()).decode()
    except (OSError, Unknown) as error:
        problem = str(error)
    if problem:
        try:
            failure = validator.switch(validator.staked)
        except Unknown as error:
            failure = str(error)
        state = (
            f"NOBODY MAY VOTE NOW, it did not take the identity back: {failure}" if failure else "it votes on"
        )
        module.fail_json(msg=f"The validator did not give the identity away, {state}. The reason: {problem}")
    module.exit_json(changed=True, votes=votes, stopped_at=stopped_at)


if __name__ == "__main__":
    main()
