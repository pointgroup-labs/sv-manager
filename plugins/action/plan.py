import difflib
import pathlib

import yaml
from ansible.plugins.action import ActionBase
from ansible_collections.pointgroup.sv_manager.plugins.module_utils.resolver import (
    PlanError,
    load_definitions,
    resolve,
)

# Not for the inventory, so in no argument spec.
INTERNAL = {
    "sv_confirm", "sv_host_code", "sv_host_state", "sv_identity_link", "sv_make_args", "sv_migrating",
    "sv_staked_identity", "sv_unstaked_identity",
}  # fmt: skip
ROLES = pathlib.Path(__file__).parents[2] / "roles"


def known_names():
    """Return the variables an inventory may set."""
    specs = [yaml.safe_load(path.read_text()) for path in ROLES.glob("*/meta/argument_specs.yml")]
    return {name for spec in specs for name in spec["argument_specs"]["main"]["options"]}


def misspelled(names):
    """Return a problem for every `sv_` variable that no role knows."""
    known = known_names() | INTERNAL
    problems = []
    for name in sorted({name for name in names if name.startswith("sv_")} - known):
        close = difflib.get_close_matches(name, known, 1)
        problems.append(f"{name} is unknown" + (f", did you mean {close[0]}?" if close else ""))
    if problems:
        problems.append(
            "names that start with sv_ belong to sv-manager, call your own variables something else"
        )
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
            result.update(
                failed=True, msg=f"This configuration cannot run:\n{error}", refusal="invalid_settings"
            )
            return result
        result["plan"]["paths"] = [*arguments["client_paths"], *arguments["builder_paths"]]
        result["changed"] = False
        return result
