"""Read the health of NVMe disks. `make doctor` imports it; `sv-disk-health.service` runs it on its own."""

import ctypes
import fcntl
import glob
import os
import re
import sys

NVME_ADMIN_COMMAND = 0xC0484E41  # _IOWR('N', 0x41, struct nvme_admin_cmd)
GET_LOG_PAGE, HEALTH_LOG, ALL_NAMESPACES = 0x02, 0x02, 0xFFFFFFFF


class AdminCommand(ctypes.Structure):
    """`struct nvme_admin_cmd` of linux/nvme_ioctl.h."""

    _fields_ = [
        ("opcode", ctypes.c_uint8),
        ("flags", ctypes.c_uint8),
        ("reserved", ctypes.c_uint16),
        ("namespace", ctypes.c_uint32),
        ("cdw2", ctypes.c_uint32),
        ("cdw3", ctypes.c_uint32),
        ("metadata", ctypes.c_uint64),
        ("address", ctypes.c_uint64),
        ("metadata_length", ctypes.c_uint32),
        ("length", ctypes.c_uint32),
        *((f"cdw{n}", ctypes.c_uint32) for n in range(10, 16)),
        ("timeout_ms", ctypes.c_uint32),
        ("result", ctypes.c_uint32),
    ]


def controllers():
    return sorted(path for path in glob.glob("/dev/nvme[0-9]*") if re.fullmatch(r"/dev/nvme\d+", path))


def read_log(device):
    """Return the health log of a controller."""
    log = ctypes.create_string_buffer(512)
    command = AdminCommand(
        opcode=GET_LOG_PAGE,
        namespace=ALL_NAMESPACES,
        address=ctypes.addressof(log),
        length=len(log),
        cdw10=(len(log) // 4 - 1) << 16 | HEALTH_LOG,
        timeout_ms=5000,
    )
    descriptor = os.open(device, os.O_RDONLY)
    try:
        status = fcntl.ioctl(descriptor, NVME_ADMIN_COMMAND, command)
    finally:
        os.close(descriptor)
    if status:
        raise OSError(f"{device} answered with NVMe status {status:#x}")
    return log.raw


def health(log):
    """Return the used share of the rated writes, the spare blocks, and whether the disk reports a failure."""
    warning, spare, spare_limit, used = log[0], log[3], log[4], log[5]
    # Spare blocks low, unreliable, or read-only; the other bits are temperature and backup power.
    return {"used": used, "spare": spare, "failing": bool(warning & 0b1101) or spare < spare_limit}


def metrics(logs):
    """Return `{device: log or None}` in the text format of Prometheus."""
    lines = ["# TYPE sv_nvme_readable gauge"]
    lines += [f'sv_nvme_readable{{device="{name}"}} {int(log is not None)}' for name, log in logs.items()]
    found = {name: health(log) for name, log in logs.items() if log is not None}
    for metric, key in (("used_percent", "used"), ("spare_percent", "spare"), ("failing", "failing")):
        lines.append(f"# TYPE sv_nvme_{metric} gauge")
        lines += [f'sv_nvme_{metric}{{device="{name}"}} {int(disk[key])}' for name, disk in found.items()]
    return "\n".join(lines) + "\n"


def main(target):
    logs = {}
    for device in controllers():
        try:
            log = read_log(device)
        except OSError as error:
            print(error, file=sys.stderr)
            log = None
        logs[os.path.basename(device)] = log
    with open(f"{target}.new", "w") as file:
        os.fchmod(file.fileno(), 0o644)
        file.write(metrics(logs))
    os.replace(f"{target}.new", target)


if __name__ == "__main__":
    main(sys.argv[1])
