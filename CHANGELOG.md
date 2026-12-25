# Changelog

## 2.0.0 (unreleased)

A rewrite. `make migrate` takes over a validator set up by v1; v1 stays at the tag `latest`.

- `make deploy`, `activate`, `restart`, `status`, `migrate`, `migrate-back` and `builder-stop`.
- Clients `jito`, `allnodes-jito` and `allnodes-harmonic`; block builders `native`, `jito`,
  `gravity` and `harmonic`. Others are data files.
- For AI agents: `AGENTS.md`, the skill `operate-validator`, `OUTPUT=json` and `WAIT=0`.
- `CONFIRM=<code>` runs exactly the change that `DRYRUN=1` showed. Mainnet requires it.
- Fast restarts: the validator saves its state on every clean stop and starts from it without looking for a snapshot.
  `make restart` says how long the validator was away.
- XDP with `sv_xdp`, environment variables with `sv_environment`.
- A misspelled variable, an identity exchanged by accident and an impossible setting are refused.
- A running validator is never restarted or switched to a new version by `make deploy`.
