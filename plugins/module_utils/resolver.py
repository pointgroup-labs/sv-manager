"""Turn client and builder definitions plus one host's settings into a launch plan."""

import hashlib
import json
import os
import pathlib
import re
from urllib.parse import urlsplit

import yaml

try:
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import NAMES
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.toml import dump, get, merge, render
except ImportError:  # unit tests import the file directly
    from toml import dump, get, merge, render

    from foreign import NAMES

# Clients of one family start, stop and switch their identity alike. The value is where their settings go.
FAMILIES = {"agave": "flags", "firedancer": "config"}
FILES = {"agave": ["start.sh", "stop.sh"], "firedancer": ["start.sh", "leave.sh"]}
REFERENCE = re.compile(r"\{([a-z_][a-z0-9_|]*)\}")
CORES = re.compile(r"\d+(-\d+)?(,\d+(-\d+)?)*")
ADDRESS = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
CLIENT_KEYS = {
    "abstract", "binary", "clusters", "config", "dir", "extends", "family", "fixed", "flags",
    "forbidden_flags", "identify", "min_cores", "new_key", "options", "ports", "release", "source",
    "tpu_modes", "warm_start", "xdp", "xdp_over_bonds",
}  # fmt: skip
BUILDER_KEYS = {
    "boost", "chrony", "clients", "clusters", "config", "default_client", "dir", "extends", "flags",
    "forbidden_flags", "min_identity_sol", "options", "sidecar", "tpu_modes",
}  # fmt: skip
BOOST_KEYS = {"mint", "program", "source", "token_cli", "trees"}
SOURCE_KEYS = {"build", "commits", "git", "native", "output", "packages", "programs"}
SIDECAR_KEYS = {
    "binary", "capabilities", "config", "environment", "files", "flags", "release", "service", "source",
    "start", "stop_post",
}  # fmt: skip
SIDECAR_RELEASE_KEYS = {"secrets", "sha256", "url"}
# The unit of the sidecar fills these in on the host.
HOST_VALUES = ("files", "identity", "state_dir", "stop_file")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
MERGED_KEYS = ("clusters", "flags", "options", "tpu_modes")
# What sv_service may set in sv-validator.service, in a form systemd takes. Nice is checked as a number.
SIZE = re.compile(r"\d+[KMGTP]?|infinity")
SERVICE = {
    "CPUAffinity": re.compile(r"\d+(-\d+)?([ ,]\d+(-\d+)?)*"),
    "Nice": None,
    "MemoryMax": SIZE,
    "MemorySwapMax": SIZE,
}
SIDECAR_SERVICE = {
    **SERVICE,
    "RestartPreventExitStatus": re.compile(r"\d+( \d+)*"),
    "RestartSec": re.compile(r"\d+(ms|s|min)?"),
    "StartLimitBurst": re.compile(r"\d+"),
    "StartLimitIntervalSec": re.compile(r"\d+(ms|s|min)?"),
    "TimeoutStopSec": re.compile(r"\d+(ms|s|min)?"),
}


class PlanError(Exception):
    def __init__(self, problems):
        self.problems = problems
        super().__init__("\n".join(f"- {problem}" for problem in problems))


def load_definitions(directories, filename):
    """Read `<dir>/<name>.yaml`, or `<dir>/<name>/<filename>`; later directories win."""
    found = {}
    for directory in map(pathlib.Path, directories):
        pattern = f"*/{filename}" if filename else "*.yaml"
        for path in sorted(directory.glob(pattern)):
            definition = yaml.safe_load(path.read_text()) or {}
            definition["dir"] = str(path.parent)
            found[path.parent.name if filename else path.stem] = definition
    return found


def _check_definition(kind, name, definition, known, required):
    problems = [f"{kind} {name}: unknown key {key}" for key in sorted(set(definition) - known)]
    problems += [f"{kind} {name}: {key} is missing" for key in required if key not in definition]
    if problems:
        raise PlanError(problems)


def version_key(version):
    release, _, pre = version.partition("-")
    numbers = tuple(int(part) for part in release.split("."))
    # A release sorts after its own pre-releases.
    pre_key = [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"[.-]", pre)]
    return numbers, (not pre, pre_key)


def version_matches(version, constraint):
    current = version_key(version)
    checks = {
        ">=": lambda other: current >= other,
        "<=": lambda other: current <= other,
        ">": lambda other: current > other,
        "<": lambda other: current < other,
        "==": lambda other: current == other,
    }
    for part in constraint.split(","):
        found = re.fullmatch(r"\s*(>=|<=|==|>|<)\s*(\d\S*)\s*", part)
        if not found:
            raise PlanError([f"version rule {constraint!r} must look like >=4.5.0,<4.6.0"])
        operator, other = found.groups()
        if not checks[operator](version_key(other)):
            return False
    return True


def resolve(node, clients, builders):
    problems = []
    builder = _extend(_pick("builder", node.get("builder"), builders), builders)
    _check_definition("builder", node["builder"], builder, BUILDER_KEYS, ("default_client", "clients"))
    _check_definition("the sidecar of", node["builder"], builder.get("sidecar", {}), SIDECAR_KEYS, ())
    release = builder.get("sidecar", {}).get("release", {})
    needed = ("url", "sha256") if release else ()
    _check_definition("the sidecar release of", node["builder"], release, SIDECAR_RELEASE_KEYS, needed)
    _check_definition("the boost of", node["builder"], builder.get("boost", {}), BOOST_KEYS, ())
    client_name = node.get("client") or builder["default_client"]
    client = _inherit(_pick("client", client_name, clients), clients)
    family = client.setdefault("family", "agave")
    if family not in FAMILIES:
        raise PlanError([f"client {client_name}: family must be one of: {', '.join(FAMILIES)}"])
    needed = ("binary", "clusters", FAMILIES[family], "new_key", "release")
    _check_definition("client", client_name, client, CLIENT_KEYS, needed)
    if client["binary"] not in NAMES:
        raise PlanError([f"client {client_name}: binary must be one of: {', '.join(NAMES)}"])
    cluster = node.get("cluster")
    _pick("cluster", cluster, client["clusters"])

    params = dict(node["params"])
    params.update(client["clusters"][cluster])
    params.update(builder.get("clusters", {}).get(cluster, {}))
    # Agave pins PoH to CPU 0 when no core is given.
    cores = {"sv_poh_core": int(params.get("poh_core") or 0)} if family == "agave" else {}
    option_flags = {}
    for owner, definition, given in (
        ("sv_client_options", client, node.get("client_options")),
        ("sv_builder_options", builder, node.get("builder_options")),
    ):
        specs = definition.get("options", {})
        params.update(_options(owner, specs, given or {}, params, problems))
        cores.update({n: params.get(n) for n, spec in specs.items() if spec["type"] == "core"})
        for name, spec in specs.items():
            if params.get(name) not in (None, False):
                option_flags.update(spec.get("flags", {}))

    xdp_flags = _xdp(node.get("xdp") or {}, client, params, cores, problems)
    _check_cores(cores, problems)
    _check_environment(node.get("environment") or {}, problems)
    _check_service(node.get("service") or {}, problems)

    release = _release(node, client_name, client, builder, problems)
    tpu_flags = _tpu(node, client, builder, params, problems)

    _check_node(node, params, client, problems)
    if params.get("boost_forward_to") and not params.get("boost"):
        problems.append("sv_builder_options.boost_forward_to needs boost: true")
    if problems:
        raise PlanError(problems)

    sidecar = _sidecar(node["builder"], builder, params, node.get("builder_secrets") or [], problems)
    config = _config(node, client, builder, params, problems) if family == "firedancer" else None
    managed = (
        {}
        if config
        else {**client["flags"], **builder.get("flags", {}), **option_flags, **tpu_flags, **xdp_flags}
    )
    flags = {flag: _render(value, params) for flag, value in managed.items()}
    flags.update(node.get("flags") or {})
    problems.extend(
        f"sv_flags: use sv_xdp instead of {flag}"
        for part in client.get("xdp", {}).values()
        for flag in part
        if flag in (node.get("flags") or {})
    )
    for owner, definition in ((f"builder {node['builder']}", builder), (f"client {client_name}", client)):
        problems.extend(
            f"{owner} cannot run with {flag}"
            for flag in definition.get("forbidden_flags", [])
            if flags.get(flag) not in (None, False)
        )
    if problems:
        raise PlanError(problems)

    return {
        "client": client_name,
        "family": family,
        "files": FILES[family],
        "config": dump(config) if config else None,
        "node": _node(config, params) if config else None,
        "new_key": client["new_key"],
        "min_cores": client.get("min_cores", 16),
        "min_identity_sol": builder.get("min_identity_sol"),
        "version": release["version"],
        "release": release,
        "binary": client["binary"],
        "builder": node["builder"],
        "builder_dir": builder["dir"],
        "argv": _argv(flags),
        "chrony": builder.get("chrony"),
        "warm_start": _warm_start(client, flags),
        "bam": _bam(flags, config),
        "sidecar": sidecar,
        "boost": {**builder["boost"], "forward_to": params.get("boost_forward_to")}
        if params.get("boost")
        else None,
        "sidecar_processes": _processes(builders),
        "service": {name: str(value) for name, value in (node.get("service") or {}).items()},
        "xdp": {**node["xdp"], "over_bonds": client.get("xdp_over_bonds", False)}
        if node.get("xdp")
        else None,
        "clients": {name: d["identify"] for name, d in clients.items() if "identify" in d},
        "params": params,
    }


def _check_node(node, params, client, problems):
    if not ADDRESS.fullmatch(str(params.get("vote_account"))):
        problems.append(f"sv_vote_account must be an address, got {params.get('vote_account')!r}")
    if node.get("user") == "root":
        problems.append("sv_user must not be root")
    if int(node.get("restart_idle_slots") or 0) < 0:
        problems.append("sv_restart_idle_slots must not be negative")
    ports = re.fullmatch(r"(\d+)-(\d+)", str(params["port_range"]))
    if not ports or not 1024 <= int(ports[1]) < int(ports[2]) <= 65535:
        problems.append(f"sv_port_range must look like 8000-8030, got {params['port_range']!r}")
    for name in ("rpc_port", "gossip_port"):
        if not 1024 <= int(params[name]) <= 65535:
            problems.append(f"sv_{name} must be 1024..65535, got {params[name]}")
    if client["family"] == "firedancer":
        if node.get("flags"):
            problems.append("sv_flags: this client has no flags, use sv_config")
        if params.get("poh_core") not in (None, ""):
            problems.append("sv_poh_core: this client places its own threads, see layout in sv_config")
        return
    if node.get("config"):
        problems.append("sv_config: this client has no configuration file, use sv_flags")
    # Other parts of sv-manager use these values too. The voter may differ from the identity on purpose.
    own = {
        flag: names[0]
        for flag, value in client["flags"].items()
        if isinstance(value, str) and (names := REFERENCE.findall(value)) and names[0] in node["params"]
    }
    own.pop("--authorized-voter", None)
    for flag in node.get("flags") or {}:
        if not str(flag).startswith("--"):
            problems.append(f"sv_flags: {flag} must start with --")
        elif flag == "--identity":
            problems.append(
                "sv_flags: --identity is managed by sv-manager, put the key at keys/<host>/identity.json"
            )
        elif flag in own:
            problems.append(f"sv_flags: use sv_{own[flag]} instead of {flag}")


def _config(node, client, builder, params, problems):
    """Return the configuration of a client that takes a file, with the operator's `sv_config` on top."""
    first, last = (int(port) for port in str(params["port_range"]).split("-"))
    ports = {f"port_{name}": first + place for name, place in client["ports"].items()}
    used = {**{name: int(params[name]) for name in ("rpc_port", "gossip_port")}, **ports}
    if max(ports.values()) > last:
        problems.append(f"sv_port_range: this client needs {max(client['ports'].values()) + 1} ports")
    for name in ("rpc_port", "gossip_port"):
        if used[name] in ports.values():
            problems.append(f"sv_{name}: this client uses port {used[name]} of sv_port_range itself")
    template = merge(client["config"], builder.get("config", {}))
    config = render(template, lambda value: _render(value, {**params, **used, "user": node["user"]}))

    given = node.get("config") or {}
    owners = {**dict.fromkeys(ports, "port_range"), **{name: name for name in (*node["params"], "user")}}
    for path, value in _leaves(client["config"]):
        names = REFERENCE.findall(value) if isinstance(value, str) else []
        if not names or names[0] not in owners or not _touches(given, path):
            continue
        if names[0] == "identity_link":
            problems.append(f"sv_config: {'.'.join(path)} is managed by sv-manager")
        else:
            problems.append(f"sv_config: use sv_{owners[names[0]]} instead of {'.'.join(path)}")
    problems.extend(
        f"sv_config: {setting} cannot be changed, sv-manager relies on it"
        for setting in client.get("fixed", [])
        if _touches(given, setting.split("."))
    )
    try:
        config = merge(config, given)
        dump(config)
    except ValueError as error:
        problems.append(f"sv_config: {error}")
    return config


def _leaves(tree, path=()):
    for name, value in tree.items():
        if isinstance(value, dict):
            yield from _leaves(value, (*path, name))
        else:
            yield (*path, name), value


def _touches(given, path):
    """Say whether `given` sets the value at `path` or replaces one of the tables around it."""
    for name in path:
        if not isinstance(given, dict):
            return True
        if name not in given:
            return False
        given = given[name]
    return True


def _node(config, params):
    """What the host asks a running validator's command line for, where that names only a file."""
    return {
        "identity": params["identity_link"],
        "ledger": params["ledger_dir"],
        "log": config["log"]["path"],
        "rpc_port": int(params["rpc_port"]),
        "vote_account": params["vote_account"],
        # It always votes with its identity, too.
        "voters": [params["staked_identity"], *(get(config, "paths.authorized_voter_paths") or [])],
        # Only when set, so that the file of a node without BAM stays the same.
        **({"bam_url": get(config, "tiles.bam.url")} if get(config, "tiles.bam.enabled") else {}),
    }


def _bam(flags, config):
    """Return where the validator finds BAM, for checks before it starts, or None."""
    if config:
        return (
            {"url": get(config, "tiles.bam.url"), "direct": False}
            if get(config, "tiles.bam.enabled")
            else None
        )
    return (
        {"url": flags["--bam-url"], "direct": bool(flags.get("--bam-direct"))}
        if flags.get("--bam-url")
        else None
    )


def _warm_start(client, flags):
    """Return the client's settings, unless the operator decides about one of the flags."""
    warm = client.get("warm_start")
    return None if warm is None or set(warm["flags"]) & set(flags) else warm


def _process(sidecar):
    if "release" in sidecar:
        return pathlib.PurePosixPath(urlsplit(sidecar["release"]["url"]).path).name
    return pathlib.Path(sidecar.get("binary") or sidecar["source"]["artifact"]).name


def _processes(builders):
    """Map the program of each builder's sidecar to the builder, for finding it on a host."""
    found = {}
    for name in builders:
        try:
            sidecar = _extend(builders[name], builders).get("sidecar")
            process = _process(sidecar) if sidecar else None
        except (KeyError, TypeError, PlanError):
            continue  # its own plan reports what is wrong with it
        if process and NAME.fullmatch(process):
            found[process] = name
    return found


def _sidecar(name, builder, params, secrets, problems):
    """Return the sidecar's settings. Secrets keep their `{name}`; only the download fills them in."""
    release = builder.get("sidecar", {}).get("release", {})
    wanted = release.get("secrets", [])
    problems.extend(
        f"sv_builder_secrets.{secret} is required by builder {name}"
        for secret in wanted
        if secret not in secrets
    )
    problems.extend(
        f"sv_builder_secrets.{secret} is unknown, builder {name} uses: {', '.join(wanted) or 'none'}"
        for secret in secrets
        if secret not in wanted
    )
    if "sidecar" not in builder:
        return None
    sidecar = {"start": "{binary}", **builder["sidecar"]}
    sources = [key for key in ("binary", "source", "release") if key in sidecar]
    if len(sources) != 1:
        problems.append(
            f"the sidecar of {name} needs one of binary, source or release, got {sources or 'none'}"
        )
        return None
    values = {**params, **{value: f"{{{value}}}" for value in HOST_VALUES}}
    flags = {flag: _render(value, values) for flag, value in sidecar.pop("flags", {}).items()}
    if release:
        problems.extend(
            f"the secret {secret} of {name} has the name of a setting"
            for secret in wanted
            if secret in values
        )
        url = _render(release.get("url"), {**params, **{secret: f"{{{secret}}}" for secret in wanted}})
        checksum = _render(release.get("sha256"), params)
        if not re.fullmatch("[0-9a-f]{64}", str(checksum)):
            problems.append(f"the sidecar of {name} needs the sha256 of its release, got {checksum!r}")
        sidecar["release"] = {"url": url, "sha256": checksum, "secrets": wanted}
    process = _process(sidecar)
    if not NAME.fullmatch(process):
        problems.append(
            f"the sidecar of {name}: the release URL must end with the program's name, got {process!r}"
        )
    problems.extend(
        f"the sidecar of {name}: {file!r} is not a file name"
        for file in sidecar.get("files", [])
        if not NAME.fullmatch(str(file))
    )
    if not sidecar.get("files") and "{files}" in json.dumps([flags, sidecar.get("environment", {})]):
        problems.append(f"the sidecar of {name} uses {{files}} but lists no files")
    environment = {key: str(_render(value, values)) for key, value in sidecar.get("environment", {}).items()}
    problems.extend(
        f"the sidecar of {name}: {key} is not a valid variable name"
        for key in environment
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)
    )
    service = sidecar.get("service", {})
    _check_service(service, problems, f"the sidecar of {name}: service", SIDECAR_SERVICE)
    return {
        **sidecar,
        "environment": environment,
        "service": {key: str(value) for key, value in service.items()},
        "argv": _argv(flags),
        "process": process,
    }


def _pick(kind, name, known):
    names = sorted(n for n, d in known.items() if not (isinstance(d, dict) and d.get("abstract")))
    if name not in names:
        raise PlanError([f"unknown {kind} {name!r}, choose one of: {', '.join(names)}"])
    return known[name]


def _extend(builder, builders, seen=()):
    """Return the builder with what it leaves out taken from the one it `extends`."""
    if "extends" not in builder:
        return builder
    name = builder["extends"]
    if name not in builders or name in seen:
        raise PlanError([f"a builder extends {name!r}, which is unknown or extends it in turn"])
    parent = dict(_extend(builders[name], builders, (*seen, name)))
    # Files of the parent stay in its directory.
    moved = {
        key: os.path.relpath(pathlib.Path(parent["dir"], parent[key]), builder["dir"])
        for key in ("chrony",)
        if key in parent
    }
    if "config" in parent.get("sidecar", {}):
        config = os.path.relpath(pathlib.Path(parent["dir"], parent["sidecar"]["config"]), builder["dir"])
        moved["sidecar"] = {**parent["sidecar"], "config": config}
    merged = {**parent, **moved, **builder}
    for key in ("flags", "options"):
        merged[key] = {**parent.get(key, {}), **builder.get(key, {})}
    clusters = {**parent.get("clusters", {}), **builder.get("clusters", {})}
    merged["clusters"] = {
        cluster: {
            **parent.get("clusters", {}).get(cluster, {}),
            **builder.get("clusters", {}).get(cluster, {}),
        }
        for cluster in clusters
    }
    if "config" in parent and "config" in builder:
        merged["config"] = merge(parent["config"], builder["config"])
    return merged


def _inherit(client, clients):
    if "extends" not in client:
        return client
    parent = _inherit(clients[client["extends"]], clients)
    merged = {**parent, **client}
    if "release" in client and "source" not in client:
        merged.pop("source", None)  # it belongs to the parent's release
    for key in MERGED_KEYS:
        merged[key] = {**parent.get(key, {}), **client.get(key, {})}
    merged["clusters"] = {
        name: {**values, **client.get("clusters", {}).get(name, {})}
        for name, values in parent["clusters"].items()
    }
    return merged


def _options(owner, specs, given, params, problems):
    problems.extend(
        f"{owner}.{name} is unknown, choose one of: {', '.join(sorted(specs)) or 'none'}"
        for name in sorted(set(given) - set(specs))
    )
    values = {}
    for name, spec in specs.items():
        value = values[name] = given.get(name, spec.get("default"))
        if value is None:
            if spec.get("required"):
                problems.append(f"{owner}.{name} is required")
            continue
        kind = {"int": int, "core": int, "str": str, "address": str, "list": list, "bool": bool}[spec["type"]]
        if not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool):
            problems.append(f"{owner}.{name} must be of type {spec['type']}, got {value!r}")
        elif spec["type"] == "address" and not ADDRESS.fullmatch(value):
            problems.append(f"{owner}.{name} must be an address, got {value!r}")
        elif value not in (choices := _render(spec.get("choices", [value]), params)):
            problems.append(f"{owner}.{name} must be one of: {', '.join(choices)}, got {value!r}")
        elif isinstance(choices, dict):
            values.update(choices[value])  # a choice such as a region stands for several values
        elif value == []:
            problems.append(f"{owner}.{name} must not be empty")
        elif kind is int and not spec.get("min", 0) <= value <= spec.get("max", value):
            problems.append(
                f"{owner}.{name} must be {spec.get('min', 0)}..{spec.get('max', '')}, got {value}"
            )
    return values


def _check_cores(cores, problems):
    owners = {}
    for name, used in cores.items():
        for core in used if isinstance(used, list) else [used]:
            if core is not None:
                owners.setdefault(core, []).append(name)
    problems.extend(
        f"CPU core {core} is assigned to {' and '.join(names)}, each needs its own"
        for core, names in owners.items()
        if len(names) > 1
    )


def _xdp(xdp, client, params, cores, problems):
    if "xdp" not in client:
        if xdp:
            problems.append("sv_xdp is not supported by this client")
        return {}
    if not xdp:
        return client["xdp"]["disabled"]
    problems.extend(
        f"sv_xdp.{name} is unknown, choose one of: cores, interface, zero_copy"
        for name in sorted(set(xdp) - {"cores", "interface", "zero_copy"})
    )
    wanted = str(xdp.get("cores", ""))
    if wanted != "auto":
        if CORES.fullmatch(wanted):
            ranges = [[int(end) for end in part.split("-")] for part in wanted.split(",")]
            cores["sv_xdp.cores"] = [core for r in ranges for core in range(r[0], r[-1] + 1)]
        if not cores.get("sv_xdp.cores"):
            problems.append(f"sv_xdp.cores must be CPU cores such as 2 or 2-4,7, or auto, got {wanted!r}")
    if not isinstance(xdp.get("zero_copy", False), bool):
        problems.append("sv_xdp.zero_copy must be true or false")
    params["xdp_cores"] = None if wanted == "auto" else wanted
    params["xdp_interface"] = xdp.get("interface")
    params["xdp_zero_copy"] = xdp.get("zero_copy")
    return client["xdp"]["enabled"]


def _check_environment(environment, problems):
    """Works on names only, so that values never show up in Ansible's output."""
    problems.extend(
        f"sv_environment.{name} is not a valid variable name"
        for name in environment.get("names", [])
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(name))
    )
    problems.extend(
        f"sv_environment.{name} must be text, quote it" for name in environment.get("not_text", [])
    )


def _check_service(service, problems, owner="sv_service", known=SERVICE):
    for name, value in service.items():
        if name not in known:
            problems.append(f"{owner}: {name} is not one of {', '.join(known)}")
        elif name == "Nice":
            if not re.fullmatch(r"-?\d+", str(value)) or not -20 <= int(value) <= 19:
                problems.append(f"{owner}.Nice must be a number from -20 to 19, got {value!r}")
        elif not known[name].fullmatch(str(value)):
            problems.append(f"{owner}.{name}: {value!r} is not a value systemd takes")


def _release(node, name, client, builder, problems):
    """Describe where the programs come from: an archive, its source, or an archive with patched programs."""
    spec, commits = client["release"], client.get("source", {}).get("commits", {})
    version = str(node.get("client_version") or spec["default"])
    url = node.get("client_url") or spec.get("url")
    tested = spec.get("tested", {}) if url else commits
    checksum = (node.get("client_sha256") or tested.get(version)) if url else None
    wanted = builder["clients"].get(name)
    if wanted is None:
        problems.append(
            f"builder {node['builder']} does not support client {name}, "
            f"it supports: {', '.join(sorted(builder['clients']))}"
        )
    elif not version_matches(version, wanted):
        problems.append(f"builder {node['builder']} needs {name} {wanted}, got {version}")
    if version not in tested and not node.get("allow_untested"):
        problems.append(
            f"{name} {version} is not tested, set sv_allow_untested: true to use it "
            f"(tested: {', '.join(tested) or 'none'})"
        )
    if url and not checksum:
        problems.append(f"{name} {version} needs sv_client_sha256, the sha256 of its archive")
    if node.get("client_sha256") and not url:
        problems.append(f"sv_client_sha256: {name} is compiled from source, there is no archive to check")
    release = {
        "version": version,
        "url": url and url.replace("{version}", version),
        "sha256": checksum,
        "id": (checksum or "")[:12],
        "source": None,
    }
    if node.get("patches") or not url:
        release["source"] = source = _source(node, name, client, version, problems)
        patches = node.get("patches") or []
        # Another archive, commit, build or patch is another release, so it gets a directory of its own.
        parts = [checksum, source, [[p["name"], p["sha256"]] for p in patches]]
        release["id"] = hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:12]
        release["source"] = {"output": "target/release", **source, "patches": patches}
    return release


def _source(node, name, client, version, problems):
    if "source" not in client:
        problems.append(f"sv_patches: client {name} has no source to patch")
        return {}
    source = client["source"]
    _check_definition("the source of", name, source, SOURCE_KEYS, ("build", "commits", "git", "programs"))
    known, given = source["commits"].get(version), node.get("client_commit")
    if known and given and given != known:
        problems.append(f"sv_client_commit: {name} {version} is {known}, remove the setting")
    commit = str(known or given or "")
    if not re.fullmatch("[0-9a-f]{40}", commit):
        problems.append(f"{name} {version} needs sv_client_commit, the full commit of its release tag")
    return {**{key: value for key, value in source.items() if key != "commits"}, "commit": commit}


def _tpu(node, client, builder, params, problems):
    tpu = node.get("tpu") or {}
    mode = tpu.get("mode", "own")
    modes = client["tpu_modes"]
    allowed = [m for m in modes if m in builder.get("tpu_modes", modes)]
    if mode not in allowed:
        problems.append(
            f"sv_tpu.mode {mode!r} does not work with builder {node['builder']}, "
            f"choose one of: {', '.join(allowed)}"
        )
        return {}
    needs = modes[mode].get("needs", [])
    problems.extend(
        f"sv_tpu.{name} has no meaning in mode {mode}" for name in sorted(set(tpu) - {"mode", *needs})
    )
    for name in needs:
        params[f"tpu_{name}"] = tpu.get(name)
        if not tpu.get(name):
            problems.append(f"sv_tpu.{name} is required for mode {mode}")
    return modes[mode].get("flags", {})


def _render(template, params):
    """Fill `{name}` references; `{a|b}` takes the first that is set."""
    if not isinstance(template, str):
        return template

    def lookup(expression):
        unknown = sorted(set(expression.split("|")) - set(params))
        if unknown:
            raise PlanError([f"{template!r}: nothing is called {', '.join(unknown)}"])
        return next((params[n] for n in expression.split("|") if params.get(n) is not None), None)

    whole = REFERENCE.fullmatch(template)
    if whole:
        return lookup(whole[1])
    return REFERENCE.sub(lambda match: str(lookup(match[1])), template)


def _argv(flags):
    argv = []
    for flag, value in flags.items():
        if value is None or value is False:
            continue
        for item in value if isinstance(value, list) else [value]:
            argv.append(flag)
            if item is not True:
                argv.append(str(item))
    return argv
