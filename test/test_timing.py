"""Tests for test/timing.py: a slow machine gets more time, slow code doesn't.
usage (from the repository root): python3 -I -m unittest discover -s test -p 'test_*.py'
"""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import timing  # noqa: E402


class Within(unittest.TestCase):
    def passes(self, taken, slower):
        """Does work that takes so many seconds pass a limit of 1, on a machine so many times slower?"""
        with unittest.mock.patch.object(timing.time, "process_time", side_effect=[0, taken]), \
                unittest.mock.patch.object(timing, "reference", return_value=timing.REFERENCE * slower):
            try:
                with timing.within(self, 1):
                    pass
            except self.failureException:
                return False
        return True

    def test_limit_grows_only_on_a_slower_machine(self):
        for taken, slower, expected in ((0.9, 1, True), (1.1, 1, False), (4, 5, True), (6, 5, False),
                                        (1.1, 0.5, False), (0.9, 0.5, True)):
            with self.subTest(taken=taken, slower=slower):
                self.assertEqual(self.passes(taken, slower), expected)

    def test_an_error_in_the_work_is_not_hidden(self):
        with self.assertRaises(KeyError), timing.within(self, 0):
            raise KeyError


if __name__ == "__main__":
    unittest.main()
