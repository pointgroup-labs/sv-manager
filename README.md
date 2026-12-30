# sv-manager

Turns a clean Ubuntu server into a Solana validator, and operates it afterwards.

```shell
make deploy   NODE=my-validator   # install, start unstaked, catch up
make activate NODE=my-validator   # vote, once caught up and safe

# later: change the version or any setting in the inventory, then
make deploy   NODE=my-validator   # stage it; the running validator is not touched
make restart  NODE=my-validator   # apply it in a gap between leader slots
```

- **Two validators never vote with one key.** `make activate` refuses unless it can prove that
  no other node uses the identity.
- **A second server takes over within a second.** `make hotswap` moves the identity together with the votes
  it has cast, and `make upgrade` uses it to upgrade both servers without a pause.
- **A running validator is never surprised.** New versions and flags are staged. They take
  effect when you run `make restart`, not when the validator crashes at night.
- **Your disks are safe.** Only devices you list are formatted, and never one that holds data.
- **Any block builder.** A client or builder is a small data file, and you can keep your own in
  a private repository.

> **Status: alpha.** Version 2 is a rewrite and has not run a production validator yet.
> Version 1 stays at the tag [`latest`](https://github.com/pointgroup-labs/sv-manager/tree/latest).

## Quick start

You need:

- a Mac or Linux machine with Python 3.11+ and `make`;
- a server you reach over SSH: Ubuntu 22.04 or newer, x86-64, 16 threads and 256 GB of memory or more;
- a vote account that belongs to the validator's identity.

```shell
pipx install ansible-core
git clone -b v2 https://github.com/pointgroup-labs/sv-manager && cd sv-manager
make install
cp inventory/example/testnet.yml inventory/testnet.yml   # set the address and vote account
mkdir -p keys/my-validator
cp ~/validator-keypair.json keys/my-validator/identity.json
make deploy DRYRUN=1   # checks the settings and the server, changes nothing
make deploy
make activate          # waits until the validator has caught up
```

Git ignores `inventory/` and `keys/`.

`make deploy` changes the server:

- It turns the firewall on and leaves only SSH and the validator's ports open. Set `sv_firewall: false` to
  manage it yourself.
- It keeps the ledger, accounts and snapshots in `/mnt/solana`. Without `sv_disks` that is the disk
  mounted there, or the root disk.
- It sets the commission on Jito tips to 8 %. Change it with `sv_client_options: {commission_bps: 800}`.

Already running a validator? [Take it over](docs/migrating.md) with `make migrate`.

## Commands

| Command | What it does |
|---|---|
| `make deploy` | Checks the server, installs and stages. Starts only a validator that never ran, unstaked |
| `make activate` | Waits until the validator has caught up, then starts voting if no other node votes with this identity |
| `make restart` | Waits for a gap between leader slots, applies what is staged and checks that the validator is back |
| `make rollback` | The same, back to the release and settings that ran before |
| `make upgrade` | Deploys and restarts every host of a validator. Voting moves to a second server that runs the new release first, so it pauses for about a second; without one it restarts like `make restart` |
| `make hotswap` | Moves voting to this host from the one that votes now, within a second |
| `make status` | Shows service, identity, sync, votes and TPU |
| `make doctor` | Finds what costs the validator its rewards, or soon will: an empty vote account, a missing BLS key, skipped blocks, an old version, a full or worn disk, a wrong clock |
| `make vote-account` | Sets commission, collectors, BLS key and validator info as the inventory says, from your machine |
| `make migrate` | Takes over a validator that another tool installed |
| `make migrate-back` | Returns to the service that ran before |
| `make builder-stop` | Stops the block builder; the validator keeps running. A sidecar stays off until `make builder-start`, BAM until then or the next restart |
| `make builder-start` | Starts it again without a restart |

`NODE=name` picks a host and is required when the inventory has several; `NODE=all` takes them
one after another. Every command can be repeated. `ENV=mainnet` switches from testnet, and
changes there need a preview first: `DRYRUN=1` shows what would change and ends with a code, and
`CONFIRM=<code>` does exactly that.

## Vote account

`make vote-account` brings the vote account in line with the inventory. It runs on your machine with Agave's CLI 4.1 or
newer, and does not contact the server:

```yaml
sv_vote:
  inflation_rewards_commission_bps: 500   # 5 %
  block_revenue_collector: vote_account   # block fees help pay its 0.8 SOL per epoch
sv_validator_info: {name: My validator, website: "https://example.com"}
```

- The vote account belongs to the identity in `keys/`, which votes with its BLS key. After you change the identity,
  `make vote-account` moves the vote account, the voter and the block fees to the new one. Since SIMD-0232 the fees
  no longer follow the identity on their own. The voter can change once per epoch; a second change waits.
- Commission and collectors need the withdrawer: `ARGS='-e sv_withdrawer=usb://ledger'` or a keypair file on your
  machine. It never goes to a server. The identity signs the rest and pays the fees.
- Settings you leave out stay as they are. `DRYRUN=1` lists each step with its `solana` command.
- A commission on block fees needs SIMD-0123, which no cluster has activated yet. Until then it is refused.

## Monitoring

Three settings send the metrics of a host to Grafana Cloud, whose free plan is enough for about three servers, or to a
Prometheus of your own:

```yaml
sv_metrics_url: https://<host>/api/prom/push
sv_metrics_user: "123456"
sv_metrics_token: "{{ lookup('env', 'GRAFANA_TOKEN') }}"
```

A dashboard and 20 alert rules are included. [Set it up](docs/monitoring.md) in a few minutes.

## AI agents

Agents that read [`AGENTS.md`](AGENTS.md) or [Agent Skills](https://agentskills.io), such as Codex, Cursor and
Claude Code, can operate your validators with the same commands. `OUTPUT=json` gives them one result object
instead of text, `WAIT=0` one attempt instead of a long wait, and a confirmation code ties what runs to the
preview you approved. Read [what limits an agent](docs/agents.md) before you give one access to mainnet.

## Block builders

Set `sv_builder` for a host:

| Builder | Runs | Needs |
|---|---|---|
| `native` | The client's own scheduler | |
| `jito` | Jito block engine | |
| `gravity` | [Gravity](https://github.com/gravityblocks/gravity-connector) connector as a sidecar | `relay_addrs`, `connector_core` |
| `harmonic` | [Harmonic](https://docs.harmonic.gg) scheduler as a sidecar | `region`; Harmonic must allow your identity first. Sets chrony up the way Harmonic recommends |
| `bam` | [BAM](https://bam.dev/validators): the nearest node of Jito's registry, the next one when it fails | 2 SOL on the identity, as Jito asks |

Builder settings go in `sv_builder_options`:

```yaml
sv_builder: gravity
sv_builder_options:
  relay_addrs: ["tcp://<host>:<port>"]
  connector_core: 3
```

A builder of your own can extend one of these and add a sidecar, including a program you publish
yourself: see [adding a builder](docs/adding-a-builder.md). A deploy that changes only the sidecar
makes `make restart` restart the sidecar alone, and the validator keeps running.

### BAM

```yaml
sv_builder: bam
```

- `make deploy` measures from the server how far the nodes of Jito's registry are, and refuses if none is within
  30 ms: the validator would never connect to one further away.
- A node accepts an identity only while it has leader slots in this epoch. A spare stays unconnected until
  `make hotswap` gives it the staked identity; `make status` says `bam: waits`.
- `make builder-stop` turns BAM off, `make builder-start` on again, both without a restart.
- `node_url` keeps the validator at one node, which Jito advises against. `registry_url` takes another registry.
- `sv_client: firebam` runs [FireBAM](https://github.com/jito-foundation/firebam), Firedancer with BAM. Its mainnet
  release 26.11.5 knows only Jito's old addresses, which end on 2027-02-01; FireBAM 26.12, so far a testnet release,
  follows the registry. Until then `make doctor` warns about it.
- `make migrate` takes over a validator with `--bam-url`, and an old address becomes the registry.
- `sv_builder_options: {boost: true}` claims the [BAM Boost](https://github.com/jito-foundation/jito-bam-boost-cli)
  daily with Jito's own program, for every epoch still open, on the server where the staked identity votes. Jito takes
  an epoch back after 20; of epoch 1108, one validator in six had not claimed its share 19 epochs later. The identity
  signs, receives JitoSOL and pays the rent of each claim, 0.00045 SOL. `make doctor` and an alert report epochs left unclaimed.
- `boost_forward_to: <wallet>` next to `boost: true` sends all JitoSOL of the identity on to that wallet after each
  claim, so it does not pile up on a key that lives on the server. The wallet must hold some SOL already, or be a
  JitoSOL account: a mistyped address holds nothing and is refused, and so is one such as a vote account. The deploy
  compiles `spl-token` for it once, which takes minutes. The identity pays the fee, and once the rent of the wallet's
  JitoSOL account, 0.00075 SOL. `make doctor` reports JitoSOL that did not go on, an alert when that happens twice in a
  row.

### TPU address

To advertise another TPU address, whichever builder you use:

```yaml
sv_tpu: {mode: custom, address: "192.0.2.20:8004", forwards_address: "192.0.2.20:8005"}
```

## Client, XDP and environment

```yaml
sv_client: allnodes-jito               # default: chosen by the builder
sv_xdp: {cores: 3, zero_copy: true}    # send blocks through XDP; off unless set
sv_environment: {RUST_LOG: info}       # values never show up in the output
sv_service: {Nice: -5, MemorySwapMax: 0}  # CPUAffinity, Nice, MemoryMax or MemorySwapMax of the service
```

| Client | |
|---|---|
| `agave` | [Agave](https://github.com/anza-xyz/agave) of Anza, with the builder `native`. Anza publishes no validator program, so the host compiles it |
| `jito` | [Jito-Solana](https://github.com/jito-foundation/jito-solana) |
| `allnodes-jito` | [Allnodes' fork of it](https://github.com/allnodes/solana-jito) |
| `allnodes-harmonic` | [Allnodes' fork of Harmonic Salsa](https://github.com/allnodes/solana-harmonic-jito), used by the builder `harmonic` |
| `firedancer` | [Firedancer](https://github.com/firedancer-io/firedancer), with the builders `native` and `jito`. Not yet tried on a real server |
| `firebam` | [FireBAM](https://github.com/jito-foundation/firebam), Firedancer with BAM, used by the builder `bam` |

The Allnodes clients connect to servers of Allnodes, which can change some of their settings while
they run.

`sv_flags` adds or overrides any validator flag. `make deploy` refuses flags the installed version does
not know. So a new flag of a client works on the day it appears. `sv_patches` runs the client with [your own patches](docs/patches.md). All variables are listed in [`roles/*/meta/argument_specs.yml`](roles).

On mainnet the known validators, whose snapshots a validator trusts, are Anza's four and [Snappie](https://snappie.sh),
which Corvus Labs and DedicatedNodes run only to serve snapshots. Each of them alone can vouch for a snapshot; a fifth
spreads the load when many validators restart at once. To trust only Anza's, list their keys from
[`clients/solana-base.yaml`](clients/solana-base.yaml) in `sv_flags: {--known-validator: [...]}`, or for Firedancer in
`sv_config: {snapshots: {sources: {gossip: {allow_list: [...]}}}}`.

### Firedancer

```yaml
sv_client: firedancer
sv_config: {layout: {verify_tile_count: 6}}  # any setting of its configuration file, nested as there
```

`make deploy` compiles it for the processor of the host, which takes minutes, and lets it check the configuration. It needs
40 CPU threads (24 cores), 256 GB of memory and nothing else on the server. It always starts from a snapshot, so a restart takes
longer than with Agave.

- `make hotswap` works between Firedancer and Agave in both directions, but no real servers have done it yet. So it needs
  `sv_allow_untested: true`; try it on testnet. `make migrate` refuses Firedancer.
- To change a voting host from Agave to Firedancer or back: `make deploy` and `make restart` with `sv_resume_staked: false`,
  then `make activate`. Nobody votes in between. If a restart cannot reserve memory in pieces of 1 GB, reboot the server.
- Its telemetry is off. `sv_config: {telemetry: true}` sends its authors reports about how it runs.

## More

- [Take over an existing validator](docs/migrating.md)
- [Keep a second server ready](docs/failover.md)
- [Run a client with your own patches](docs/patches.md)
- [Keep your fleet in a private repository](docs/private-repository.md)
- [Add a client or a block builder](docs/adding-a-builder.md)
- [AI agents and JSON output](docs/agents.md)
- [How it works](docs/design.md)
- [Contributing](CONTRIBUTING.md)

Licensed under [Apache-2.0](LICENSE). Report vulnerabilities [privately](SECURITY.md).
