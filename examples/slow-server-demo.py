#!/usr/bin/env python3
"""Simulate a server that slows down tenfold, then recovers. No real waiting."""

import argparse
import random

from smart_timeout import SmartTimeout, __version__

PHASES = [("fast", 0.2), ("slow", 2.0), ("fast again", 0.2)]


def main() -> None:
    parser = argparse.ArgumentParser(
        description=f"{__doc__} (smart-timeout {__version__})"
    )
    parser.add_argument("--calls", type=int, default=500, help="calls per phase")
    parser.add_argument("--seed", type=int, default=1, help="random seed")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    smart = SmartTimeout()
    fixed = (1.0, 10.0)

    print(f"{'phase':<12}{'typical':>8}{'smart':>8}{'1 s':>7}{'10 s':>7}{'timeout after':>16}")
    print(f"{'':<20}{'---- timed out ----':>22}")
    for name, typical in PHASES:
        smart_failed, fixed_failed = 0, [0, 0]
        for _ in range(args.calls):
            duration = rng.lognormvariate(0, 0.3) * typical
            timeout = smart.get("demo")
            if duration > timeout:
                smart_failed += 1
                smart.record_timeout("demo", timeout)
            else:
                smart.record("demo", duration)
            for i, limit in enumerate(fixed):
                fixed_failed[i] += duration > limit
        print(
            f"{name:<12}{typical:>6} s{smart_failed:>8}{fixed_failed[0]:>7}"
            f"{fixed_failed[1]:>7}{smart.get('demo'):>14.2f} s"
        )


if __name__ == "__main__":
    main()
