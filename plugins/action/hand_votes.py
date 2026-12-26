import base64
import shlex

from ansible.plugins.action import ActionBase
from ansible_collections.pointgroup.sv_manager.plugins.module_utils.votes import pack


class ActionModule(ActionBase):
    """Write `votes` into the pipe `inbox`. Nobody votes meanwhile, and a module would start too slowly."""

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        inbox, votes = self._task.args["inbox"], self._task.args.get("votes", "")
        # `nocreat`: without a reader the pipe is gone, and a file must not take its place.
        command = f"timeout 10 dd of={shlex.quote(inbox)} conv=nocreat,notrunc bs=64k status=none"
        result.update(self._low_level_execute_command(command, in_data=pack(base64.b64decode(votes))))
        result.update(changed=True, failed=result["rc"] != 0)
        return result
