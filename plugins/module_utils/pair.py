"""Decide from which host a validator may take the voting identity. Used on the controller."""


class Problem(Exception):
    """The hotswap cannot start. `refusal` is a reason of docs/agents.md."""

    def __init__(self, refusal, message):
        super().__init__(message)
        self.refusal = refusal


def require_unstaked_boot(boots_staked):
    """Refuse a pair in which a host may boot staked, which `boots_staked` tells for each host."""
    hosts = sorted(host for host, staked in boots_staked.items() if staked)
    if hosts:
        raise Problem(
            "invalid_settings",
            f"Set `sv_resume_staked: false` for {' and '.join(hosts)} and run `make deploy` there. "
            "Otherwise a host that lost the identity could boot with it later.",
        )


def choose_source(name, here, others, vote_account, resume_staked, allow_untested=False):
    """Return the host in `others` that votes now, or None if `name` votes itself.

    `here` and the values of `others` come from the module `voter`. `resume_staked` has each host's setting.
    """
    identity = here["identity"]
    if identity is None:
        raise Problem("restart_first", f"No validator answers on {name}. Run `make deploy` there first.")
    if here["votes_for"] != vote_account:
        raise Problem(
            "restart_first",
            f"The validator on {name} runs with vote account {here['votes_for']}. Run `make restart` there.",
        )
    silent = sorted(host for host, other in others.items() if other["runs"] and other["identity"] is None)
    if silent:
        raise Problem(
            "not_safe",
            f"The validator on {' and '.join(silent)} runs but does not say which identity it uses. "
            "It may vote. Wait until it answers, or stop it",
        )
    voting = sorted(host for host, other in others.items() if other["identity"] == here["staked"])
    if len(voting) > 1 or (voting and identity == here["staked"]):
        hosts = " and ".join(voting if identity != here["staked"] else [name, *voting])
        raise Problem("not_safe", f"{hosts} run {here['staked']} at the same time. Stop one of them now.")
    if identity == here["staked"]:
        return None
    if identity != here["unstaked"]:
        raise Problem(
            "restart_first",
            f"The validator on {name} runs {identity}, which is not its unstaked identity. "
            "Run `make restart` there first.",
        )
    if not voting:
        raise Problem(
            "nobody_votes",
            f"None of {', '.join(sorted(others))} runs {here['staked']}. If nobody votes, use "
            f"`make activate` for {name}, which proves that first.",
        )

    source, there = voting[0], others[voting[0]]
    everyone = {name: here, **others}
    unproven = sorted(host for host in (name, source) if not everyone[host]["proven"])
    if unproven and not allow_untested:
        raise Problem(
            "unsuitable_host",
            f"{' and '.join(unproven)} runs Firedancer, whose votes have not moved between real servers yet. "
            "Try it on testnet with `sv_allow_untested: true`. Or stop the validator on "
            f"{source} with `systemctl disable --now sv-validator` and run `make activate` for {name}.",
        )
    require_unstaked_boot({host: resume_staked[host] or everyone[host]["boots_staked"] for host in everyone})
    if there["votes_for"] != vote_account:
        raise Problem(
            "unsuitable_host",
            f"The validator on {source} votes for {there['votes_for']} instead.",
        )
    if {here.get("genesis"), there.get("genesis")} - {None, here.get("genesis")}:
        raise Problem("unsuitable_host", f"{name} and {source} run on different clusters.")
    if there["unstaked"] in (None, here["unstaked"]):
        raise Problem("unsuitable_host", f"{source} has no unstaked identity of its own.")
    missing = set(there["voters"]) - set(here["voters"])
    if missing:
        raise Problem(
            "unsuitable_host",
            f"{name} lacks the --authorized-voter {', '.join(sorted(missing))} of {source}.",
        )
    if not there["history"]:
        raise Problem("unsuitable_host", f"{source} has no vote history to hand over, so it may not vote.")
    if not there["confirms"]:
        raise Problem(
            "unsuitable_host",
            f"The log of {source} would not tell when voting has stopped. Its version may be unsupported, "
            "or RUST_LOG hides warnings of `agave_votor`.",
        )
    return source
