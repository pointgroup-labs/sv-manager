"""Name one command on one host with these settings, this sv-manager and this state of the host."""

import hashlib
import json
import pathlib

from ansible import context
from ansible.errors import AnsibleError
from ansible.plugins.action import ActionBase
from ansible_collections.pointgroup.sv_manager.plugins.action.plan import known_names

ROOT = pathlib.Path(__file__).parents[2]
# These say how long to wait, not what to do.
WAITING = {"sv_restart_wait_minutes", "sv_catch_up_minutes", "sv_wait_healthy"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def digest_files(directories):
    return digest(
        [
            [str(path.relative_to(directory)), hashlib.sha256(path.read_bytes()).hexdigest()]
            for directory in map(pathlib.Path, directories)
            for path in sorted(directory.rglob("*"))
            if path.is_file() and path.suffix != ".pyc"
        ]
    )


class ActionModule(ActionBase):
    """Return `code`. Runs on the controller, changes nothing."""

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)

        def value(name):
            try:
                return self._templar.template(task_vars[name])
            except AnsibleError:
                return str(task_vars[name])  # needs a variable of a role that has not run yet

        names = sorted((known_names() - WAITING) & set(task_vars))
        keypair = pathlib.Path(value("sv_local_keys_dir")) / "identity.json"
        sources = [ROOT / name for name in ("playbooks", "plugins", "roles")]
        result["code"] = digest(
            {
                "playbooks": context.CLIARGS["args"],
                "host": [value(name) for name in ("inventory_hostname", "ansible_host") if name in task_vars],
                "settings": {name: value(name) for name in names},
                # The public half only.
                "identity": json.loads(keypair.read_text())[32:] if keypair.is_file() else None,
                "files": digest_files([*sources, *self._task.args["paths"]]),
                "state": self._task.args["state"],
            }
        )
        result["changed"] = False
        return result
