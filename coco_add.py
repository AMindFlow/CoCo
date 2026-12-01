"""Installable entry point for the acceptance fixture."""

import re
import sys


def main() -> int:
    operands = sys.argv[1:]
    if len(operands) != 2:
        print("coco-add: expected exactly two arguments", file=sys.stderr)
        return 2
    if any(re.fullmatch(r"[+-]?[0-9]+", operand) is None for operand in operands):
        print("coco-add: both arguments must be decimal integers", file=sys.stderr)
        return 2

    # The CLI accepts any decimal operand that fits in argv.
    sys.set_int_max_str_digits(0)
    left, right = map(int, operands)
    print(left + right)
    return 0
