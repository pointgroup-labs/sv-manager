# Contributing

You need Python 3.13+, Docker and `make`.

```shell
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
make install EXTRA_COLLECTIONS='-r tests/requirements.yml'
make lint test e2e
```

`make e2e` runs every scenario in its own systemd container with a stub validator, four at a time.
`tests/e2e/run.sh lifecycle` runs one of them, `UBUNTU=2204` picks the older Ubuntu.
`tests/e2e/vote.sh` changes a vote account on `solana-test-validator` and needs Agave's CLI 4.1 or newer on `PATH`.

CI runs the checks and every scenario on Ubuntu 24.04 on each push. A pull request, or
`gh workflow run ci.yml --ref <branch>`, also runs them on Ubuntu 22.04 with the oldest
ansible-core, installs the real clients and runs `tests/e2e/vote.sh`.

- Start a change to the resolver or the activation checks with a failing unit test.
- Give every deliberate refusal a reason from [`docs/agents.md`](docs/agents.md).
- Keep client and builder names out of the roles; they belong in the data files.
- Write commits as [Conventional Commits](https://www.conventionalcommits.org), one line.
- Never put real host names, addresses or keys in code, tests or issues.
