"""Choose the order in which `make upgrade` restarts the hosts of each validator. Used on the controller."""

try:
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.pair import (
        Problem,
        choose_source,
        require_unstaked_boot,
    )
except ImportError:  # unit tests import the file directly
    from pair import Problem, choose_source, require_unstaked_boot


def order(found, vote_accounts, resume_staked, allow_untested):
    """Return `{host: {"role": ...}}` for the hosts in `found`, which come from the module `voter`.

    `vote_accounts` has the vote account of every host in the inventory, `resume_staked` and `allow_untested`
    the settings of each host in `found`. Roles: `spare` does not vote, `target` is the spare that takes the
    votes over from `source`, `alone` votes and has no spare. `activate` marks the host that `make activate`
    should start afterwards, because nobody will vote.
    """

    def votes(host):
        return bool(found[host]["identity"]) and found[host]["identity"] == found[host]["staked"]

    roles = {}
    for account in dict.fromkeys(vote_accounts[host] for host in found):
        hosts = [host for host in found if vote_accounts[host] == account]
        outside = [host for host, other in vote_accounts.items() if other == account and host not in found]
        if outside:
            has = "has" if len(outside) == 1 else "have"
            raise Problem(
                "needs_node",
                f"{' and '.join(outside)} also {has} the vote account {account}. "
                f"Upgrade all its hosts at once: NODE={','.join(hosts + outside)}",
            )
        silent = [host for host in hosts if found[host]["runs"] and not found[host]["identity"]]
        if silent:
            raise Problem(
                "not_safe",
                f"The validator on {' and '.join(silent)} runs but does not say which identity it uses. "
                "It may vote. Wait until it answers, or stop it",
            )
        voting = [host for host in hosts if votes(host)]
        if len(voting) > 1:
            identity = found[voting[0]]["identity"]
            raise Problem(
                "not_safe", f"{' and '.join(voting)} run {identity} at the same time. Stop one of them now."
            )
        if len(hosts) > 1:
            # Only the settings: the upgrade installs them before anything restarts.
            require_unstaked_boot({host: resume_staked[host] for host in hosts})
        spares = [host for host in hosts if host not in voting]
        spares.sort(key=lambda host: not found[host]["runs"])
        roles.update({host: {"role": "spare"} for host in spares})
        if not voting:
            roles[spares[0]]["activate"] = True
        elif spares:
            source, target = voting[0], spares[0]
            check_hotswap(target, {host: found[host] for host in hosts}, account, allow_untested[target])
            roles[source] = {"role": "source", "to": target}
            roles[target] = {"role": "target", "from": source}
        else:
            roles[voting[0]] = {"role": "alone"}
            if not resume_staked[voting[0]]:  # it comes back unstaked
                roles[voting[0]]["activate"] = True
    return roles


def check_hotswap(target, found, account, allow_untested):
    """Refuse now what the hotswap would refuse after the restart of `target`, as far as the hosts show it."""
    here = found[target]
    if not here["identity"] or here["identity"] != here["unstaked"] or here["votes_for"] != account:
        return  # the restart changes that, and the hotswap checks it then
    # The upgrade installs the identity link that the settings ask for.
    hosts = {host: {**one, "boots_staked": False} for host, one in found.items()}
    others = {host: one for host, one in hosts.items() if host != target}
    choose_source(target, hosts[target], others, account, dict.fromkeys(hosts, False), allow_untested)
