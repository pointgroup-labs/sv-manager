from ansible.errors import AnsibleActionFail
from ansible.plugins.action import ActionBase
from ansible_collections.pointgroup.sv_manager.plugins.module_utils.resolver import (
    PlanError,
    load_definitions,
    resolve,
)


class ActionModule(ActionBase):
    """Resolve one host's settings into `plan`. Runs on the controller, changes nothing."""

    TRANSFERS_FILES = False

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        arguments = self._task.args
        try:
            result["plan"] = resolve(
                arguments["node"],
                load_definitions(arguments["client_paths"], None),
                load_definitions(arguments["builder_paths"], "builder.yaml"),
            )
        except PlanError as error:
            raise AnsibleActionFail(f"This configuration cannot run:\n{error}") from error
        result["changed"] = False
        return result
