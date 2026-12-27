# sv-manager

An Ansible collection, driven by `make`, that deploys and operates Solana validators.

## Operating a validator

Follow [`skills/operate-validator/SKILL.md`](skills/operate-validator/SKILL.md). In short:

- Add `OUTPUT=json` to every command and read the `outcome`.
- Before any command that changes a host, run it with `DRYRUN=1`, show the result to the person you work for,
  and wait for their approval. Then repeat it with `CONFIRM=<code>` from the preview.
- Never read, print, copy or create files in `keys/`. They are private keys.
- Never work around a refusal, on the host or with other flags. Report its `message`.

Two validators that vote with one identity break the network's rules, and a needless restart costs the
validator its votes. When in doubt, stop and ask.

## Changing this repository

```shell
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
make install EXTRA_COLLECTIONS='-r tests/requirements.yml'
make lint test              # seconds
tests/e2e/run.sh lifecycle  # minutes, needs Docker; `make e2e` runs every scenario
```

- [`docs/design.md`](docs/design.md) explains the architecture. Read it before you change a role or a module.
- Client and builder names belong in `clients/` and `builders/`, never in roles or plugins.
- Every deliberate refusal has a message that says what to do and a reason listed in `docs/agents.md`.
- Commits follow Conventional Commits, one line of 72 characters at most.
- Never commit host names, addresses, keys or an operator's patches. `inventory/`, `keys/` and `patches/` are ignored by git.
