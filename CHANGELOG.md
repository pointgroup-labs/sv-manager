# Changelog

## 2.0.0 (unreleased)

A rewrite. `make migrate` takes over a validator set up by v1; v1 stays at the tag `latest`.

- `make deploy`, `activate`, `restart`, `rollback`, `upgrade`, `hotswap`, `status`, `doctor`, `vote-account`, `migrate`,
  `migrate-back`, `builder-stop` and `builder-start`.
- Clients `agave`, `jito`, `allnodes-jito`, `allnodes-harmonic`, `firedancer` and `firebam`; block builders `native`,
  `jito`, `gravity`, `harmonic` and `bam`. Others are data files.
- BAM through Jito's registry: `make deploy` checks that a node is near enough, `make status`, `make doctor` and the
  alerts tell a connected node from a spare that waits for leader slots, and `make migrate` replaces old addresses.
- `sv_builder_options: {boost: true}` claims the BAM Boost of every open epoch daily, with Jito's own program;
  `boost_forward_to` sends the JitoSOL on to another wallet.
- For AI agents: `AGENTS.md`, the skill `operate-validator`, `OUTPUT=json` and `WAIT=0`.
- `CONFIRM=<code>` runs exactly the change that `DRYRUN=1` showed. Mainnet requires it.
- Fast restarts: the validator saves its state on every clean stop and starts from it without looking for a snapshot.
  `make restart` says how long the validator was away.
- `make deploy` removes the releases and bundles that nothing uses any more; `make rollback` still has its way back.
- `make hotswap` moves voting to a second server within a second, together with the votes already cast.
- `make upgrade` installs on every host of a validator, upgrades the second server first and moves voting there, then
  upgrades the first. After an interruption the same command goes on where it stopped.
- `make activate` replaces a dead server even without its vote history, once old votes no longer matter.
- `make doctor` finds what costs a validator its rewards, or soon will, and exits with an error if it finds a problem.
- `make vote-account` sets commission, collectors, BLS key and validator info from the inventory, and follows a new
  identity. The withdrawer signs on your machine or a Ledger, never on a server.
- `sv_metrics_url` sends metrics to Grafana Cloud or any Prometheus. A dashboard and alert rules are in `monitoring/`.
- XDP with `sv_xdp`, environment variables with `sv_environment`, and the `Nice`, CPUs and memory limits of the
  service with `sv_service`.
- A builder can extend another and run a sidecar published as one program, checked by its sha256, with secrets in
  its URL and files from `keys/<host>/`. When only the sidecar changes, `make restart` restarts the sidecar alone.
- A builder sets its sidecar's restart delay and start limit, so a sidecar that keeps failing can stay off.
- `make builder-stop` keeps a sidecar off until `make builder-start`, also across restarts; `make status` and
  `make doctor` say why it is off.
- On mainnet, snapshots also come from [Snappie](https://snappie.sh), a known validator that only serves them.
- `sv_patches` compiles the client with your own patches, next to the validator or on `sv_build_host`.
- A misspelled variable, an identity exchanged by accident and an impossible setting are refused.
- A running validator is never restarted or switched to a new version by `make deploy`.
