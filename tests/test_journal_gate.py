"""ops/journal_gate.py: random afternoon slot (12:00-17:59 KST, never the same hour as yesterday), state file, publish gating."""
import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import helpers
from helpers import REPO
from test_publish_ops import seed_before_first_testflight

SCRIPT = REPO / "ops" / "journal_gate.py"
OPS = REPO / "ops"


class JournalGate(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mossgarden-slot-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.slot = self.tmp / "q" / "slot.json"
        self.calls = self.tmp / "calls"

    def run_gate(self, now, publish="echo 'publish_daily: pushed some-slug'", **extra):
        cmd = "echo x >> %s; %s" % (self.calls, publish)
        env = helpers.isolated_env(self.tmp / "home", MOSSGARDEN_SLOT_FILE=str(self.slot), MOSSGARDEN_NOW=now, MOSSGARDEN_PUBLISH_CMD=cmd, **extra)
        return subprocess.run(["python3", str(SCRIPT)], capture_output=True, text=True, env=env)

    def state(self):
        return json.loads(self.slot.read_text())

    def n_calls(self):
        return len(self.calls.read_text().split()) if self.calls.exists() else 0

    def write(self, **kw):
        self.slot.parent.mkdir(parents=True, exist_ok=True)
        self.slot.write_text(json.dumps(kw))

    def test_draw_in_range_and_never_yesterdays_hour(self):
        for i in range(24):
            prev_hour = 12 + i % 6
            self.write(date="2026-11-12", time="%02d:%02d" % (prev_hour, i % 60), published=True)
            r = self.run_gate("2026-11-13 08:00")           # before any slot: only draws
            self.assertEqual(r.returncode, 0, r.stderr)
            t = self.state()["time"]
            h, m = int(t[:2]), int(t[3:])
            self.assertTrue(12 <= h <= 17 and 0 <= m <= 59, t)
            self.assertNotEqual(h, prev_hour)

    def test_date_rollover_moves_current_to_prev(self):
        self.write(date="2026-11-12", time="14:20", published=True)
        self.run_gate("2026-11-13 09:00")
        s = self.state()
        self.assertEqual((s["date"], s["prev_date"], s["prev_time"], s["published"]), ("2026-11-13", "2026-11-12", "14:20", False))
        self.assertNotEqual(s["time"][:2], "14")
        self.assertEqual(self.n_calls(), 0)

    def test_first_run_without_state_file(self):
        self.run_gate("2026-11-13 09:00")
        s = self.state()
        self.assertEqual((s["date"], s["prev_time"], s["published"]), ("2026-11-13", None, False))

    def test_no_publish_before_slot_time(self):
        self.write(date="2026-11-13", time="15:30", published=False)
        self.run_gate("2026-11-13 15:29")
        self.assertEqual(self.n_calls(), 0)
        self.run_gate("2026-11-13 15:30")
        self.assertEqual(self.n_calls(), 1)
        self.assertTrue(self.state()["published"])

    def test_already_published_is_ignored(self):
        self.write(date="2026-11-13", time="13:00", published=True)
        self.run_gate("2026-11-13 16:00")
        self.assertEqual(self.n_calls(), 0)

    def test_skip_and_failure_keep_false_and_retry(self):
        for out in ("echo 'publish_daily: SKIP — working tree is not clean'", "echo boom; exit 1"):
            self.write(date="2026-11-13", time="13:00", published=False)
            self.run_gate("2026-11-13 13:15", publish=out)
            self.assertFalse(self.state()["published"], out)
        self.write(date="2026-11-13", time="13:00", published=False)
        self.run_gate("2026-11-13 13:30", publish="echo 'publish_daily: nothing to publish'")
        self.assertTrue(self.state()["published"])

    def test_gives_up_after_1845(self):
        self.write(date="2026-11-13", time="13:00", published=False)
        self.run_gate("2026-11-13 18:46")
        self.assertEqual(self.n_calls(), 0)
        self.run_gate("2026-11-13 18:45")
        self.assertEqual(self.n_calls(), 1)

    def test_seed_is_deterministic(self):
        times = []
        for n in range(2):
            self.slot.unlink(missing_ok=True)
            self.run_gate("2026-11-13 08:00", MOSSGARDEN_SEED="7")
            times.append(self.state()["time"])
        self.assertEqual(times[0], times[1])

    def test_pending_live_output_does_not_close_the_slot(self):
        """Critical 1: publish_daily.sh prints a "pushed <slug>" line before the live check, and a run whose Pages deploy is still down ends
        with "pending-live <slug>" (or a "FAILED —" line). The gate must NOT treat that as a done day — otherwise the DeployRetry slot would
        close on the first tick and the next tick would never come."""
        self.write(date="2026-11-13", time="13:00", published=False)
        pending = ("echo '[now] publish_daily: committed x'; echo '[now] publish_daily: pushed x (origin/main updated)'; "
                   "echo '[now] publish_daily: live not up yet — starting a fresh deploy run'; "
                   "echo '[now] publish_daily: pending-live x (dispatch 1/2) — retry on the next tick'")
        self.run_gate("2026-11-13 13:15", publish=pending)
        self.assertFalse(self.state()["published"], "pending-live must leave the slot open")
        self.run_gate("2026-11-13 13:30", publish="echo '[now] publish_daily: FAILED — live check still failing after 2 new deploy run(s); leaving the slot open'")
        self.assertFalse(self.state()["published"], "FAILED must leave the slot open")
        self.run_gate("2026-11-13 13:45", publish="echo '[now] publish_daily: deployed x'")
        self.assertTrue(self.state()["published"], "deployed must close the slot")

    def test_pending_slot_slugs_do_not_close_the_slot(self):
        for slug in ("slot", "slot-petal"):
            with self.subTest(slug=slug):
                self.write(date="2026-11-13", time="13:00", published=False)
                pending = "echo 'publish_daily: pushed %s'; echo 'publish_daily: pending-live %s (dispatch 0/2) — retry on the next tick'" % (slug, slug)
                self.run_gate("2026-11-13 13:15", publish=pending)
                self.assertFalse(self.state()["published"])

    def test_draw_function(self):
        import sys
        sys.path.insert(0, str(OPS))
        import journal_gate as jg
        rng = random.Random(1)
        for _ in range(200):
            t = jg.draw("14:05", rng)
            self.assertTrue("12:00" <= t <= "17:59" and t[:2] != "14", t)

    def test_plist_template_has_the_afternoon_ticks(self):
        text = (OPS / "rest.ipe.mossgarden-publish.plist.template").read_text()
        self.assertIn("ops/journal_gate.sh", text)
        self.assertEqual(text.count("<key>Hour</key>"), 28)
        self.assertNotIn("<integer>19</integer>", text)


@unittest.skipUnless((REPO / "vendor" / "ipe_web_kit").is_dir(), "vendor/ipe_web_kit not installed")
class GateRetriesLiveCheck(unittest.TestCase):
    """Critical 1, end to end: the gate must only close the slot when the day is really live. A live check that fails keeps the slot open
    (published=false) and the NEXT gate tick calls publish_daily.sh again, which only re-checks the live site (its pending branch) — once the
    site is up it prints "deployed" and the gate closes the slot. No real gh, network, or push is used."""
    TODAY = "2026-11-15"
    GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

    def git(self, *args, cwd):
        r = subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **self.GIT_ENV}, capture_output=True, text=True)
        assert r.returncode == 0, (args, r.stderr)
        return r.stdout.strip()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mossgarden-gate-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        origin = self.tmp / "origin.git"
        self.git("init", "-q", "--bare", "-b", "main", str(origin), cwd=self.tmp)
        self.git("push", "-q", str(origin), "HEAD:refs/heads/main", cwd=REPO)
        self.clone = self.tmp / "ipe-publish" / "mossgarden-rest"
        self.git("clone", "-q", str(origin), str(self.clone), cwd=self.tmp)
        shutil.copytree(REPO / "vendor", self.clone / "vendor", dirs_exist_ok=True)
        self.git("config", "--local", "ipe.publishClone", "true", cwd=self.clone)
        # review today's post so the first publish_daily.sh run actually pushes it
        for f in sorted((self.clone / "content" / "journal").glob("%s-*.md" % self.TODAY)):
            text = re.sub(r"^copy_review:.*\n", "", f.read_text(encoding="utf-8"), flags=re.M)
            f.write_text(text.replace("\n---\n", "\ncopy_review: iris %s\n---\n" % self.TODAY, 1), encoding="utf-8")
        seed_before_first_testflight(self.clone, self.TODAY)
        self.slot = self.tmp / "slot.json"
        self.state = self.tmp / "live.state"
        # live check flips from FAIL to OK on the second tick (the deploy finishes in between)
        self.flag = self.tmp / "live-ok"
        self.live = self.tmp / "live.sh"
        self.live.write_text('#!/bin/bash\n[ -f "%s" ]\n' % self.flag, encoding="utf-8")
        self.live.chmod(0o755)
        self.dispatch = self.tmp / "dispatch.sh"
        self.dispatch.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        self.dispatch.chmod(0o755)
        self.failed_dispatch = self.tmp / "failed-dispatch.sh"
        self.failed_dispatch.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
        self.failed_dispatch.chmod(0o755)

    def run_gate(self, now, **extra):
        opts = {"MOSSGARDEN_SLOT_FILE": str(self.slot), "MOSSGARDEN_NOW": now,
                "MOSSGARDEN_PUBLISH_DIR": str(self.clone), "MOSSGARDEN_TODAY": self.TODAY, "MOSSGARDEN_CHECK_CMD": "true",
                "MOSSGARDEN_KIT_CHECK_CMD": "true", "MOSSGARDEN_LIVE_WAIT": "0", "MOSSGARDEN_LIVE_CHECK_CMD": str(self.live),
                "MOSSGARDEN_LIVE_STATE": str(self.state), "MOSSGARDEN_LIVE_DISPATCH_CMD": str(self.dispatch),
                "MOSSGARDEN_INDEXNOW_CMD": "true", **self.GIT_ENV}
        opts.update(extra)
        if opts["MOSSGARDEN_LIVE_DISPATCH_CMD"] is None:
            del opts["MOSSGARDEN_LIVE_DISPATCH_CMD"]
        return subprocess.run(["python3", str(SCRIPT)], capture_output=True, text=True, env=helpers.isolated_env(self.tmp / "home", **opts))

    def published(self):
        return json.loads(self.slot.read_text())["published"]

    def assert_gate_stays_open(self, dispatch_cmd):
        self.slot.parent.mkdir(parents=True, exist_ok=True)
        self.slot.write_text(json.dumps({"date": self.TODAY, "time": "13:00", "published": False}))
        opts = {"PATH": "/usr/bin:/bin", "MOSSGARDEN_LIVE_DISPATCH_CMD": dispatch_cmd}
        r1 = self.run_gate("%s 13:15" % self.TODAY, **opts)
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertIn("publish_daily: pushed first-testflight", r1.stdout)
        terminal = [line for line in r1.stdout.splitlines() if "publish_daily:" in line][-1]
        self.assertRegex(terminal, r"publish_daily: pending-live first-testflight \(dispatch \d+/2\)")
        self.assertFalse(self.published(), r1.stdout)
        self.assertTrue(self.state.exists())
        r2 = self.run_gate("%s 13:30" % self.TODAY, **opts)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        terminal = [line for line in r2.stdout.splitlines() if "publish_daily:" in line][-1]
        self.assertRegex(terminal, r"publish_daily: pending-live first-testflight \(dispatch \d+/2\)")
        self.assertFalse(self.published(), r2.stdout)
        self.assertTrue(self.state.exists())

    def test_default_dispatch_without_gh_never_closes_the_gate(self):
        self.assert_gate_stays_open(None)

    def test_empty_dispatch_command_never_closes_the_gate(self):
        self.assert_gate_stays_open("")

    def test_failed_dispatch_never_closes_the_gate(self):
        self.assert_gate_stays_open(str(self.failed_dispatch))

    def test_live_failure_keeps_the_slot_open_and_the_next_tick_closes_it(self):
        self.slot.parent.mkdir(parents=True, exist_ok=True)
        self.slot.write_text(json.dumps({"date": self.TODAY, "time": "13:00", "published": False}))
        # tick 1: publish happens, live is down -> pending-live -> gate must NOT close the slot
        r1 = self.run_gate("%s 13:15" % self.TODAY)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertIn("pending-live", r1.stdout)
        self.assertFalse(self.published(), "a pending-live day must stay open")
        self.assertTrue(self.state.exists(), "the pending slot must be recorded for the next tick")
        # tick 2: live is up now -> the gate calls publish_daily.sh again, which only re-checks live -> "deployed" -> the slot closes
        self.flag.write_text("", encoding="utf-8")
        r2 = self.run_gate("%s 13:30" % self.TODAY)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("deployed", r2.stdout)
        self.assertTrue(self.published(), "the day is done once the site is live")
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
