"""Retire a trusted subprocess group if its worker dies or its deadline expires.

The worker is the only holder of the sentinel pipe's write end. This guard and
its payload inherit no writer, so hard parent death is observable as EOF. The
payload stays in this guard's process group; no target repository is executed.
"""
import argparse
import os
import select
import signal
import subprocess
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--parent-fd', type=int, required=True)
    parser.add_argument('--pass-fds', default='')
    parser.add_argument('--max-seconds', type=float, required=True)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    inherited = tuple(int(value) for value in args.pass_fds.split(',') if value)
    if not command or args.max_seconds <= 0 or args.parent_fd in inherited:
        return 125
    deadline = time.monotonic() + args.max_seconds
    stopped = [False]
    for number in [signal.SIGTERM, signal.SIGINT]:
        signal.signal(number, lambda *_: stopped.__setitem__(0, True))
    def parent_gone():
        ready, _, _ = select.select([args.parent_fd], [], [], 0)
        return bool(ready) and os.read(args.parent_fd, 1) == b''
    if parent_gone(): return 125
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL, pass_fds=inherited)
    try:
        while True:
            if parent_gone() or stopped[0] or time.monotonic() >= deadline:
                # Ignore our own TERM while giving trusted child cleanup a short grace.
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                os.killpg(os.getpgrp(), signal.SIGTERM)
                until = time.monotonic() + 1
                while child.poll() is None and time.monotonic() < until:
                    time.sleep(.02)
                # Also retires this guard and any remaining descendant, never a later group.
                os.killpg(os.getpgrp(), signal.SIGKILL)
                return 124
            result = child.poll()
            if result is not None:
                return result if result >= 0 else 128 - result
            select.select([args.parent_fd], [], [], .02)
    finally:
        os.close(args.parent_fd)


if __name__ == '__main__':
    raise SystemExit(main())
