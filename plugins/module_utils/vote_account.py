"""Bring a vote account in line with the inventory. Used on the controller, which holds the keys:
the withdrawer signs there, from a keypair file or a Ledger, and never reaches a server."""

import base64
import json
import os
import re
import shlex
import time

try:
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import rpc
except ImportError:  # unit tests import the file directly
    from solana import rpc

ADDRESS = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
VOTE_PROGRAM = "Vote111111111111111111111111111111111111111"
SYSTEM_PROGRAM = "11111111111111111111111111111111"
CONFIG_PROGRAM = "Config1111111111111111111111111111111111111"
FEATURE_PROGRAM = "Feature111111111111111111111111111111111111"
VALIDATOR_INFO = "Va1idator1nfo111111111111111111111111111111"
# SIMD-0123. Until the cluster activates it, the vote program refuses a commission on block revenue.
BLOCK_REVENUE_SHARING = "BSJU9mabq6RAZb9cYsunqts1LfZ4Fp9GDAZxFWwevumX"
KINDS = {"inflation_rewards": "inflation-rewards", "block_revenue": "block-revenue"}
NAMES = {"inflation_rewards": "inflation rewards", "block_revenue": "block fees"}
GOES = {"inflation_rewards": "The commission on inflation rewards goes", "block_revenue": "Block fees go"}
# Our name: the name on the cluster, the CLI's option and its limit in bytes (agave validator_info.rs).
INFO = {
    "name": ("name", None, 80),
    "website": ("website", "-w", 80),
    "icon_url": ("iconUrl", "-i", 80),
    "details": ("details", "-d", 300),
}
MAX_INFO = 576 - 8  # the JSON after its length
IDENTITY, WITHDRAWER = "{identity}", "{withdrawer}"
INSTALL = 'sh -c "$(curl -sSfL https://release.anza.xyz/stable/install)"'
# What a CLI needs to change a vote account under Alpenglow; Anza names 4.1 as the first that has it.
NEEDED = [
    (["solana", "vote-update-commission-bps", "--help"], ""),
    (["solana", "vote-update-commission-collector", "--help"], ""),
    (["solana", "vote-authorize-voter-checked", "--help"], "--use-v2-instruction"),
    (["solana-keygen", "bls_pubkey", "--help"], ""),
]


class Problem(Exception):
    """Nothing can change. `refusal` is a reason of docs/agents.md."""

    def __init__(self, refusal, message):
        super().__init__(message)
        self.refusal = refusal


class Failed(Exception):
    """A command failed after the changes before it were made."""


def check_settings(vote, info, withdrawer):
    """Return a problem for every setting that cannot work."""
    problems = [f"sv_vote.{name} is unknown" for name in sorted(set(vote) - set(fields()))]
    problems += [f"sv_validator_info.{name} is unknown" for name in sorted(set(info) - set(INFO))]
    for kind in KINDS:
        bps = vote.get(f"{kind}_commission_bps")
        # Ansible hands over a subclass of int.
        if bps is not None and (not isinstance(bps, int) or isinstance(bps, bool) or not 0 <= bps <= 10000):
            problems.append(f"sv_vote.{kind}_commission_bps must be 0 to 10000 basis points, got {bps!r}")
        collector = vote.get(f"{kind}_collector")
        if (
            collector is not None
            and collector not in ("vote_account", "identity")
            and not ADDRESS.fullmatch(str(collector))
        ):
            problems.append(
                f"sv_vote.{kind}_collector must be an address, vote_account or identity, got {collector!r}"
            )
    for name, (_, _, limit) in INFO.items():
        value = info.get(name)
        if value is not None and (not isinstance(value, str) or len(value.encode()) > limit):
            problems.append(f"sv_validator_info.{name} must be text of at most {limit} bytes")
        elif (
            name in ("website", "icon_url") and value is not None and not re.fullmatch(r"https?://\S+", value)
        ):
            problems.append(f"sv_validator_info.{name} must start with http:// or https://")
    if info and not info.get("name"):
        problems.append("sv_validator_info needs a name")
    elif len(json.dumps(published(info), ensure_ascii=False, separators=(",", ":")).encode()) > MAX_INFO:
        problems.append(f"sv_validator_info is longer than the {MAX_INFO} bytes that the cluster keeps")
    if (
        withdrawer
        and not withdrawer.startswith("usb://")
        and not os.path.isfile(os.path.expanduser(withdrawer))
    ):
        problems.append(
            f"sv_withdrawer must be a keypair file on this machine or usb://ledger, got {withdrawer}"
        )
    return problems


def fields():
    return [f"{kind}_{what}" for kind in KINDS for what in ("commission_bps", "collector")]


def published(info):
    """The validator info as the cluster keeps it."""
    return {INFO[name][0]: value for name, value in info.items() if name in INFO and value is not None}


def check_cli(run):
    """Refuse a CLI that would send instructions the cluster no longer takes."""
    for argv, text in NEEDED:
        code, output = run(argv)
        if code != 0 or text not in output:
            code, version = run(["solana", "--version"])
            have = version.strip() if code == 0 else "No solana CLI"
            raise Problem(
                "old_cli",
                f"{have} on this machine cannot change a vote account under Alpenglow. "
                f"Install Agave's CLI 4.1 or newer: {INSTALL}",
            )


def read_vote(url, vote_account, call=rpc):
    """Return what the cluster knows of the vote account, as `wanted` names it."""
    answer = call(
        url, "getAccountInfo", [vote_account, {"encoding": "jsonParsed", "commitment": "confirmed"}]
    )
    account = answer["value"] or {}
    parsed = account.get("data") if isinstance(account.get("data"), dict) else {}
    if account.get("owner") != VOTE_PROGRAM or parsed.get("parsed", {}).get("type") != "vote":
        raise Problem(
            "no_vote_account",
            f"The cluster has no vote account {vote_account}. Create it with `solana create-vote-account`, "
            "with a withdrawer that is not the identity.",
        )
    info = parsed["parsed"]["info"]
    epoch = call(url, "getEpochInfo", [{"commitment": "confirmed"}])["epoch"]
    voters = sorted(info["authorizedVoters"], key=lambda entry: entry["epoch"])
    now = [entry for entry in voters if entry["epoch"] <= epoch] or voters
    chain = {
        "epoch": epoch,
        "node": info["nodePubkey"],
        "withdrawer": info["authorizedWithdrawer"],
        "voter": now[-1]["authorizedVoter"],
        "next_voter": voters[-1]["authorizedVoter"],
        # A new voter counts from the epoch after the leader schedule's, two ahead on every real cluster.
        # The vote program takes one such change per epoch.
        "voter_locked": voters[-1]["epoch"] >= epoch + 2,
        "bls": info.get("blsPubkeyCompressed"),
    }
    for name in fields():
        chain[name] = info.get(re.sub(r"_(\w)", lambda match: match.group(1).upper(), name))
    return chain


def read_info(url, identity, call=rpc):
    """Return the validator info that the identity signed, or {}."""
    filters = [
        {"memcmp": {"offset": 1, "bytes": VALIDATOR_INFO}},
        {"memcmp": {"offset": 34, "bytes": identity}},
    ]
    accounts = call(
        url, "getProgramAccounts", [CONFIG_PROGRAM, {"encoding": "jsonParsed", "filters": filters}]
    )
    for account in accounts:
        data = account["account"]["data"]
        info = data.get("parsed", {}).get("info", {}) if isinstance(data, dict) else {}
        if info.get("keys", [{}])[1:2] == [{"pubkey": identity, "signer": True}]:
            return info.get("configData", {})
    return {}


def is_active(url, feature, call=rpc):
    account = call(url, "getAccountInfo", [feature, {"encoding": "base64"}])["value"]
    return (
        bool(account)
        and account["owner"] == FEATURE_PROGRAM
        and base64.b64decode(account["data"][0])[:1] == b"\1"
    )


def check_collector(url, address, vote_account, call=rpc):
    if address == vote_account:
        return
    account = call(url, "getAccountInfo", [address, {"encoding": "base64"}])["value"]
    rent = call(url, "getMinimumBalanceForRentExemption", [account["space"] if account else 0])
    if not account or account["owner"] != SYSTEM_PROGRAM or account["lamports"] < rent:
        raise Problem(
            "bad_collector",
            f"{address} cannot collect a commission. The vote program takes the vote account itself, or an "
            f"account of the system program that holds at least {rent / 1e9:g} SOL.",
        )


def wanted(vote, info, vote_account, identity, bls, chain):
    """What the vote account should hold. None leaves a field as it is."""
    names = {"vote_account": vote_account, "identity": identity}
    want = {"node": identity, "voter": identity, "bls": bls, "info": published(info) or None}
    for name in fields():
        want[name] = names.get(vote.get(name), vote.get(name))
    if want["block_revenue_collector"] is None and chain["block_revenue_collector"] == chain["node"]:
        # The cluster's default. Since SIMD-0232 a new identity no longer takes it along.
        want["block_revenue_collector"] = identity
    return want


def percent(bps):
    return f"{bps / 100:g} %"


def plan(chain, want, vote_account, info_now):
    """Return the steps from the cluster's state to the wanted one, each with the arguments of `solana`."""
    epoch, steps = chain["epoch"], []
    known = {chain["node"]: f"identity {chain['node']}", want["node"]: f"identity {want['node']}"}
    known[vote_account] = "the vote account"

    def add(field, after, text, *args, before=None):
        before = chain.get(field) if before is None else before
        steps.append({"change": [field, before, after], "text": text, "args": list(args)})

    if chain["node"] != want["node"]:
        text = f"Give the vote account to identity {want['node']}"
        text += f"; {chain['node']} keeps its leader slots until epoch {epoch + 2}"
        add("node", want["node"], text, "vote-update-validator", vote_account, IDENTITY, WITHDRAWER)
    if (chain["next_voter"], chain["bls"]) != (want["voter"], want["bls"]):
        if chain["next_voter"] == want["voter"]:
            text = f"Register the BLS key of identity {want['voter']}"
        else:
            text = f"Let identity {want['voter']} vote with its BLS key from epoch {epoch + 2}"
        # The voter of this epoch may sign for itself; another voter needs the withdrawer.
        authority = IDENTITY if chain["voter"] == want["voter"] else WITHDRAWER
        args = ["vote-authorize-voter-checked", vote_account, authority, IDENTITY, "--use-v2-instruction"]
        add("voter", [want["voter"], want["bls"]], text, *args, before=[chain["next_voter"], chain["bls"]])
    for kind, option in KINDS.items():
        starts = f", from epoch {epoch + (1 if kind == 'inflation_rewards' else 2)}"
        bps, now = want[f"{kind}_commission_bps"], chain[f"{kind}_commission_bps"]
        if bps is not None and bps != now:
            text = f"Commission on {NAMES[kind]}: {percent(now)} → {percent(bps)}{starts}"
            add(
                f"{kind}_commission_bps",
                bps,
                text,
                "vote-update-commission-bps",
                vote_account,
                option,
                str(bps),
                WITHDRAWER,
            )
        collector, now = want[f"{kind}_collector"], chain[f"{kind}_collector"]
        if collector is not None and collector != now:
            text = f"{GOES[kind]} to {known.get(collector, collector)} instead of {known.get(now, now)}"
            text += starts if kind == "block_revenue" else ""
            add(
                f"{kind}_collector",
                collector,
                text,
                "vote-update-commission-collector",
                vote_account,
                option,
                collector,
                WITHDRAWER,
            )
    if want["info"] is not None and want["info"] != info_now:
        args = ["validator-info", "publish", want["info"]["name"]]
        for key, option, _ in INFO.values():
            if option and key in want["info"]:
                args += [option, want["info"][key]]
        text = ", ".join(f"{key} {value!r}" for key, value in want["info"].items())
        add("info", want["info"], f"Publish the validator info: {text}", *args, before=info_now)
    return steps


def check_steps(chain, steps, url, vote_account, withdrawer, withdrawer_key, call=rpc):
    """Refuse steps that the cluster would refuse, or that lack their signer."""
    fields = [step["change"][0] for step in steps]
    if "voter" in fields and chain["voter_locked"]:
        raise Problem(
            "wait",
            f"the voter of {vote_account} changed in this epoch, {chain['epoch']}, and the vote program "
            f"takes the next change in epoch {chain['epoch'] + 1}. Repeat then.",
        )
    if "block_revenue_commission_bps" in fields and not is_active(url, BLOCK_REVENUE_SHARING, call):
        raise Problem(
            "not_on_cluster",
            "this cluster has not activated SIMD-0123, and until it does the vote program refuses "
            "a commission on block revenue. Leave sv_vote.block_revenue_commission_bps out for now.",
        )
    for step in steps:
        if step["change"][0].endswith("_collector"):
            check_collector(url, step["change"][2], vote_account, call)
    signed = needs_withdrawer(steps)
    if signed and not withdrawer:
        raise Problem(
            "needs_withdrawer",
            f"the withdrawer {chain['withdrawer']} has to sign: {'; '.join(s['text'] for s in signed)}. "
            "Name its keypair on this machine or a Ledger, such as ARGS='-e sv_withdrawer=usb://ledger'. "
            "It never goes to a server.",
        )
    if signed and (key := withdrawer_key()) != chain["withdrawer"]:
        raise Problem(
            "wrong_withdrawer",
            f"sv_withdrawer is {key}, the withdrawer of {vote_account} is {chain['withdrawer']}.",
        )


def needs_withdrawer(steps):
    return [step for step in steps if WITHDRAWER in step["args"]]


def command(step, url, identity, withdrawer):
    """The CLI's command. The identity pays the fees and signs as the default keypair."""
    args = [{IDENTITY: identity, WITHDRAWER: withdrawer}.get(arg, arg) for arg in step["args"]]
    return ["solana", "--url", url, "--keypair", identity, "--commitment", "confirmed", *args]


def apply(steps, url, identity, withdrawer, run, show):
    for done, step in enumerate(steps):
        argv = command(step, url, identity, withdrawer)
        if WITHDRAWER in step["args"] and withdrawer.startswith("usb://"):
            show(f"{step['text']}. Approve it on the Ledger.")
        code, output = run(argv)
        if code != 0:
            tail = output.strip()[-600:]
            raise Failed(f"{done} of {len(steps)} changes are done. `{shlex.join(argv)}` failed: {tail}")


def settled(read, attempts=15, sleep=time.sleep):
    """Return the steps that remain once the cluster shows the changes; an RPC may lag a few seconds."""
    left = read()
    for _ in range(attempts - 1):
        if not left:
            break
        sleep(2)
        left = read()
    return left
