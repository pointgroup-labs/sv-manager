"""The connection of a validator to BAM, Jito's block builder."""

import datetime
import ipaddress
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

try:
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.bam_boost import unclaimed
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import (
        IDENTITY_NOT_IN_SCHEDULE,
        RpcError,
        ask,
    )
except ImportError:  # unit tests import the file directly
    from bam_boost import unclaimed

    from solana import IDENTITY_NOT_IN_SCHEDULE, RpcError, ask

# `make builder-stop` leaves the process id here; a validator started later has BAM on again.
STOPPED = "bam-stopped"
# Jito turns off the names under bam.jito.wtf and port 50055 on this day; the registry replaces them.
LEGACY_END = datetime.date(2027, 2, 1)
# The validator does not use a node further away. jito-solana 4.5: `MAX_NODE_RTT` in bam_discovery.rs.
MAX_RTT_MS = 30
METRICS = "http://127.0.0.1:7999/metrics"


def is_registry(url):
    """A URL with a path is a list of nodes; a host and port name one node."""
    return urllib.parse.urlsplit(url).path not in ("", "/")


def is_legacy(url):
    parts = urllib.parse.urlsplit(url if "://" in url else f"http://{url}")
    named = (parts.hostname or "").endswith(".bam.jito.wtf") and ".registry." not in f".{parts.hostname}"
    return named or parts.port == 50055


def stopped(root, pid):
    """Say whether `make builder-stop` turned BAM off in the validator that runs now."""
    try:
        return pathlib.Path(root, STOPPED).read_text().strip() == str(pid)
    except OSError:
        return False


def scheduled(call, identity):
    """Say whether `identity` leads slots in this epoch. A BAM node accepts no other."""
    try:
        schedule = call("getLeaderSchedule", [None, {"identity": identity}])
    except RpcError as error:
        if error.code == IDENTITY_NOT_IN_SCHEDULE:
            return False
        raise
    return bool((schedule or {}).get(identity))


def parse_metrics(text):
    """Return the `bam_` gauges of Firedancer's Prometheus page."""
    found = {}
    for line in text.splitlines():
        if line.startswith("bam_"):
            name, value = line.split("{")[0].split()[0], line.split()[-1]
            found.setdefault(name, float(value))
    return found


def from_metrics(metrics, configured):
    """Return the state as Firedancer reports it. Before 26.12 it names no node, only its own address."""
    if "bam_is_healthy" not in metrics:
        raise RpcError("Firedancer reports no BAM metrics, is the bam tile enabled?")
    state = {
        "connected": metrics["bam_is_healthy"] == 1,
        "registry": metrics.get("bam_is_registry_enabled") == 1,
    }
    if state["registry"] and metrics.get("bam_registry_selected_ip"):
        address = ipaddress.IPv4Address(int(metrics["bam_registry_selected_ip"]))
        state["node"] = f"{address}:{int(metrics['bam_registry_selected_port'])}"
        state["rtt_ms"] = round(metrics["bam_registry_selected_rtt_nanos"] / 1e6, 1)
    elif not state["registry"]:
        state["node"] = configured
    return state


def read_metrics(url=METRICS):
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return parse_metrics(response.read().decode())
    except (OSError, ValueError) as error:
        raise RpcError(f"{url}: {error}") from error


def rtt_ms(host, port, samples=3, timeout=0.5):
    """Return the fastest of a few TCP handshakes in milliseconds, or None if none succeeded."""
    best = None
    for _ in range(samples):
        started = time.monotonic()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                elapsed = (time.monotonic() - started) * 1000
        except OSError:
            continue
        best = elapsed if best is None else min(best, elapsed)
    return best


def nodes(registry, timeout=5):
    """Return `(address, region)` of each node in a registry."""
    with urllib.request.urlopen(registry, timeout=timeout) as response:
        served = json.load(response)["nodes"]
    return [(f"{node['ip']}:{node['grpc_port']}", node.get("region", "")) for node in served]


def measure(url, direct, measure_one=rtt_ms, list_nodes=nodes):
    """Return `(problem, lines)`: how far the nodes the validator may use are, and why none fits."""

    def ms(address):
        host, _, port = address.rpartition(":")
        return measure_one(host.strip("[]"), int(port))

    if direct or not is_registry(url):
        parts = urllib.parse.urlsplit(url if "://" in url else f"http://{url}")
        port = parts.port or (50056 if parts.scheme == "https" else 50055)
        found = ms(f"{parts.hostname}:{port}")
        if found is None:
            return f"BAM at {url} does not answer on port {port}; outgoing TCP to it must be open.", []
        return "", [f"{url}: {found:.1f} ms"]
    try:
        listed = list_nodes(url)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return f"Cannot read the BAM registry {url}: {error}. Outgoing HTTPS must be open.", []
    if not listed:
        return f"The BAM registry {url} lists no node.", []
    ranked = sorted(((ms(address), address, region) for address, region in listed), key=_nearest_first)
    lines = [
        f"{address} ({region}): {'no answer' if rtt is None else f'{rtt:.1f} ms'}"
        for rtt, address, region in ranked
    ]
    if ranked[0][0] is None:
        return "No BAM node answers on its port; outgoing TCP to port 50056 must be open.", lines
    if ranked[0][0] > MAX_RTT_MS:
        return (
            f"The nearest BAM node, {ranked[0][1]} ({ranked[0][2]}), is {ranked[0][0]:.0f} ms away. "
            f"The validator uses none further than {MAX_RTT_MS} ms, so it would never connect.",
            lines,
        )
    return "", lines


def _nearest_first(entry):
    return (entry[0] is None, entry[0] or 0)


def read_state(call, firedancer, public_tpu=None, configured="", metrics=read_metrics):
    """Return whether the identity leads slots in this epoch and whether the validator is connected.

    `call(method, params)` asks the validator, or the cluster for what the validator cannot answer.
    """

    def host(address):
        return (address or "").rpartition(":")[0]

    identity = call("getIdentity", None)["identity"]
    state = {"scheduled": scheduled(call, identity)}
    if firedancer:
        state.update(from_metrics(metrics(), configured))
        return state
    # jito-solana gossips the TPU of the BAM node only while it is connected to it.
    peer = next(p for p in call("getClusterNodes", None) if p["pubkey"] == identity)
    state["connected"] = host(peer.get("tpuQuic")) not in {host(peer["gossip"]), host(public_tpu)}
    state["tpu"] = peer.get("tpuQuic")
    return state


def gauges(state):
    """Return the state in the text format of Prometheus."""
    lines = []
    for name in ("stopped", "scheduled", "connected"):
        if state.get(name) is not None:
            lines += [f"# TYPE sv_bam_{name} gauge", f"sv_bam_{name} {int(state[name])}"]
    left = unclaimed(state["boost"]) if state.get("boost") else None
    if left:
        names = ("unclaimed_epochs", "unclaimed_lamports", "oldest_unclaimed_age_epochs")
        boost = {**dict(zip(names, left, strict=True)), "run_timestamp_seconds": state["boost"]["time"]}
        if "forward" in state["boost"]:
            boost["forward_failed"] = int("error" in state["boost"]["forward"])
        for name, value in boost.items():
            lines += [f"# TYPE sv_bam_boost_{name} gauge", f"sv_bam_boost_{name} {value}"]
    return "\n".join(lines) + "\n"


def main(target, root, local_rpc, cluster_rpc, family, public_tpu=""):
    """Write the state for the collector of the host; the copy runs next to a copy of solana.py."""
    node = {"local_rpc": local_rpc, "cluster_rpc": cluster_rpc}
    pid = subprocess.run(
        ["systemctl", "show", "--property", "MainPID", "--value", "sv-validator.service"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    state = {"stopped": stopped(root, pid)}
    if not state["stopped"]:
        try:
            state.update(read_state(lambda m, p: ask(node, m, p), family == "firedancer", public_tpu))
        except (RpcError, StopIteration, KeyError) as error:
            print(error, file=sys.stderr)
    boost = pathlib.Path(root, "bam-boost", "state.json")
    if boost.exists():
        state["boost"] = json.loads(boost.read_text())
    with open(f"{target}.new", "w") as file:
        os.fchmod(file.fileno(), 0o644)
        file.write(gauges(state))
    os.replace(f"{target}.new", target)


if __name__ == "__main__":
    main(*sys.argv[1:])
