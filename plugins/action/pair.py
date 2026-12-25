from ansible.plugins.action import ActionBase
from ansible_collections.pointgroup.sv_manager.plugins.module_utils.pair import Problem, choose_source


class ActionModule(ActionBase):
    """Return `source`, the host that votes now. Runs on the controller, changes nothing."""

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        result["changed"] = False
        try:
            result["source"] = choose_source(**self._task.args)
        except Problem as problem:
            result.update(failed=True, msg=f"Nothing changed: {problem}", refusal=problem.refusal)
        return result
