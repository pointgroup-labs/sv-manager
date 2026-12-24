# Add a client or a block builder

Neither needs code. Copy the closest file and change it:

- a client: [`clients/jito.yaml`](../clients/jito.yaml)
- a builder that only needs flags: [`builders/jito/builder.yaml`](../builders/jito/builder.yaml)
- a builder with its own process: [`builders/gravity/`](../builders/gravity) if it is built from source,
  [`builders/harmonic/`](../builders/harmonic) if the client's release contains it

A builder file can hold:

| Key | Meaning |
|---|---|
| `default_client` | Client used when the host does not set `sv_client` |
| `clients` | Clients and versions it works with, such as `{jito: ">=4.5.0,<4.6.0"}` |
| `options` | Settings for `sv_builder_options`: `type`, `required`, `default`, `min`, `max`, `choices` |
| `clusters` | Values that differ between testnet and mainnet |
| `flags` | Validator flags; `"{name}"` takes an option or cluster value, `true` is a bare flag |
| `chrony` | Time settings the builder asks for, a file that replaces `/etc/chrony/chrony.conf` (a backup is kept) |
| `forbidden_flags` | Flags that must not be set with this builder |
| `tpu_modes` | Allowed values of `sv_tpu.mode` |
| `sidecar` | The process to run next to the validator: `source` to build or `binary` in the client's release, `config`, `flags`, start and stop commands |

If the sidecar changes the advertised TPU address, give it a `stop_post` command that restores
the validator's own. systemd runs it after a crash too.

A client file can also hold `forbidden_flags`, `extends`, the client it is based on, and `identify`, how `make migrate`
recognises it: the `client:` id that `--version` prints, and for a fork with the same id a `marker`,
a text that only its binary contains.

`make deploy DRYRUN=1` reports mistakes in these files, such as an unknown key or name. Add a case
to `tests/unit/test_resolver.py` when you contribute one.
