# sv-manager v2 design

sv-manager turns a clean Ubuntu server into a Solana validator and operates it afterwards.
It is an Ansible collection, `pointgroup.sv_manager`, driven by `make`.

## Configuration

A host needs an address, a cluster and a vote account. Everything else has a default.

```yaml
my-validator:
  ansible_host: 192.0.2.10
  sv_cluster: testnet
  sv_builder: jito
  sv_vote_account: <pubkey>
```

Two kinds of data file describe what can run. The roles contain no client or builder names.

- `clients/<name>.yaml`: where the validator binary comes from and the flags it always needs.
- `builders/<name>/builder.yaml`: compatible clients, conflicts, flags, options, and an
  optional sidecar process.

`sv_client_paths` and `sv_builder_paths` list the directories to search, so a private
repository adds its own without a fork. A builder names its default client; `sv_client` and
`sv_client_version` override it.

The resolver (`plugins/module_utils/resolver.py`) turns these files and the host's variables
into one plan: release, flags, sidecar. It rejects a bad combination, a misspelled `sv_` variable or a
mistake in a data file before anything changes on the server. A client version outside the tested
list needs `sv_allow_untested: true`.

## Bundles

`make deploy` never changes what a crash would restart. It writes a new bundle and points
`staged` at it:

```
/opt/sv-manager/
  releases/<client>-<version>-<sha>/  unpacked release, verified by sha256
  releases/builder-<name>-<commit>    compiled sidecar
  bundles/<id>/                    start.sh, environment, units, builder files
  staged  -> bundles/<id>
  current -> bundles/<id>          the only path systemd runs
  previous -> bundles/<id>         what ran before current
  rolled-back                      the id that `make rollback` left
```

The bundle id is a hash of its content, so an unchanged configuration gives the same bundle.
Only the first start, `make restart`, `make rollback`, `make upgrade` and `make migrate` move `current`.

`make rollback` restarts into `previous` the way `make restart` does, and points `staged` there too. Then
`make restart` refuses the bundle it left: an unchanged inventory and a routine `make deploy` would stage it
again. A change of settings gives another bundle; `-e sv_retry_rolled_back=true` tries the same one again.

`make deploy` ends by removing the bundles that neither `current`, `previous` nor the new `staged` point at, and the
releases that no kept bundle, no `sv-*` unit and no running process uses. The disk then holds at most three versions.

## Builds

A builder's sidecar and a client with `sv_patches` are compiled the same way, in a systemd unit of their own. It
outlives a broken connection, runs as the user `sv-build` without access to the keys, and is the first to go when
memory runs out. Next to a validator it uses few cores, and none that a thread has for itself.

A patched release starts from the official archive and replaces only the programs that the client's `source` names. Its
`<sha>` covers the archive, the commit, the build script and the patches, so bundles, restarts and
the way back need no special case. The preview tries the patches on the operator's machine with a partial fetch,
which downloads only the files they touch.

## Restart

`make restart` waits for 4000 slots without a leader slot (`sv_restart_idle_slots`), a healthy
validator and a healthy cluster. The waiting happens on the operator's machine: each attempt is
one short call, so stopping `make` cancels the restart and nothing on the host acts later. In the
same call that finds a good moment, the module moves `current` and asks the validator to exit. If
it refuses, `current` moves back.

A validator without a leader schedule to respect (unstaked, stopped or crash-looping) restarts at
once. The module refuses when a restart would change who votes: a running unstaked validator that
would boot staked, or a stopped staked one whose vote account is still moving.

## Fast start

A validator that exits through its own `exit` command saves its state, and the next start reads that instead of
unpacking a snapshot. `make restart` uses this command, and so does the unit's `ExecStop`, which covers
`systemctl stop` and a reboot. When `start.sh` finds a state saved in the last five minutes, it also skips the
search for peers with a snapshot. Each saved state gets one such try, so a node that crashes on it goes
back to the usual start, which may download a snapshot.

A client still rebuilds its accounts index, which takes a minute or more. An older release line often cannot read the
state of a newer one; `make restart` warns about that before it stops anything.

## Migration

`make migrate` hands the validator over from another systemd unit. The source is blocked with a
drop-in before it exits (`AssertPathExists` that never holds, and `Restart=no`), so neither a
crash nor a reboot can bring back a second validator. The target starts only after no process of
the source is left. `make migrate-back` is the same step in the other direction. `make deploy`
refuses a host where another validator runs or would start at boot.

## Identity

`make deploy` starts a validator only once, the first time. That start uses an unstaked identity
created on the host. `make activate` switches to the staked one after the validator has caught
up, and refuses unless it can prove that no other node votes with it: the cluster is advancing,
the vote account's last vote is not, and gossip shows the identity nowhere else. A failed check
counts as "unknown", and unknown means refuse.

After activation a restart keeps the staked identity, because a lone validator should recover
from a crash without help. Set `sv_resume_staked: false` for hosts that belong to a failover pair;
`make deploy` then makes them boot unstaked.

`make deploy` never exchanges the identity on a host for another one, unless `sv_replace_identity`
says so. Ubuntu's `needrestart` is told to leave the validator alone, as it would restart it after a
library update.

## Client families

Agave and its forks take flags; Firedancer takes a file and controls its processes in another way. A client file names its
`family`, and what differs lives in few places: the scripts in `roles/bundle/templates/<family>`, the check of the
settings in `roles/release/tasks/check_<family>.yml`, and the classes in `plugins/module_utils/identity.py`.

Facts of Firedancer 26.11 that shape its part:

- It publishes source only. The build is made for the processor it runs on.
- It starts as root, reserves its memory, then drops to `sv_user`. It saves no state, so a restart is a plain
  `systemctl restart` and loads a snapshot.
- It has no `getVoteAccounts`, `getRecentPerformanceSamples` or `getBlockProduction`. Those questions go to
  `sv_cluster_rpc`.
- `get-identity` and `set-identity` reach the running process through shared memory.
- It refuses to boot next to the vote history of another key without one of its own. For the unstaked key, `start.sh`
  creates an empty file, which means "never voted".
- It can hand its identity to another server by itself. sv-manager could not see that, so this is off and stays off.
- While it loads, its RPC accepts connections and answers none. `make restart` then goes on only if it runs unstaked or
  the vote account is silent.
- As root it opens files in the ledger and accounts directories and follows links there, by its own design. Somebody who
  took over `sv_user` could make it overwrite any file of the server.

A change of the family never boots staked, as nothing proves yet that one client goes on correctly with votes of the other.

## Hotswap

`make hotswap` moves the identity between two running validators. Three facts of Agave 4.5 shape it:

- `set-identity` answers before the voting thread has switched, so the old host may still vote. Only the line
  `set-identity: from <old> to <new>` in its log proves the switch, and only then is its vote history final.
- The client reads a vote history that it cannot parse as an empty one in the moment of the switch. The new host
  therefore compares the file it wrote.
- Without a vote history the client refuses an identity that has voted. `make activate` overrules that only after the
  account was silent and every slot it could have voted on is finalized.

The old host gets its boot link moved first, so a crash at any later point leaves it unstaked. It takes the identity
back only after a clear refusal of the new host. An unknown outcome stops the command. What the hosts vote for and with
which keys comes from the running processes; the inventory only names the candidates.

[Keep a second server ready](failover.md) describes the use.

The new host is made ready first: a process with all checks behind it waits at a named pipe for the vote history. After the
old host has stopped, one message over the open connection is all that is left. If nothing whole arrives within a minute
of the start, the process gives up, so a message that comes later has no effect. For 90 seconds
after the old host has stopped, `make activate` refuses there, because the new host may still go on. A process that
hangs for longer is beyond any deadline, so after an unknown outcome the message says to stop the new validator first.

Between clients of two families:

- Both write the same format. Agave records its votes. Firedancer records one slot, the end of the last leader window
  that it may have voted in, and Agave ignores everything up to there.
- `set-identity` of Firedancer answers after every part has switched, and leaves the final history in
  `vote_history-<identity>.bin.bak`. With a history it votes from the next leader window on; without one it takes the
  identity for one that never voted, so `make hotswap` never calls it that way.
- Checked with the code of Agave 4.5.2 and Firedancer 26.11.5: each reads the other's file, a damaged file is refused, and
  Agave casts no vote up to the recorded slot. Not checked: two real servers.

## Builders with a sidecar

One unit, `sv-builder.service`, runs any sidecar from the bundle. A builder that advertises
another TPU address restores the validator's own through `ExecStopPost`, which systemd runs
after a crash as well. `make builder-stop` stops the sidecar; the validator then builds blocks
with its own scheduler. The unit has `ConditionPathExists=!/var/lib/sv-builder/stop`, so the stop
lasts across `make restart` and a reboot, and a sidecar that stops itself for good can write the
same file. `make restart` compares the bundles: when only the sidecar's files differ, it restarts
the sidecar alone.

BAM needs no sidecar: the validator connects itself. `make builder-stop` turns that off in the
running validator and leaves its process id in `bam-stopped`, so that status tells a stop from a
failure; a validator started later has BAM on again. Whether it is connected comes from gossip:
jito-solana advertises the TPU of the BAM node only while it is connected. Firedancer reports it
in its metrics.

## Health checks

`make doctor` judges the report of `make status` together with the host and the vote account, and changes nothing.
A check that cannot be made counts as a failure, or an unreachable RPC would look like a healthy node.

Votes cost no transaction fees any more. Instead, each epoch starts by burning 0.8 SOL from every vote account.
One that cannot pay, or has no BLS key, is left out of the epoch after it. So `doctor` counts how many epochs the
balance lasts, without counting on income.

## Metrics

With `sv_metrics_url`, a host pushes its metrics, so no port is open and no database runs next to the validator.
`sv-exporter.service` reads the validator, and `sv-metrics.service` (Alloy) reads the exporter and the host and sends
both. The host sends numbers only; the limits are in `monitoring/alerts.yml`, where they can change without a deploy.

Both run as users of their own that cannot open the keys, in a slice with at most one CPU and 1 GB of memory. The
kernel gives them time only when nothing else wants it, and ends them first when memory runs out. `make deploy` sets
them up last and asks the receiver first, because a wrong token would otherwise only show as an empty dashboard.

## Disks

sv-manager formats only the devices listed in `sv_disks`, and never one that holds a file
system, a partition table or a mount.

## Safety defaults

- `ENV` defaults to testnet. Changing mainnet needs the code that `DRYRUN=1` ends with.
- SSH host keys are checked.
- Every `sv_` name in the inventory must be one that sv-manager knows.
- Secrets never appear on a command line.
- RPC and metrics listen on localhost.

## Tests

- Unit tests cover the resolver, the decisions of activation, restart, migration, status and doctor, and
  that the documents name only commands, variables and reasons that exist.
- Seventeen scenarios run against a stub validator in systemd containers of their own. A repeated
  deploy must change nothing.
- On an x86-64 runner, the real client binary must accept the rendered flags.
- Firedancer is compiled there and must accept the rendered files. It does not run, as that takes a real server.
- Before a release, a testnet server must go from clean Ubuntu to a caught-up node.

## Scope

The clients `agave`, `jito`, `allnodes-jito`, `allnodes-harmonic`, `firedancer` and `firebam`, and the builders
`native`, `jito`, `gravity`, `harmonic` and `bam`. Next: Rakurai.
