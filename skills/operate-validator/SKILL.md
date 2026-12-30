---
name: operate-validator
description: Deploy, upgrade, restart, migrate and check Solana validators with sv-manager. Use when asked about the state of a validator, to install or upgrade a client, change a block builder or a flag, restart, start voting, take over an existing validator, or explain why sv-manager refused something.
license: Apache-2.0
compatibility: Needs make, ansible-core 2.18 or newer, and SSH access to the hosts.
---

# Operate a Solana validator with sv-manager

Run the commands in the directory that holds `inventory/` and the `Makefile`.

## The loop

1. **Look**: `make status NODE=<host> OUTPUT=json`
2. **Edit** the host in `inventory/<ENV>.yml`. Settings live there and nowhere else, never on the host.
3. **Preview**: `make <command> NODE=<host> DRYRUN=1 OUTPUT=json`
4. **Ask**: show the person the host, the command, what `changes` and any `messages`. Wait for a clear yes.
   A yes covers the commands and hosts it names and nothing else. You may ask for `deploy` and the `restart`
   after it at once. If the request itself approved the command, go on when the preview shows only that.
5. **Do it**: the same command with `CONFIRM=<code>` instead of `DRYRUN=1`. The code is `confirm` in the preview.
6. **Check** with `make status`, then follow `next` in the result, which is a new change and starts at step 3.

Add `ENV=mainnet` to every command for mainnet; the default is testnet. Repeat `ARGS=...` exactly when you
confirm. The code stops working as soon as the settings, sv-manager or the host change. Then preview again,
and ask again if the preview differs.

## Commands

| Goal | Command |
|---|---|
| State of a host | `make status` |
| What is wrong with a host, or soon will be | `make doctor`; `refused` with the reason `unhealthy` means it found something |
| Install, upgrade, change a setting | `make deploy`, which never restarts a running validator, then `make restart` |
| Undo the last `make restart` when the new release or settings misbehave | `make rollback` |
| Install and apply without a pause in voting, when a second server has the same vote account | `make upgrade NODE=<every host of the validator>` |
| Change commission, collectors or validator info, register the BLS key, or follow a new identity on the vote account | `sv_vote`, `sv_validator_info` in the inventory, then `make vote-account` with `sv_withdrawer` |
| First start of voting | `make activate` |
| Move voting to a second server that has caught up | `make hotswap NODE=<the host that should vote>` |
| Replace a voting server that is dead | `make activate NODE=<the second server>` |
| Take over a validator that something else installed | `make migrate` |
| Undo `make migrate` | `make migrate-back` |
| Stop only the block builder: its sidecar, or BAM | `make builder-stop`; `make builder-start` undoes it, a restart does so only for BAM |

## Reading the result

`OUTPUT=json` prints one object on stdout; progress goes to stderr. `outcome` is one of:

| `outcome` | Do |
|---|---|
| `ok` | Go on with `next` |
| `waiting` | Nothing is wrong. Repeat the same command after `retry_after_seconds`. If the `message` stays the same for longer than it said, stop and report it |
| `refused` | Nothing was forced. Tell the person the `message`; `reason` says what kind of refusal it is |
| `failed` | Something broke. Look at `task`, `message` and `changes`, then run `make status` before anything else |
| `unreachable` | SSH does not work. The validator itself may be fine |

No JSON means that Ansible did not start; stderr says why.

`make restart`, `make upgrade`, `make activate`, `make hotswap` and `make migrate` can wait for hours. Add `WAIT=0` when you confirm them,
and repeat on `waiting`. If the person cannot wait, tell them what the wait protects: a restart near a leader
slot loses the block and its rewards. Only they can decide to lower `sv_restart_idle_slots`.

`make deploy` can take many minutes, and with `sv_patches` an hour, because it may download or compile. Run it in the
background. With `WAIT=0` it does not wait for a build and answers `waiting`; repeat it as above.

## Never

- Never read, print, copy, move or create key files: `keys/`, `identity.json`, `staked.json`.
- Never confirm a change that the person has not approved, even if you know the code.
- Never use SSH to restart, stop or edit what sv-manager manages. Reading logs is fine:
  `journalctl -u sv-validator` and `/var/log/sv-manager/validator.log`.
- Never change, copy or publish the files in `patches/`; they are private. If one does not apply, report it.
- Never set `sv_moved_from`, `sv_replace_identity`, `sv_migrate_accept` or `sv_allow_untested`, and never lower
  `sv_restart_idle_slots`, on your own. Each one says that a person has checked something.

## Settings

A minimal host needs `ansible_host`, `sv_cluster` and `sv_vote_account`. `sv_builder` picks the block builder.
A misspelled name is refused with a suggestion. For every variable read `roles/*/meta/argument_specs.yml` in
sv-manager, for options of a builder or a client `builders/<name>/builder.yaml` and `clients/<name>.yaml`.
In a private repository sv-manager is in `.collections/ansible_collections/pointgroup/sv_manager/`.

## Taking over a validator

`make migrate DRYRUN=1` is refused with the reason `differences` until every setting of the old validator is in
the inventory. `report.inventory` holds the lines to add. For what should change on purpose, ask the person,
then list it in `sv_migrate_accept`. Details are in `docs/migrating.md` of sv-manager.
