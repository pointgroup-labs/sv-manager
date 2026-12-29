# Keep a second server ready

Two servers can stand behind one validator identity: one votes, the other follows the chain unstaked. Then an upgrade
costs seconds without votes instead of minutes, and a dead server is replaced at once. One of them may run Firedancer, see
the [README](../README.md#firedancer).

## Set up the pair

Give both hosts the same vote account and forbid both to boot with the staked identity:

```yaml
my-validator:
  hosts:
    my-validator-a: {ansible_host: 192.0.2.10}
    my-validator-b: {ansible_host: 192.0.2.11}
  vars:
    sv_vote_account: "<vote account address>"
    sv_resume_staked: false
```

Put the same staked identity at `keys/<host>/identity.json` for both, run `make deploy` for each, and `make activate`
for the one that should vote.

With `sv_resume_staked: false` a validator that crashes comes back without voting until you run `make activate` or
`make hotswap`. That is the price: a server that returns after a failover must not start to vote by itself.

## Upgrade without a pause

```shell
make upgrade NODE=my-validator      # the group; or NODE=my-validator-a,my-validator-b
```

It installs on both hosts, then

1. restarts the host that does not vote and waits until it has caught up;
2. moves voting there, as `make hotswap` does;
3. restarts the host that voted.

Voting stays where it moved; `make hotswap NODE=my-validator-a` moves it back. A host that runs what is staged already is
left out, so after an interruption the same command goes on where it stopped. What the hotswap would refuse is refused
before anything restarts, and `DRYRUN=1` shows the changes of both hosts and this order.

`NODE` has to name every host with the vote account. With `NODE=all` every validator of the inventory goes through these
steps together: first all hosts that do not vote, then each hotswap, then the hosts that voted.

## Move voting

```shell
make hotswap NODE=my-validator-b
```

`NODE` is the host that should vote from now on. sv-manager finds the other one: it asks the validators of all hosts
with this vote account which identity they run. The hotswap

1. waits until the new host has caught up and no leader slot is near;
2. makes the old host boot unstaked, switches its identity, and waits until its log confirms that voting has stopped;
3. copies the vote history, so that the new host cannot contradict votes already cast;
4. switches the identity on the new host and waits for its first vote.

The new host does everything slow before step 2 and then only waits for the vote history, so the gap without
votes stays under a second if a round trip from your computer to the servers takes less than 200 ms. That was measured with stub
validators, not yet on real servers. The command ends with the measured time. Firedancer adds up to four slots, as it always waits for the next leader window.

If the new host refuses, the old one votes again. If it cannot be known whether the new host votes, nothing else happens
and the message says what to check. `DRYRUN=1` checks both hosts first.

## When the voting server is dead

```shell
make activate NODE=my-validator-b
```

This proves that nobody votes: the vote account has to stay silent, and the slots it could have voted on have to be
finalized. Gossip may still show the dead server; the message then tells you how to confirm that it is off.
