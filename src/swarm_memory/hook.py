#!/usr/bin/env python3
"""Phase 2 observe-and-log hook (MUD-850). One entry point for SessionStart,
UserPromptSubmit, PostToolUse, PostToolUseFailure and SessionEnd.

It reads the hook payload on stdin, writes records to the store and always
exits 0, so it can neither fail nor block a tool call. It prints nothing unless
a notice's switch is on in the ``config.json`` beside the store (MUD-865 D26)
and there is something to say. It then prints one JSON object that hands Claude
Code the notice as additional context, flushes it, and only then logs the
notice as delivered (``observe.confirm``). A write that fails logs nothing,
prints nothing more and still exits 0: stdout is then pointed at /dev/null, so
the interpreter's own flush at exit cannot fail as well. Run it with ``python3 -I -S <path>/hook.py [--db PATH]``: ``-I``
and ``-S`` keep site-packages and environment variables out of a process that
starts on every tool call. The store is ``--db``, else ``$SWARM_MEMORY_DB``,
else ``~/.local/share/swarm-memory/observe.sqlite3``.
"""

import os
import sys
import time

T0 = time.perf_counter()


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    db = argv[1] if len(argv) >= 2 and argv[0] == "--db" else None
    try:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from swarm_memory import observe

        delivery = observe.run(sys.stdin.read(), db_arg=db, t0=T0)
        if delivery is not None:
            try:
                sys.stdout.write(delivery.out)
                sys.stdout.flush()
            except BaseException:
                _silence_stdout()
                raise
            # A notice counts as delivered only once it was written and flushed (MUD-871).
            observe.confirm(delivery)
    except BaseException as exc:  # noqa: BLE001 - observe.run counts its own errors: this is the package failing to load or stdout failing
        _count_outside_store(db, exc)
    return 0


def _silence_stdout() -> None:
    """After a failed write the text is still in the stdout buffer, and the
    interpreter flushes it again at exit: on a closed pipe that fails too, and
    the process exits 120 with a line on stderr. Point fd 1 at /dev/null, so
    that last flush succeeds and the hook still exits 0 and says nothing."""
    try:
        null = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(null, sys.stdout.fileno())
        finally:
            os.close(null)
    except BaseException:  # noqa: BLE001 - a stand-in stdout has no file descriptor, and this must not raise
        pass


def _count_outside_store(db, exc) -> None:
    """Count, in the side file, an error the store code could not: the package
    failing to load, or stdout failing to take a notice. A notice whose write
    failed logs no ``delivered`` row, so a same-file notice is offered again."""
    try:
        path = db or os.environ.get("SWARM_MEMORY_DB") or os.path.join(
            os.path.expanduser("~"), ".local", "share", "swarm-memory", "observe.sqlite3")
        if os.path.dirname(path):
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(f"{path}.errors.log", os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        try:
            os.write(fd, f"{time.time():.3f}\thook.py\t\t{type(exc).__name__}\n".encode())
        finally:
            os.close(fd)
    except BaseException:  # noqa: BLE001
        pass


if __name__ == "__main__":
    main()
    sys.exit(0)
