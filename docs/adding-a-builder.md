# Add a client or a block builder

Neither needs code. Copy the closest file and change it:

- a client: [`clients/jito.yaml`](../clients/jito.yaml)
- a builder that only needs flags: [`builders/jito/builder.yaml`](../builders/jito/builder.yaml), or
  [`builders/bam/builder.yaml`](../builders/bam/builder.yaml) for one that Firedancer runs too
- a builder with its own process: [`builders/gravity/`](../builders/gravity) if it is built from source,
  [`builders/harmonic/`](../builders/harmonic) if the client's release contains it

A builder file can hold:

| Key | Meaning |
|---|---|
| `default_client` | Client used when the host does not set `sv_client` |
| `clients` | Clients and versions it works with, such as `{jito: ">=4.5.0,<4.6.0"}` |
| `options` | Settings for `sv_builder_options`: `type` (`int`, `str`, `bool`, `list`, `address`, or `core` for a CPU core of its own), `required`, `default`, `min`, `max`, `choices`, and `flags` that the setting adds when it is given |
| `clusters` | Values that differ between testnet and mainnet |
| `flags` | Validator flags; `"{name}"` takes an option or cluster value, `true` is a bare flag |
| `chrony` | Time settings the builder asks for, a file that replaces `/etc/chrony/chrony.conf` (a backup is kept) |
| `config` | The same for clients with a configuration file, such as Firedancer: nested settings as in that file |
| `forbidden_flags` | Flags that must not be set with this builder |
| `min_identity_sol` | What the identity should hold; `make doctor` warns below it |
| `tpu_modes` | Allowed values of `sv_tpu.mode` |
| `sidecar` | The process to run next to the validator: `source` to build or `binary` in the client's release, `config`, `flags`, `capabilities`, `start` and `stop_post` commands |
| `boost` | BAM only: the `source` of Jito's claim program, its `program` id and the URL of its `trees`; the option `boost` turns the daily claim on. The `mint` it pays in and the `token_cli` source of `spl-token`, which sends it on when the option `boost_forward_to` names a wallet |

If the sidecar changes the advertised TPU address, give it a `stop_post` command that restores
the validator's own, unless the validator does so by itself, as with Harmonic. systemd runs it after
a crash too.

A client file holds `options`, `clusters`, `flags` and `forbidden_flags` in the same form, and:

| Key | Meaning |
|---|---|
| `release` | `url` of the archive, `default` version, and `tested` versions with their sha256 |
| `source` | The `git` repository, the `commits` of the tested versions, the `build` script and the `programs` it leaves in `output` (`target/release`). A client without `release.url` is always compiled; others only with `sv_patches`. `packages` are what the build needs, and `native` says that the result runs only on the same processor |
| `binary` | Name of the validator program |
| `family` | `agave` (default) or `firedancer`: how the client starts, stops and switches its identity |
| `config`, `ports` | For the family `firedancer`: its configuration, and the place of each port in `sv_port_range` |
| `fixed` | Settings in `config` that `sv_config` must not change, such as `failover.enabled` |
| `new_key` | The command that creates a keypair, without the path |
| `min_cores` | CPU threads it needs, 16 if not given |
| `extends` | The client it is based on |
| `abstract` | `true` for a file that only others extend |
| `tpu_modes` | For each value of `sv_tpu.mode`, the settings it `needs` and its `flags` |
| `xdp`, `xdp_over_bonds` | Flags for XDP `enabled` and `disabled`, and whether it works on a bonded interface |
| `warm_start` | How to start faster after a clean exit: the `marker` file that the client leaves in a saved state, and the `flags` that skip looking for a snapshot |
| `identify` | How `make migrate` recognises it: the `id` after `client:` in the output of `--version`, and for a fork with the same id a `marker`, a text that only its binary contains |

Templates in a builder's directory should use only `sv_plan` and the `sv_` settings. The confirmation code does not
cover other variables, so a change to them after the preview would go unnoticed.

`make deploy DRYRUN=1` reports mistakes in these files, such as an unknown key or name. Add a case
to `tests/unit/test_resolver.py` when you contribute one.

## A new release of a client

`tools/new_release.py <client>` puts the newest stable release, its checksum and its commit into the client's file. The workflow
[`new-releases.yml`](../.github/workflows/new-releases.yml) does that for all clients and opens a pull request for each.
It has no schedule yet; its file says how to turn on a daily run. A release named for testnet never becomes the
default, even unmarked; list its commit by hand to offer it through `sv_client_version`.
