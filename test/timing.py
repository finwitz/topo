"""Time limits for tests that follow the machine's speed.

A limit is in seconds on the machine it was written on. A slower one gets more: when a piece of work is
over its limit, a fixed piece of work is timed right after it, and the limit grows by as much as that is
slower than it was there. A job that macOS runs in the background is about five times slower, GitHub's
Windows machine about three. Processor time is counted, so waiting for other programs isn't.
"""
import contextlib
import re
import statistics
import time

REFERENCE = 0.005  # seconds that reference() takes on the machine the limits were written on
WORD = re.compile(r"(?P<word>[a-z]+)(?P<number>\d+)|\s+")


def reference():
    """Seconds of processor time for a fixed piece of work like the readers': matching, slicing, counting."""
    times = []
    for _ in range(5):
        start, seen = time.process_time(), {}
        for i in range(2500):
            for m in WORD.finditer(f"get{i} post{i} put{i} delete{i}"):
                seen[m.group("word")] = seen.get(m.group("word"), 0) + len(m.group()[1:])
        times.append(time.process_time() - start)
    return statistics.median(times)


@contextlib.contextmanager
def within(test, seconds):
    """Fail the test when the block takes longer than so many seconds, scaled to the machine's speed."""
    start = time.process_time()
    yield
    taken = time.process_time() - start
    if taken >= seconds:
        slower = max(1, reference() / REFERENCE)
        test.assertLess(taken, seconds * slower, f"the limit is {seconds} s, on a machine {slower:.1f} times slower")
