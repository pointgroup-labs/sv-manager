"""Pass a vote history to a process that already waits for it on another host."""

import hashlib
import os
import select
import time

HEADER = 40  # length and SHA-256


class NoVotes(Exception):
    """Nothing usable arrived, so the identity must not be taken."""


def pack(votes):
    return len(votes).to_bytes(8, "big") + hashlib.sha256(votes).digest() + votes


def receive(pipe, deadline):
    """Return the votes from the named pipe `pipe`, or raise NoVotes. An empty message cancels."""
    # Opened for writing too, or the pipe would report its end before the first writer comes.
    descriptor, received, size = os.open(pipe, os.O_RDWR), b"", HEADER
    try:
        while len(received) < size:
            if not select.select([descriptor], [], [], max(0, deadline - time.time()))[0]:
                raise NoVotes("no votes arrived in time")
            received += os.read(descriptor, 1 << 20)
            if len(received) >= HEADER:
                size = HEADER + int.from_bytes(received[:8], "big")
    finally:
        os.close(descriptor)
    votes = received[HEADER:]
    if hashlib.sha256(votes).digest() != received[8:HEADER]:
        raise NoVotes("the votes arrived damaged")
    if not votes:
        raise NoVotes("cancelled")
    return votes
