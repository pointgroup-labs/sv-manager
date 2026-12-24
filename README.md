# sv-manager

Turns a clean Ubuntu server into a Solana validator, and operates it afterwards.

```shell
make setup    NODE=my-validator   # install and stage; a running validator is not touched
make start    NODE=my-validator   # start with an unstaked identity and catch up
make activate NODE=my-validator   # start voting, once it is safe
```

- **Two validators never vote with one key.** `make activate` refuses unless it can prove that
  no other node uses the identity.
- **Setup never surprises a running validator.** New versions and flags are staged. They take
  effect when you start the validator, not when it crashes at night.
- **Your disks are safe.** Only devices you list are formatted, and never one that holds data.
- **Any block builder.** A client or builder is a small data file, and you can keep your own in
  a private repository.

> **Status: alpha.** Version 2 is a rewrite and has not run a production validator yet.
> Version 1 stays at the tag [`latest`](https://github.com/pointgroup-labs/sv-manager/tree/latest).

## Quick start

You need a Mac or Linux machine with Python 3.11+ and `make`, and a server with Ubuntu 22.04
or newer that you reach over SSH.

```shell
pipx install ansible-core
git clone https://github.com/pointgroup-labs/sv-manager && cd sv-manager
make install
cp inventory/example/testnet.yml inventory/testnet.yml   # set the address and vote account
mkdir -p keys/my-validator
cp ~/validator-keypair.json keys/my-validator/identity.json
make check
```

`make check` changes nothing. When it passes, run `setup`, `start` and `activate`.
Git ignores `inventory/` and `keys/`.

## Commands

| Command | What it does |
|---|---|
| `make check` | Checks the configuration and the host, changes nothing |
| `make setup` | Installs and stages; never restarts a running validator |
| `make start` | Starts the staged bundle |
| `make activate` | Starts voting, if no other node votes with this identity |
| `make status` | Shows service, identity, sync, votes and TPU |
| `make builder-stop` | Stops the block builder's sidecar, keeps the validator |

`NODE=name` picks one host. `ENV=mainnet` switches from testnet, and changes there also need
`CONFIRM=yes`. `DRYRUN=1` shows what would change.

## Block builders

Set `sv_builder` for a host:

| Builder | Runs | Needs |
|---|---|---|
| `native` | The client's own scheduler | |
| `jito` | Jito block engine | |
| `gravity` | [Gravity](https://github.com/gravityblocks/gravity-connector) connector as a sidecar | `relay_addrs`, `connector_core` |

Builder settings go in `sv_builder_options`:

```yaml
sv_builder: gravity
sv_builder_options:
  relay_addrs: ["<address from Gravity>"]
  connector_core: 3
```

To advertise another TPU address, whichever builder you use:

```yaml
sv_tpu: {mode: custom, address: "192.0.2.20:8004", forwards_address: "192.0.2.20:8005"}
```

`sv_flags` adds or overrides any validator flag. Setup refuses flags the installed version does
not know. All variables are listed in [`roles/*/meta/argument_specs.yml`](roles).

## More

- [Keep your fleet in a private repository](docs/private-repository.md)
- [Add a client or a block builder](docs/adding-a-builder.md)
- [How it works](docs/design.md)
- [Contributing](CONTRIBUTING.md)

Licensed under the terms in [LICENSE](LICENSE).
