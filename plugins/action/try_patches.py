from ansible.plugins.action import ActionBase
from ansible_collections.pointgroup.sv_manager.plugins.module_utils.patches import PatchError, try_on


class ActionModule(ActionBase):
    """Fail unless the patches of `source` apply. Runs on the controller, changes nothing."""

    def run(self, tmp=None, task_vars=None):
        result = {**super().run(tmp, task_vars), "changed": False}
        try:
            try_on(self._task.args["source"])
        except PatchError as error:
            result.update(failed=True, msg=str(error), refusal="invalid_settings")
        except OSError as error:  # no network, or no git on this machine
            result.update(failed=True, msg=str(error))
        return result
