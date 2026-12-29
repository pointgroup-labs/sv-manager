# Take over an existing validator

`make migrate` moves a running Agave-based validator to sv-manager on the same server. It works
for sv-manager v1 and for a validator set up by hand, as long as systemd runs it. The ledger,
accounts and snapshots stay where they are, so nothing is downloaded again and the vote history
is kept. It refuses Firedancer, both as the old and as the new validator.

1. Add the host to the inventory and put its staked identity at `keys/<host>/identity.json`.
2. Compare, which changes nothing:

   ```shell
   make migrate NODE=my-validator DRYRUN=1
   ```

   The command reads the running process, not your old inventory. It prints everything that would
   change or disappear: the client and its version, XDP, flags, environment variables and the
   settings of the systemd unit that `sv_service` keeps. It also prints the inventory lines that
   keep them, except for the values of variables, which may be secrets. To change something on
   purpose, list it in `sv_migrate_accept`, for example
   `["--no-port-check", "RUST_LOG", "Nice", "client", "version", "xdp"]`.
3. Repeat step 2 until it passes, then switch:

   ```shell
   make migrate NODE=my-validator
   ```

sv-manager installs next to the running validator, waits for a gap between leader slots, blocks
the old service, stops its block builder's process if there is one, asks the old validator to exit
and starts the new one with the same identity. If systemd cannot start the new service, the old
one starts again.

## Go back

```shell
make migrate-back NODE=my-validator
```

Repeating either command is safe. If `make migrate` was interrupted while it switched,
`make migrate-back` starts the old service again.

Going back also works when the new validator keeps crashing. The old service and its files are never
deleted. Going back to an older client version can fail if that version cannot read the ledger.

## Limits

- Not yet supported: Firedancer, and validators with Rakurai. A validator with BAM needs `sv_builder: bam`;
  its old address becomes Jito's registry.
- Move one release at a time: migrate with the client version you run, then upgrade.
- Other settings of the old systemd unit, such as `ExecStartPre`, are reported, not copied.
- Other services and scripts that name the old service keep pointing at it. Check them first.
