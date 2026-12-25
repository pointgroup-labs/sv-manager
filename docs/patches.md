# Run a client with your own patches

Put a patch next to your inventory and name it for a host. `make deploy` compiles the client with it, on top of
the official release.

```
my-fleet/
  inventory/mainnet.yml
  patches/my-change.patch
```

```yaml
my-validator:
  sv_patches: [my-change]  # applied in this order
```

A patch is what `git diff` prints in a checkout of the client at the tag of the release you run. A patch that adds a
crate must also change `Cargo.lock`.

```shell
make deploy DRYRUN=1  # shows within seconds whether the patches apply, and compiles nothing
make deploy           # compiles and stages; the validator goes on
make restart          # switches to it
make status           # names the running version and its patches
```

The patched release sits next to the official one. To go back, remove the name from `sv_patches`, then run
`make deploy` and `make restart`.

Patches stay on your machine and the build host, and messages never quote them. Only `make deploy` and `make migrate`
need them, so somebody without the files can still restart, activate and hotswap. In a clone of sv-manager git ignores `patches/`; in
[your own private repository](private-repository.md) you can commit them.

## Where it compiles

By default on the validator's server. The build runs with idle priority. While a validator runs there, the build uses a
quarter of the CPU cores that no thread has for itself. It still shares memory bandwidth and
cache and the disk with the validator, so for a voting one name another server:

```yaml
sv_build_host: build-server  # from the inventory, or any that SSH knows
```

It needs x86-64, root access like the other hosts, and the same Ubuntu release as the validators or an older one.
It compiles each combination once, and all validators get the same programs.

The first build of Jito 4.5.2 took 9 minutes on 8 fast cores; next to a validator expect much longer. It needs 15 GB of free
disk space and uses about 5. A build goes on when the connection breaks or you press Ctrl-C;
repeat the command to pick it up. The log is in `/var/lib/sv-build/logs/`.

## A new version of the client

A patch may not apply to the next version. The preview then names the patch and the file, and nothing changes.
Rebase the patch, or keep the version with `sv_client_version`. A version that sv-manager has not tested also needs
`sv_client_commit`, the commit of its release tag.

A patch can break what the official release does right, including how it votes. sv-manager only checks that it applies,
compiles and accepts your flags, so try it on testnet first.
