import subprocess
import sys
import time
import unittest

import _paths

APP = """
import os, sys
sys.path.insert(0, sys.argv[1])
from nonsteamapps import beside

def follow(app):
    beside.ended(app, None)
    beside.log("the job that follows the app ended")

def fail(app):
    raise OSError("this job failed")

print("the launcher's line")
beside.start([follow, fail], lambda: beside.log("before"), lambda: beside.log("after"))
os.execvp("sleep", ["sleep", sys.argv[2]])
"""


class HelperTests(unittest.TestCase):
    def start(self, seconds):
        app = subprocess.Popen([sys.executable, "-B", "-c", APP, str(_paths.LIB), seconds], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(app.stdout.close)
        self.addCleanup(app.wait)
        self.addCleanup(app.kill)
        return app

    def test_its_jobs_run_until_the_app_ends_and_one_that_fails_leaves_the_others_running(self):
        output = self.start("0.5").communicate(timeout=20)[0]
        for line in ("before\n", "OSError: this job failed\n", "the job that follows the app ended\n", "after\n"):
            self.assertEqual(output.count(line), 1, output)
        self.assertEqual(output.count("the launcher's line\n"), 1)

    def test_steam_ending_the_helper_with_the_app_still_brings_back_what_it_changed(self):
        app = self.start("30")
        output = ""
        while not output.endswith("before\n"):
            line = app.stdout.readline()
            self.assertTrue(line, output)
            output += line
        helper = subprocess.run(["pgrep", "-P", str(app.pid)], capture_output=True, text=True).stdout.strip()
        subprocess.run(["kill", "-TERM", helper], check=True)
        deadline = time.monotonic() + 10
        while subprocess.run(["pgrep", "-P", str(app.pid), "-r", "S,R"], capture_output=True).stdout and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIsNone(app.poll())
        app.kill()
        output += app.communicate(timeout=10)[0]
        self.assertEqual((output.count("before\n"), output.count("after\n")), (1, 1), output)
