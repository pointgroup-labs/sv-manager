import difflib
import pathlib

import yaml
from ansible.errors import AnsibleActionFail
from ansible.plugins.action import ActionBase
from ansible_collections.pointgroup.sv_manager.plugins.module_utils.resolver import (
    PlanError,
    load_definitions,
    resolve,
)

# Not for the inventory, so in no argument spec.
INTERNAL = {
    "sv_confirm", "sv_identity_link", "sv_migrating", "sv_staked_identity", "sv_unstaked_identity",
}  # fmt: skip
ROLES = pathlib.Path(__file__).parents[2] / "roles"


def misspelled(names):
    """Return a problem for every `sv_` variable that no role knows."""
    known = set(INTERNAL)
    for path in ROLES.glob("*/meta/argument_specs.yml"):
        known |= set(yaml.safe_load(path.read_text())["argument_specs"]["main"]["options"])
    problems = []
    for name in sorted({name for name in names if name.startswith("sv_")} - known):
        close = difflib.get_close_matches(name, known, 1)
        problems.append(f"{name} is unknown" + (f", did you mean {close[0]}?" if close else ""))
    return problems


class ActionModule(ActionBase):
    """Resolve one host's settings into `plan`. Runs on the controller, changes nothing."""

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        arguments = self._task.args
        try:
            # A second playbook in one run also sees what the roles have set; the first one checked the names.
            unknown = [] if "sv_plan" in task_vars else misspelled(task_vars)
            if unknown:
                raise PlanError(unknown)
            result["plan"] = resolve(
                arguments["node"],
                load_definitions(arguments["client_paths"], None),
                load_definitions(arguments["builder_paths"], "builder.yaml"),
            )
        except PlanError as error:
            raise AnsibleActionFail(f"This configuration cannot run:\n{error}") from error
        result["changed"] = False
        return result
