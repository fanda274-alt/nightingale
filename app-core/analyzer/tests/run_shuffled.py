"""Run the analyzer tests in a different order to catch tests that depend on
each other (stubs left in sys.modules and the like).

    python3 tests/run_shuffled.py --reverse          # modules in reverse order
    python3 tests/run_shuffled.py --seed 3           # modules shuffled
    python3 tests/run_shuffled.py --seed 3 --classes # test classes shuffled across modules
    python3 tests/run_shuffled.py --seed 3 --skip test_tj_timing

Modules are also *loaded* in that order, so module-level imports run in it.
"""

import argparse
import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def _classes(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            if any(isinstance(t, unittest.TestCase) for t in test):
                yield test
            else:
                yield from _classes(test)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int)
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--classes", action="store_true", help="shuffle test classes across modules")
    parser.add_argument("--skip", action="append", default=[], help="module to leave out")
    args = parser.parse_args(argv)

    names = sorted(f[:-3] for f in os.listdir(HERE)
                   if f.startswith("test_") and f.endswith(".py") and f[:-3] not in args.skip)
    rng = random.Random(args.seed)
    if args.reverse:
        names.reverse()
    elif args.seed is not None:
        rng.shuffle(names)
    print("order:", " ".join(names), file=sys.stderr)

    sys.path.insert(0, HERE)
    loader = unittest.TestLoader()
    suites = [loader.loadTestsFromName(name) for name in names]
    if args.classes:
        classes = [c for s in suites for c in _classes(s)]
        rng.shuffle(classes)
        suites = classes
    result = unittest.TextTestRunner(verbosity=1).run(unittest.TestSuite(suites))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
