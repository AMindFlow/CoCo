"""Installation acceptance checks for the approved coco-add Oracle."""

from pathlib import Path
import subprocess
import sys
import unittest


class InstalledCocoAdd(unittest.TestCase):
    def invoke(self, *arguments):
        command = Path(sys.executable).with_name("coco-add")
        return subprocess.run(
            [str(command), *arguments],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )

    def assert_sum(self, arguments, expected):
        result = self.invoke(*arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, expected)
        self.assertEqual(result.stderr, b"")

    def assert_input_error(self, arguments, explanation):
        result = self.invoke(*arguments)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        message = result.stderr.decode("utf-8")
        self.assertNotIn("NotImplementedError", message)
        self.assertRegex(message, explanation)

    def test_positive_integers(self):
        self.assert_sum(("2", "3"), b"5\n")

    def test_negative_integer(self):
        self.assert_sum(("-2", "3"), b"1\n")

    def test_explicit_positive_sign_and_cancellation(self):
        self.assert_sum(("+7", "-7"), b"0\n")

    def test_non_integer(self):
        self.assert_input_error(("two", "3"), r"(?i)\bintegers?\b|整数")

    def test_missing_argument(self):
        self.assert_input_error(("2",), r"(?i)\b(?:two|2)\b|\b(?:integer|left)\s+(?:integer|right)\b|两个")

    def test_extra_argument(self):
        self.assert_input_error(("2", "3", "4"), r"(?i)\b(?:two|2)\b|\b(?:integer|left)\s+(?:integer|right)\b|两个")
