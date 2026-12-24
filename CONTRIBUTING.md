# Contributing

You need Python 3.12+, Docker and `make`.

```shell
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
make install EXTRA_COLLECTIONS=community.docker
make lint test e2e
```

`make e2e` runs three scenarios in parallel, each in its own systemd container with a stub
validator. `tests/e2e/run.sh lifecycle` runs one of them.

- Start a change to the resolver or the activation checks with a failing unit test.
- Keep client and builder names out of the roles; they belong in the data files.
- Write commits as [Conventional Commits](https://www.conventionalcommits.org), one line.
- Never put real host names, addresses or keys in code, tests or issues.
