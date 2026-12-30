#!/usr/bin/python
"""Summarise one node: service, bundle, identity, sync, votes and TPU."""

import os

DOCUMENTATION = r"""
module: status
short_description: Summarise the state of a node
options:
  root: {description: sv-manager directory on the host., type: path, required: true}
  identity_link: {description: Symlink the validator boots from., type: path, required: true}
  vote_account: {description: Vote account address., type: str, required: true}
  local_rpc: {description: RPC of this validator., type: str, required: true}
  cluster_rpc: {description: RPC of the cluster., type: str, required: true}
author: Point Group Labs (@pointgroup-labs)
"""

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils import bam as bam_state
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.service import (
        SIDECAR,
        UNITS,
        VALIDATOR,
        as_running,
        exits_by_command,
        installed,
        process_of,
        settings,
        sidecar_stopped,
    )
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.solana import (
        RpcError,
        ask,
        read_vote,
        rpc,
    )
except ImportError:  # unit tests import the file directly
    import bam as bam_state

    from service import (
        SIDECAR,
        UNITS,
        VALIDATOR,
        as_running,
        exits_by_command,
        installed,
        process_of,
        settings,
        sidecar_stopped,
    )
    from solana import RpcError, ask, read_vote, rpc


DELINQUENT_SLOTS = 128  # as in Agave


def host_of(address):
    return (address or "").rpartition(":")[0]


def read(node, call=rpc, metrics=bam_state.read_metrics):
    """Return what the validator and the cluster say. A failed read lands in `errors`, never a guess."""
    report = {"errors": {}}

    def add(name, reader):
        try:
            report.update(reader())
        except (RpcError, StopIteration, KeyError) as error:
            report["errors"][name] = str(error) or "not in gossip"

    def identity():
        running = call(node["local_rpc"], "getIdentity")["identity"]
        state = read_vote(node["cluster_rpc"], node["votes_for"], call)
        return {"identity": running, "staked": bool(state and state[0] == running)}

    def slot():
        local = call(node["local_rpc"], "getSlot")
        return {"slot": local, "slots_behind": max(0, call(node["cluster_rpc"], "getSlot") - local)}

    def last_vote():
        state = read_vote(node["cluster_rpc"], node["votes_for"], call)
        if state is None:
            raise RpcError("vote account not found")
        age = call(node["cluster_rpc"], "getSlot") - state[1]
        return {"last_vote": state[1], "last_vote_age": age, "delinquent": age > DELINQUENT_SLOTS}

    def tpu():
        running = call(node["local_rpc"], "getIdentity")["identity"]
        peer = next(p for p in call(node["local_rpc"], "getClusterNodes") if p["pubkey"] == running)
        address = peer.get("tpuQuic")
        return {"tpu": address, "tpu_is_local": host_of(address) == host_of(peer["gossip"])}

    def bam():
        state = {"url": node["bam_url"], "stopped": node["bam_stopped"]}
        if not state["stopped"]:
            state.update(
                bam_state.read_state(
                    lambda method, params: ask(node, method, params, call),
                    node["firedancer"],
                    node.get("public_tpu"),
                    node["bam_url"],
                    metrics,
                )
            )
        return {"bam": state}

    add("identity", identity)
    add("health", lambda: {"health": call(node["local_rpc"], "getHealth")})
    add("slot", slot)
    add("last_vote", last_vote)
    add("tpu", tpu)
    if node.get("bam_url"):
        add("bam", bam)
    return report


def describe_sidecar(report):
    stopped = report["sidecar_stopped"]
    if not stopped:
        return report["sidecar"]
    return (
        f"{report['sidecar']}, off since {stopped['since']}: {stopped['reason']}; "
        "`make builder-start` turns it on"
    )


def describe_bam(state):
    if state["stopped"]:
        return "off since `make builder-stop`, `make builder-start` turns it on"
    if not state["scheduled"]:
        return "waits: a BAM node accepts this identity once it has leader slots in this epoch"
    if not state["connected"]:
        return "not connected, although this identity has leader slots in this epoch"
    where = (
        f" to {state['node']}" if state.get("node") else f", TPU {state['tpu']}" if state.get("tpu") else ""
    )
    return f"connected{where}" + (f", {state['rtt_ms']} ms" if state.get("rtt_ms") else "")


def describe(report):
    """Return the same as `label: value` lines."""
    elsewhere = "another host: staked-node overrides here have no effect"
    texts = {
        "identity": lambda r: f"{r['identity']} ({'staked' if r['staked'] else 'unstaked'})",
        "health": lambda r: r["health"],
        "slot": lambda r: f"{r['slot']}, {r['slots_behind']} behind the cluster",
        "last_vote": lambda r: (
            f"{r['last_vote']}, {r['last_vote_age']} slots ago" + (", delinquent" if r["delinquent"] else "")
        ),
        "tpu": lambda r: f"{r['tpu']} ({'this host' if r['tpu_is_local'] else elsewhere})",
    }
    if "bam" in report or "bam" in report["errors"]:
        texts["bam"] = lambda r: describe_bam(r["bam"])
    errors = report["errors"]
    return [
        f"{name.replace('_', ' ')}: " + (f"unknown ({errors[name]})" if name in errors else text(report))
        for name, text in texts.items()
    ]


def main():
    module = AnsibleModule(
        argument_spec={
            "root": {"type": "path", "required": True},
            "identity_link": {"type": "path", "required": True},
            "vote_account": {"type": "str", "required": True},
            "local_rpc": {"type": "str", "required": True},
            "cluster_rpc": {"type": "str", "required": True},
        },
        supports_check_mode=True,
    )
    process = process_of(VALIDATOR)
    node = as_running(module.params, process)
    running = settings(process) if process else {}
    node.update(
        bam_url=running.get("bam_url"),
        bam_stopped=bool(process) and bam_state.stopped(node["root"], process["pid"]),
        firedancer=bool(process) and not exits_by_command(process),
        public_tpu=running.get("public_tpu"),
    )

    def link(path):
        return os.path.basename(os.readlink(path)) if os.path.islink(path) else "none"

    def unit(name):
        return module.run_command(["systemctl", "is-active", name])[1].strip()

    client, version, patches = installed(f"{node['root']}/current") or ("unknown", "unknown", [])
    current, staged = link(f"{node['root']}/current"), link(f"{node['root']}/staged")
    report = {
        "service": unit(VALIDATOR),
        "client": client,
        "version": version,
        "patches": patches,
        "bundle": current,
        "staged": staged,
        "restart_needed": staged != current,
        "boots_with": link(node["identity_link"]),
        "sidecar": unit(SIDECAR) if os.path.exists(f"{UNITS}/{SIDECAR}") else None,
        "sidecar_stopped": sidecar_stopped(),
        **read(node),
    }
    lines = [
        f"validator: {report['service']}",
        f"client: {client} {version}" + (f" with the patches {', '.join(patches)}" if patches else ""),
        f"bundle: {current}"
        + (f" ({staged} is staged, apply it with `make restart`)" if report["restart_needed"] else ""),
        f"after a restart: {report['boots_with']}",
        *([f"builder sidecar: {describe_sidecar(report)}"] if report["sidecar"] else []),
        *describe(report),
    ]
    module.exit_json(changed=False, lines=lines, report=report)


if __name__ == "__main__":
    main()
