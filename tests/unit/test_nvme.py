import ctypes

from nvme import NVME_ADMIN_COMMAND, AdminCommand, metrics


def test_the_command_has_the_size_the_kernel_expects():
    assert ctypes.sizeof(AdminCommand) == 72 == NVME_ADMIN_COMMAND >> 16 & 0x3FFF


def test_metrics():
    text = metrics({"nvme0": bytes([0, 0, 0, 100, 10, 7]) + bytes(506), "nvme1": None})
    assert 'sv_nvme_used_percent{device="nvme0"} 7' in text
    assert 'sv_nvme_readable{device="nvme1"} 0' in text
    assert 'sv_nvme_failing{device="nvme1"}' not in text


def test_no_disk_is_valid_too():
    assert metrics({}).endswith("\n")
