"""Name one command on one host with these settings, this sv-manager and this state of the host."""

import json
import pathlib

from ansible import context
from ansible.errors import AnsibleError
from ansible.plugins.action import ActionBase
from ansible_collections.pointgroup.sv_manager.plugins.module_utils.settings import (
    digest,
    digest_files,
    known_names,
)

ROOT = pathlib.Path(__file__).parents[2]
# How long to wait is not what to do, and of these directories the content counts.
LEFT_OUT = {
    "sv_restart_wait_minutes", "sv_catch_up_minutes", "sv_wait_healthy",
    "sv_client_paths", "sv_builder_paths", "sv_local_keys_dir", "sv_patches_dir", "sv_build_wait_minutes",
}  # fmt: skip


class ActionModule(ActionBase):
    """Return `code`. Runs on the controller, changes nothing."""

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        result["changed"] = False
        command = context.CLIARGS["args"][0].rpartition(".")[2]
        settings = {}
        for name in sorted((known_names() - LEFT_OUT) & set(task_vars)):
            try:
                settings[name] = self._templar.template(task_vars[name])
            except AnsibleError:
                return {
                    **result,
                    "failed": True,
                    "refusal": "invalid_settings",
                    "msg": f"{name} has no value here.",
                }

        state, identity = self._task.args["state"], None
        if command in ("migrate", "upgrade"):
            # They install before they wait for a good moment, and have to go on with the same code.
            state = {name: state[name] for name in ("machine", "running")}
        if command in ("deploy", "migrate", "upgrade"):
            keypair = pathlib.Path(self._templar.template(task_vars["sv_local_keys_dir"]), "identity.json")
            if keypair.is_file():
                identity = json.loads(keypair.read_text())[32:]  # the public half
        sources = [ROOT / name for name in ("playbooks", "plugins", "roles")]
        result["code"] = digest(
            {
                "playbooks": context.CLIARGS["args"],
                "host": task_vars["inventory_hostname"],
                "settings": settings,
                "identity": identity,
                "files": digest_files([*sources, *self._task.args["paths"]]),
                "state": state,
            }
        )
        return result
