# AI agents and programs

Any agent that can run a shell can operate validators with the same `make` commands as you.
[`AGENTS.md`](../AGENTS.md) holds the rules, and the skill
[`operate-validator`](../skills/operate-validator/SKILL.md) the procedure, in the open
[Agent Skills](https://agentskills.io) format.

## What limits an agent

**SSH access is the real limit.** The rules ask an agent to wait for your approval, and the confirmation code
makes sure that what runs is what was previewed. Neither can stop an agent that confirms its own preview. So
choose one of these:

- Let the agent work on testnet, and keep the SSH key for mainnet out of its reach.
- Make your agent ask before it runs a command with `CONFIRM=`. Most agents have such a permission setting.
- Give the agent only the preview, and run the confirmed command yourself.

Keep `keys/` unreadable for the agent if you can. sv-manager reads the directory only for `make deploy`,
`make migrate`, `make vote-account` and their previews, and never prints a key. A Ledger as `sv_withdrawer` keeps a
person in every change of commission or collectors: each step waits until someone approves it on the device.

## Output

`OUTPUT=json` prints one object on stdout and progress on stderr:

```json
{
  "schema": 1,
  "command": "deploy",
  "dry_run": true,
  "outcome": "ok",
  "confirm": "3f9c2a71be",
  "hosts": {
    "my-validator": {
      "outcome": "ok",
      "changes": [{"task": "Write the launch files", "diff": "..."}],
      "messages": [],
      "next": "Nothing changed so far. To do exactly this, repeat the command with CONFIRM=3f9c2a71be instead of DRYRUN=1."
    }
  }
}
```

| Field | Meaning |
|---|---|
| `outcome` | `ok`, `waiting`, `refused`, `failed`, `unreachable` or `not_run`; at the top the worst of all hosts |
| `confirm` | The code of a successful preview |
| `changes` | What changed, or would change in a preview, with a `diff` where there is one |
| `messages`, `next` | What a person would read, and the next step |
| `reason`, `message`, `task` | Why a host stopped, and where |
| `retry_after_seconds` | When to repeat a command that is `waiting` |
| `report` | `make status`: the state. `make doctor`: the state and `checks`, each with a `level` (`ok`, `warning`, `problem`, `unknown`) and a `message`. `make migrate`: `differences`, `notes` and the `inventory` lines that keep them |

New fields may appear; `schema` changes when a field is renamed or removed. `make` exits with 0 only if every host
is `ok`. `not_run` means that nothing ran on the host. Do not add `-v` to `ARGS`: its output would
break the JSON.

## Reasons

| `reason` | Meaning |
|---|---|
| `needs_node` | The inventory has several hosts, name one; `make upgrade` needs every host of the validator |
| `needs_confirm` | A change on mainnet needs a preview first |
| `plan_changed` | The code belongs to another change; preview again |
| `invalid_settings` | The inventory has a mistake |
| `unsuitable_host` | The server lacks something, or another validator runs there |
| `not_deployed` | `make deploy` has to run first |
| `nothing_to_roll_back` | No other bundle has run on this host |
| `rolled_back` | `make rollback` left this bundle; change the settings first |
| `not_migrated` | There is no migration to undo |
| `restart_first` | The validator still runs with older settings |
| `other_identity` | The key in `keys/` is not the one in use |
| `differences` | A migration would lose settings |
| `unhealthy` | `make doctor` found a problem, or could not make a check |
| `wait` | Not a good moment yet |
| `nobody_votes` | `make hotswap` found no host to take the identity from; `make activate` may be right |
| `not_safe` | Another node may vote with this identity, or that cannot be ruled out |
| `old_cli` | The `solana` CLI on this machine cannot change a vote account under Alpenglow; it needs 4.1 or newer |
| `no_vote_account` | The cluster has no vote account at `sv_vote_account` |
| `needs_withdrawer` | A change of the vote account needs `sv_withdrawer` |
| `wrong_withdrawer` | `sv_withdrawer` is not the withdrawer of the vote account |
| `bad_collector` | The vote program would not take this collector |
| `not_on_cluster` | The cluster has not activated what the setting needs |

## Confirmation codes

`DRYRUN=1` ends with a code for this command, these hosts, their settings, this version of sv-manager and the
state of the servers: which machine it is, what is installed, which identity boots and which validator service runs.
For `make vote-account` it is the state of the vote account on the cluster. `make upgrade` and `make migrate` install
before they wait, so for them it is only the machine and the services that run: after `waiting`, the same code goes on.
`CONFIRM=<code>` runs only if all of that is still the same, so a code works for one change and cannot repeat it;
a repeat of `make upgrade` finds nothing left to do.
Mainnet requires a code; on testnet it is optional.

With `NODE=all` one code covers all hosts. If some of them have changed and others are `waiting`, preview again for
the rest.
