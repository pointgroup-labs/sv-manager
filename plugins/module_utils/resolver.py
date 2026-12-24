"""Turn client and builder definitions plus one host's settings into a launch plan."""

import pathlib
import re

import yaml

REFERENCE = re.compile(r"\{([a-z_|]+)\}")
CORES = re.compile(r"\d+(-\d+)?(,\d+(-\d+)?)*")
MERGED_KEYS = ("clusters", "flags", "options", "tpu_modes")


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
        operator, other = re.fullmatch(r"\s*(>=|<=|==|>|<)\s*(\S+)\s*", part).groups()
        if not checks[operator](version_key(other)):
            return False
    return True


def resolve(node, clients, builders):
    problems = []
    builder = _pick("builder", node.get("builder"), builders)
    client_name = node.get("client") or builder["default_client"]
    client = _inherit(_pick("client", client_name, clients), clients)
    cluster = node.get("cluster")
    _pick("cluster", cluster, client["clusters"])

    params = dict(node["params"])
    params.update(client["clusters"][cluster])
    params.update(builder.get("clusters", {}).get(cluster, {}))
    # Agave pins PoH to CPU 0 when no core is given.
    cores = {"sv_poh_core": params.get("poh_core") or 0}
    for owner, definition, given in (
        ("sv_client_options", client, node.get("client_options")),
        ("sv_builder_options", builder, node.get("builder_options")),
    ):
        specs = definition.get("options", {})
        params.update(_options(owner, specs, given or {}, params, problems))
        cores.update({n: params.get(n) for n, spec in specs.items() if spec["type"] == "core"})

    xdp_flags = _xdp(node.get("xdp") or {}, client, params, cores, problems)
    _check_cores(cores, problems)
    _check_environment(node.get("environment") or {}, problems)

    release = _release(node, client_name, client, builder, problems)
    tpu_flags = _tpu(node.get("tpu") or {}, client, builder, params, problems)

    managed = {**client["flags"], **builder.get("flags", {}), **tpu_flags, **xdp_flags}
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
    if not params.get("vote_account"):
        problems.append("sv_vote_account is required")
    if problems:
        raise PlanError(problems)

    return {
        "client": client_name,
        "version": release["version"],
        "release": release,
        "binary": client["binary"],
        "builder": node["builder"],
        "builder_dir": builder["dir"],
        "argv": _argv(flags),
        "chrony": builder.get("chrony"),
        "sidecar": _sidecar(builder, params),
        "sidecar_processes": {
            pathlib.Path(d["sidecar"]["binary"]).name: name
            for name, d in builders.items()
            if "binary" in d.get("sidecar", {})
        },
        "xdp": {**node["xdp"], "over_bonds": client.get("xdp_over_bonds", False)}
        if node.get("xdp")
        else None,
        "clients": {name: d["identify"] for name, d in clients.items() if "identify" in d},
        "params": params,
    }


def _sidecar(builder, params):
    if "sidecar" not in builder:
        return None
    sidecar = {"start": "{binary}", **builder["sidecar"]}
    flags = {flag: _render(value, params) for flag, value in sidecar.pop("flags", {}).items()}
    return {**sidecar, "argv": _argv(flags)}


def _pick(kind, name, known):
    names = sorted(n for n, d in known.items() if not (isinstance(d, dict) and d.get("abstract")))
    if name not in names:
        raise PlanError([f"unknown {kind} {name!r}, choose one of: {', '.join(names)}"])
    return known[name]


def _inherit(client, clients):
    if "extends" not in client:
        return client
    parent = _inherit(clients[client["extends"]], clients)
    merged = {**parent, **client}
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
        kind = {"int": int, "core": int, "str": str, "list": list}[spec["type"]]
        if not isinstance(value, kind) or isinstance(value, bool):
            problems.append(f"{owner}.{name} must be of type {spec['type']}, got {value!r}")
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


def _release(node, name, client, builder, problems):
    spec = client["release"]
    version = str(node.get("client_version") or spec["default"])
    known = spec["tested"].get(version)
    checksum = node.get("client_sha256") or known
    wanted = builder["clients"].get(name)
    if wanted is None:
        problems.append(
            f"builder {node['builder']} does not support client {name}, "
            f"it supports: {', '.join(sorted(builder['clients']))}"
        )
    elif not version_matches(version, wanted):
        problems.append(f"builder {node['builder']} needs {name} {wanted}, got {version}")
    if known is None and not node.get("allow_untested"):
        problems.append(
            f"{name} {version} is not tested, set sv_allow_untested: true to use it "
            f"(tested: {', '.join(spec['tested'])})"
        )
    if not checksum:
        problems.append(f"{name} {version} needs sv_client_sha256, the sha256 of its archive")
    url = (node.get("client_url") or spec["url"]).replace("{version}", version)
    return {"version": version, "url": url, "sha256": checksum}


def _tpu(tpu, client, builder, params, problems):
    mode = tpu.get("mode", "own")
    modes = client["tpu_modes"]
    allowed = [m for m in modes if m in builder.get("tpu_modes", modes)]
    if mode not in allowed:
        problems.append(
            f"sv_tpu.mode {mode!r} does not work with builder {_builder_name(builder)}, "
            f"choose one of: {', '.join(allowed)}"
        )
        return {}
    for name in modes[mode].get("needs", []):
        params[name if name.startswith("tpu_") else f"tpu_{name}"] = tpu.get(name)
        if not tpu.get(name):
            problems.append(f"sv_tpu.{name} is required for mode {mode}")
    return modes[mode].get("flags", {})


def _builder_name(builder):
    return pathlib.Path(builder["dir"]).name


def _render(template, params):
    """Fill `{name}` references; `{a|b}` takes the first that is set."""
    if not isinstance(template, str):
        return template

    def lookup(expression):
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
