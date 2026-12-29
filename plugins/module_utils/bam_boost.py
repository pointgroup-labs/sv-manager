"""Claim the BAM Boost of the staked identity with Jito's own program, for every epoch still open.

sv-bam-boost.timer runs a copy daily, as the validator's user, next to a copy of solana.py.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

try:
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import RpcError, rpc
except ImportError:  # the copy on the host
    from solana import RpcError, rpc

# Jito lists the current epoch, claimable at once, and the 20 before it. The oldest of those may be taken back
# already, so it is left out.
OPEN_EPOCHS = 20
CLAIMED = "already been claimed"


def fetch_tree(url):
    """Return the tree's entries, or None while it is not published."""
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def claim_open(staked, epoch, trees, claim, fetch=fetch_tree):
    """Claim each open epoch whose tree lists `staked`; return what happened to each."""
    results = []
    for number in range(epoch - OPEN_EPOCHS + 1, epoch + 1):
        # The program panics for an identity that the tree does not list.
        listed = fetch(trees.format(epoch=number)) or []
        amount = next((e["amount"] for e in listed if e["pubkey"] == staked), None)
        if amount is None:
            continue
        code, output = claim(number)
        status = "claimed" if code == 0 else "done" if CLAIMED in output else "failed"
        results.append({"epoch": number, "lamports": amount, "status": status})
        if status == "failed":
            results[-1]["error"] = output.strip()[-300:]
    return results


def unclaimed(state):
    """Return (epochs, lamports, age of the oldest) that failed claims left, or None for a spare."""
    if not state.get("voting"):
        return None
    failed = [e for e in state["epochs"] if e["status"] == "failed"]
    oldest = min((e["epoch"] for e in failed), default=state["epoch"])
    return len(failed), sum(e["lamports"] for e in failed), state["epoch"] - oldest


def main(argv=None):
    parser = argparse.ArgumentParser()
    for name in ("cli", "keypair", "staked", "rpc", "cluster", "program", "trees", "state"):
        parser.add_argument(f"--{name}", required=True)
    args = parser.parse_args(argv)

    def claim(epoch):
        done = subprocess.run(
            [args.cli, "bam-boost", "merkle-distributor", "claim", "--network", args.cluster,
             "--epoch", str(epoch), "--rpc-url", args.rpc, "--signer", args.keypair,
             "--commitment", "confirmed", "--jito-bam-boost-program-id", args.program],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        return done.returncode, done.stdout + done.stderr

    try:
        # Only where the staked identity votes now; a spare would compete with it.
        state = {"time": int(time.time()), "voting": rpc(args.rpc, "getIdentity")["identity"] == args.staked}
        if state["voting"]:
            state["epoch"] = rpc(args.rpc, "getEpochInfo")["epoch"]
            trees = args.trees.replace("{cluster}", args.cluster)
            state["epochs"] = claim_open(args.staked, state["epoch"], trees, claim)
    except (RpcError, OSError, ValueError) as error:
        sys.exit(f"BAM Boost: {error}")
    with open(f"{args.state}.new", "w") as file:
        os.fchmod(file.fileno(), 0o644)
        json.dump(state, file)
    os.replace(f"{args.state}.new", args.state)
    failed = [e for e in state.get("epochs", []) if e["status"] == "failed"]
    for entry in failed:
        print(f"epoch {entry['epoch']}: {entry['error']}", file=sys.stderr)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
