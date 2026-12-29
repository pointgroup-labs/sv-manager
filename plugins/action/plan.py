from ansible import context
from ansible.plugins.action import ActionBase
from ansible_collections.pointgroup.sv_manager.plugins.module_utils.patches import PatchError, read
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
            # Only these install. The others have to work on a machine that lacks the patches, too.
            installs = context.CLIARGS["args"][0].rpartition(".")[2] in ("deploy", "migrate", "upgrade")
            names = arguments["node"]["patches"] if installs else []
            try:
                node = {**arguments["node"], "patches": read(names, arguments["patches_dir"])}
            except PatchError as error:
                raise PlanError([str(error)]) from error
            result["plan"] = resolve(
                node,
                load_definitions(arguments["client_paths"], None),
                load_definitions(arguments["builder_paths"], "builder.yaml"),
            )
        except PlanError as error:
            result.update(
                failed=True, msg=f"This configuration cannot run:\n{error}", refusal="invalid_settings"
            )
            return result
        result["plan"]["paths"] = [*arguments["client_paths"], *arguments["builder_paths"]]
        if node["patches"]:
            result["plan"]["paths"].append(arguments["patches_dir"])
        result["changed"] = False
        return result
