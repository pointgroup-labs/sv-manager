import os
import threading
import time

import pytest
from votes import NoVotes, pack, receive


@pytest.fixture
def send(tmp_path):
    """Write the parts into a new pipe one by one, and return what arrives."""

    def run(*parts, seconds=5):
        pipe = tmp_path / "pipe"
        os.mkfifo(pipe)

        def write():
            for part in parts:
                with open(pipe, "wb") as file:
                    file.write(part)
                time.sleep(0.02)

        threading.Thread(target=write, daemon=True).start()
        return receive(pipe, time.time() + seconds)

    return run


def test_votes_arrive_whole(send):
    votes = os.urandom(3_000_000)
    assert send(pack(votes)) == votes


def test_parts_are_put_together(send):
    packed = pack(b"votes of the other host")
    assert send(packed[:5], packed[5:50], packed[50:]) == b"votes of the other host"


@pytest.mark.parametrize(
    "parts, reason",
    [
        ([], "in time"),
        ([pack(b"votes")[:-1]], "in time"),
        ([pack(b"votes")[:-1] + b"X"], "damaged"),
        ([pack(b"")], "cancelled"),
    ],
)
def test_nothing_less_is_accepted(send, parts, reason):
    with pytest.raises(NoVotes, match=reason):
        send(*parts, seconds=0.3)
