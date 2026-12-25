from ansible import context
from ansible.plugins.action import ActionBase
from ansible_collections.pointgroup.sv_manager.plugins.module_utils.resolver import (
    PlanError,
    load_definitions,
    resolve,
)


class ActionModule(ActionBase):
    """Resolve one host's settings into `plan`. Runs on the controller, changes nothing."""

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        arguments = self._task.args
        try:
            if context.CLIARGS.get("start_at_task"):
                raise PlanError(["--start-at-task would skip checks that later steps rely on"])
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
