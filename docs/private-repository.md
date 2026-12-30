# Keep your fleet in a private repository

Host addresses, keys and private builders do not belong in a fork of a public repository. Keep
them in your own, and pull sv-manager in as a pinned dependency:

```
my-fleet/
  Makefile
  ansible.cfg
  requirements.yml
  inventory/testnet.yml
  inventory/mainnet.yml
  keys/<host>/identity.json     # git-ignored, with the files a builder's sidecar needs
  builders/<name>/builder.yaml  # optional, your own builders
  patches/<name>.patch          # optional, your own patches
```

`requirements.yml`:

```yaml
collections:
  - name: https://github.com/pointgroup-labs/sv-manager.git
    type: git
    version: <tag or commit>
```

`Makefile`:

```make
-include .collections/ansible_collections/pointgroup/sv_manager/sv.mk

install:
	ansible-galaxy collection install -r requirements.yml -p .collections --force
```

`ansible.cfg`, without which a login user other than root cannot act as the validator's user:

```ini
[defaults]
interpreter_python = /usr/bin/python3
result_format = yaml

[ssh_connection]
pipelining = true
```

Start the inventory from the [example](../inventory/example/testnet.yml). Run `make install` once,
then use the same commands as in the README. To add your own builders, set this in the inventory:

```yaml
sv_builder_paths:  # later directories win
  - "{{ inventory_dir }}/../.collections/ansible_collections/pointgroup/sv_manager/builders"
  - "{{ inventory_dir }}/../builders"
```

Your own playbooks and roles sit next to these files and work with the same inventory. The prefix `sv_`
is reserved: a variable that sv-manager does not know is reported as a mistake.

## AI agents

Put this into `AGENTS.md`, so that agents find the procedure:

```markdown
To operate validators, follow
`.collections/ansible_collections/pointgroup/sv_manager/skills/operate-validator/SKILL.md`.
```

Claude Code reads `CLAUDE.md`; give that file the one line `@AGENTS.md`. [What limits an agent](agents.md)
explains which access to give.
