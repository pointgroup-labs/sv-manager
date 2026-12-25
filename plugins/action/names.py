from ansible import context
from ansible.plugins.action import ActionBase
from ansible_collections.pointgroup.sv_manager.plugins.module_utils.settings import misspelled


class ActionModule(ActionBase):
    """Refuse unknown `sv_` variables. Runs first, while only the operator has set any."""

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        result["changed"] = False
        # A second playbook would also see what the roles of the first one have set.
        several = len(context.CLIARGS["args"]) > 1
        problems = ["run one playbook at a time"] if several else misspelled(task_vars)
        if problems:
            text = "\n".join(f"- {problem}" for problem in problems)
            result.update(
                failed=True, msg=f"This configuration cannot run:\n{text}", refusal="invalid_settings"
            )
        return result
