import subprocess
import sys
import unittest

import _fakes
import _paths

APP = """
import os, subprocess, sys
sys.path.insert(0, sys.argv[1])
from nonsteamapps import beside

def follow(app):
    beside.ended(app, None)
    beside.log("the job that follows the app ended")

def fail(app):
    raise OSError("this job failed")

def last():
    beside.log("after")
    subprocess.run(["sh", "-c", "sleep 0.5; echo set back"])

print("the launcher's line")
beside.start([follow, fail], lambda: beside.log("before"), last)
os.execvp("sleep", ["sleep", sys.argv[2]])
"""


class HelperTests(unittest.TestCase):
    def start(self, seconds):
        app = subprocess.Popen([sys.executable, "-B", "-c", APP, str(_paths.LIB), seconds], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(app.stdout.close)
        self.addCleanup(app.wait)
        self.addCleanup(app.kill)
        return app

    def read(self, app, last):
        """What ``app`` and its helper print until the line ``last``."""
        output = ""
        while not output.endswith(last):
            line = app.stdout.readline()
            self.assertTrue(line, output)
            output += line
        return output

    def helper(self, app, *state):
        return subprocess.run(["pgrep", "-P", str(app.pid), *state], capture_output=True, text=True, check=False).stdout.strip()

    def test_its_jobs_run_until_the_app_ends_and_one_that_fails_leaves_the_others_running(self):
        output = self.start("0.5").communicate(timeout=20)[0]
        for line in ("before\n", "OSError: this job failed\n", "the job that follows the app ended\n", "after\n", "set back\n"):
            self.assertEqual(output.count(line), 1, output)
        self.assertEqual(output.count("the launcher's line\n"), 1)

    def test_steam_ending_the_helper_with_the_app_still_brings_back_what_it_changed(self):
        for signals in (("TERM",), ("TERM", "HUP")):
            with self.subTest(signals=signals):
                app = self.start("30")
                output = self.read(app, "before\n")
                for name in ("STOP", *signals, "CONT"):
                    subprocess.run(["kill", f"-{name}", self.helper(app)], check=True)
                self.assertTrue(_fakes.wait_for(lambda: not self.helper(app, "-r", "S,R")), "it goes on without a word")
                self.assertIsNone(app.poll())
                app.kill()
                output += app.communicate(timeout=10)[0]
                self.assertEqual((output.count("before\n"), output.count("after\n")), (1, 1), output)

    def test_a_second_round_of_signals_does_not_end_the_command_that_brings_it_back(self):
        app = self.start("30")
        self.read(app, "before\n")
        helper = self.helper(app)
        subprocess.run(["kill", "-TERM", helper], check=True)
        self.read(app, "after\n")
        self.assertTrue(_fakes.wait_for(lambda: subprocess.run(["pkill", "-TERM", "-x", "sh", "-P", helper], check=False).returncode == 0))
        self.read(app, "set back\n")
