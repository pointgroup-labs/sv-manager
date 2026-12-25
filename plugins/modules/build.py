#!/usr/bin/python
"""Compile a pinned source in a systemd unit of its own, as an unprivileged user and out of a validator's way.

Without `wait` it starts the build unless it runs or is done; with `wait` it says whether it is ready.
"""

import fcntl
import hashlib
import os
import pathlib
import pwd
import re
import shlex
import shutil

from ansible.module_utils.basic import AnsibleModule

try:
    from ansible_collections.pointgroup.sv_manager.plugins.module_utils.foreign import processes
except ImportError:  # unit tests import the file directly
    from foreign import processes

SCRIPT = """\
set -euo pipefail
exec 9> {source}.lock
flock 9
mkdir -p {source} && cd {source}
git init --quiet
git fetch --quiet --depth 1 {git} {commit}
git checkout --quiet --force --detach FETCH_HEAD
git clean --quiet -ffdx --exclude /target
git submodule sync --quiet --recursive
git submodule update --quiet --init --recursive --force --depth 1
{apply}
bash -euo pipefail {job}/build.sh 9>&-
rm -rf {out}.partial && mkdir -p {out}.partial
cp -- {artifacts} {out}.partial/
mv {out}.partial {out}
"""


def numbers(text):
    """Turn `0-2,8` into a set."""
    ranges = [part.split("-") for part in text.strip().split(",") if part]
    return {cpu for ends in ranges for cpu in range(int(ends[0]), int(ends[-1]) + 1)}


def pinned(proc="/proc"):
    """Return the CPUs that a thread of some program has for itself, such as PoH, XDP or a scheduler."""
    found = set()
    for process in pathlib.Path(proc).glob("[0-9]*"):
        try:
            if not (process / "cmdline").read_bytes():
                continue  # the kernel's own threads are bound to every CPU
            for status in process.glob("task/*/status"):
                line = next(x for x in status.read_text().splitlines() if x.startswith("Cpus_allowed_list:"))
                cpus = numbers(line.partition(":")[2])
                found |= cpus if len(cpus) == 1 else set()
        except (OSError, StopIteration):
            continue  # it ended meanwhile
    return found


def siblings(cpu, root="/sys/devices/system/cpu"):
    try:
        return numbers(pathlib.Path(root, f"cpu{cpu}/topology/thread_siblings_list").read_text())
    except OSError:
        return {cpu}


def choose(online, taken, validator_runs):
    """Return the CPUs for a build: all, or next to a validator a quarter of those nobody has for itself."""
    if not validator_runs:
        return sorted(online)
    free = sorted(online - taken)
    return free[-max(1, len(free) // 4) :]


def explain(log):
    """Return the last errors of a log, without quoted source lines: patches are private."""
    lines = log.read_text(errors="replace").splitlines() if log.exists() else []
    telling = [
        line
        for line in lines
        if re.search(r"error|fatal|killed|-->", line, re.I) and not re.match(r"\s*\d*\s*[|+-](?!->)", line)
    ]
    return "\n".join([f"The build failed. {log} has the details.", *telling[-15:]])


def main():
    module = AnsibleModule(
        argument_spec={
            "id": {"type": "str", "required": True},
            "home": {"type": "path", "required": True},
            "user": {"type": "str", "required": True},
            "wait": {"type": "bool", "default": False},
            "name": {"type": "str"},
            "git": {"type": "str"},
            "commit": {"type": "str"},
            "script": {"type": "str"},
            "artifacts": {"type": "list", "elements": "str"},
            "patches": {"type": "list", "elements": "str", "default": [], "no_log": True},
            "checksums": {"type": "list", "elements": "str", "default": []},
            "free_gb": {"type": "int", "default": 0},
        },
        required_if=[("wait", False, ("name", "git", "commit", "script", "artifacts"))],
    )
    given = module.params
    home = pathlib.Path(given["home"])
    unit, out = f"sv-build-{given['id']}.service", home / "out" / given["id"]
    job, log = home / "jobs" / given["id"], home / "logs" / f"{given['id']}.log"

    # Two operators may start the same build.
    with open(home / "start.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        run(module, given, home, unit, out, job, log)


def run(module, given, home, unit, out, job, log):
    # Before the look at `out`, which appears while the unit still runs.
    state = module.run_command(["systemctl", "show", "--value", "--property", "ActiveState", unit])[1].strip()
    runs = state in ("active", "activating", "deactivating")
    done = out.is_dir()
    if not done and (state == "failed" or (given["wait"] and not runs)):
        # Told once; the next call starts again.
        module.run_command(["systemctl", "reset-failed", unit])
        module.fail_json(msg=explain(log))
    if given["wait"]:
        message = f"Still compiling {given['id']}. Repeat the command later, it continues. Progress: {log}"
        module.exit_json(changed=False, ready=done, msg="" if done else message)
    if done or runs:
        module.exit_json(changed=False)
    if [hashlib.sha256(text.encode()).hexdigest() for text in given["patches"]] != given["checksums"]:
        module.fail_json(msg="A patch changed while this command ran. Start again.")

    user = pwd.getpwnam(given["user"])
    free_gb = shutil.disk_usage(home).free // 10**9
    source = home / "src" / given["name"]
    # A repeated build adds little to its `target`.
    needed_gb = given["free_gb"] // 4 if (source / "target").is_dir() else given["free_gb"]
    if free_gb < needed_gb:
        module.fail_json(
            msg=f"The build needs {needed_gb} GB below {home}, {free_gb} GB are free. "
            "sv_build_host moves it to another server."
        )
    taken = {other for cpu in pinned() for other in siblings(cpu)}
    cpus = choose(os.sched_getaffinity(0), taken, bool(processes()))
    if not cpus:
        module.fail_json(
            msg="Every CPU core here belongs to the validator. Set sv_build_host to build elsewhere."
        )

    shutil.rmtree(job, ignore_errors=True)
    for directory, mode in (
        (home / "src", 0o700),
        (home / "out", 0o755),
        (home / "logs", 0o755),
        (job, 0o700),
    ):
        directory.mkdir(mode=mode, parents=True, exist_ok=True)
        os.chown(directory, user.pw_uid, user.pw_gid)
    files = {f"{number:03}.patch": text for number, text in enumerate(given["patches"])}
    files["build.sh"] = given["script"]
    files["run.sh"] = SCRIPT.format(
        **{key: shlex.quote(str(value)) for key, value in (
            ("source", source), ("git", given["git"]), ("commit", given["commit"]),
            ("job", job), ("out", out),
        )},
        apply="\n".join(
            f"git apply --whitespace=nowarn {shlex.quote(str(job / name))}"
            for name in files if name != "build.sh"
        ),
        artifacts=" ".join(map(shlex.quote, given["artifacts"])),
    )  # fmt: skip
    for name, text in files.items():
        (job / name).write_text(text)
        os.chown(job / name, user.pw_uid, user.pw_gid)
    log.unlink(missing_ok=True)

    properties = {
        "User": given["user"],
        "CPUAffinity": " ".join(map(str, cpus)),
        "CPUSchedulingPolicy": "idle",
        "IOSchedulingClass": "idle",
        "OOMScoreAdjust": "1000",  # out of memory, the kernel ends the build and not the validator
        "NoNewPrivileges": "yes",
        "PrivateTmp": "yes",
        "ProtectHome": "yes",
        "ProtectSystem": "strict",
        "ReadWritePaths": str(home),
        "InaccessiblePaths": "-/etc/sv-manager",
        "StandardOutput": f"append:{log}",
        "StandardError": f"append:{log}",
    }
    module.run_command(
        [
            "systemd-run", "--quiet", "--unit", unit,
            *(word for name, value in properties.items() for word in ("--property", f"{name}={value}")),
            "--setenv", f"HOME={home}", "--setenv", f"PATH={home}/.cargo/bin:/usr/local/bin:/usr/bin:/bin",
            "/bin/bash", str(job / "run.sh"),
        ],
        check_rc=True,
    )  # fmt: skip
    module.exit_json(changed=True)


if __name__ == "__main__":
    main()
