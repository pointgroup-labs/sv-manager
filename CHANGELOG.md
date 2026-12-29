# Changelog

## 2.0.0 (unreleased)

A rewrite. `make migrate` takes over a validator set up by v1; v1 stays at the tag `latest`.

- `make deploy`, `activate`, `restart`, `hotswap`, `status`, `doctor`, `migrate`, `migrate-back` and `builder-stop`.
- Clients `jito`, `allnodes-jito`, `allnodes-harmonic` and `firedancer`; block builders `native`, `jito`,
  `gravity` and `harmonic`. Others are data files.
- For AI agents: `AGENTS.md`, the skill `operate-validator`, `OUTPUT=json` and `WAIT=0`.
- `CONFIRM=<code>` runs exactly the change that `DRYRUN=1` showed. Mainnet requires it.
- Fast restarts: the validator saves its state on every clean stop and starts from it without looking for a snapshot.
  `make restart` says how long the validator was away.
- `make hotswap` moves voting to a second server within a second, together with the votes already cast.
- `make activate` replaces a dead server even without its vote history, once old votes no longer matter.
- `make doctor` finds what costs a validator its rewards, or soon will, and exits with an error if it finds a problem.
- `sv_metrics_url` sends metrics to Grafana Cloud or any Prometheus. A dashboard and alert rules are in `monitoring/`.
- XDP with `sv_xdp`, environment variables with `sv_environment`.
- On mainnet, snapshots also come from [Snappie](https://snappie.sh), a known validator that only serves them.
- `sv_patches` compiles the client with your own patches, next to the validator or on `sv_build_host`.
- A misspelled variable, an identity exchanged by accident and an impossible setting are refused.
- A running validator is never restarted or switched to a new version by `make deploy`.
