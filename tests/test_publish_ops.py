"""ops/install_launchd.sh and ops/publish_daily.sh: install checks (KST, publish clone) and the publish path against a throw-away bare origin (no network, no real push)."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import helpers
from helpers import REPO

OPS = REPO / "ops"
JOURNAL_LANGS = json.loads((REPO / "games.json").read_text(encoding="utf-8"))["langs"]
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def sh(cmd, cwd=None, env=None):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)


def git(*args, cwd, env=None):
    r = subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **GIT_ENV, **(env or {})}, capture_output=True, text=True)
    assert r.returncode == 0, (args, r.stderr)
    return r.stdout.strip()


def create_publish_origin(origin, prepare_snapshot=None):
    """Seed a local bare origin from HEAD's files without relying on checkout history."""
    git("init", "-q", "--bare", "-b", "main", str(origin), cwd=origin.parent)
    seed = origin.parent / "seed"
    seed.mkdir()
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "archive", "HEAD"], cwd=REPO, stdout=archive, check=True)
        archive.seek(0)
        subprocess.run(["tar", "-x", "-C", str(seed)], stdin=archive, check=True)
    if prepare_snapshot is not None:
        prepare_snapshot(seed)
    git("init", "-q", "-b", "main", cwd=seed)
    git("add", "-A", cwd=seed)
    git("commit", "-q", "-m", "seed", cwd=seed)
    git("push", "-q", str(origin), "HEAD:refs/heads/main", cwd=seed)


def seed_before_first_testflight(clone, today):
    """Use the real builder to prepare a temporary origin as it looked before the test day."""
    published_path = clone / "content" / "journal" / "published_at.json"
    if published_path.is_file():
        published = json.loads(published_path.read_text(encoding="utf-8"))
        if "first-testflight" in published:
            del published["first-testflight"]
            published_path.write_text(json.dumps(published, indent=2) + "\n", encoding="utf-8")

    previous_day = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
    result = sh(["python3", "scripts/build_site.py", "--today", previous_day], cwd=clone,
                env=helpers.isolated_env(clone.parent / "home"))
    assert result.returncode == 0, result.stdout + result.stderr
    if git("status", "--porcelain", cwd=clone):
        git("add", "-A", cwd=clone)
        git("commit", "-q", "-m", "test: prepare journal before the test day", cwd=clone)
        git("push", "-q", "origin", "HEAD:main", cwd=clone)


class InstallLaunchd(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.agents = self.tmp / "agents"

    def run_install(self, **extra):
        env = helpers.isolated_env(self.home, MOSSGARDEN_LAUNCH_AGENTS_DIR=str(self.agents), **extra)
        return sh(["bash", str(OPS / "install_launchd.sh")], env=env)

    def make_clone(self, branch="main"):
        clone = self.home / "ipe-publish" / "mossgarden-rest"
        clone.mkdir(parents=True)
        git("init", "-q", "-b", branch, cwd=clone)
        return clone

    def test_refuses_non_kst(self):
        self.make_clone()
        r = self.run_install(MOSSGARDEN_LOCAL_UTC_OFFSET="-0800")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not KST", r.stderr)
        self.assertFalse(self.agents.exists())

    def test_refuses_without_publish_clone(self):
        r = self.run_install(MOSSGARDEN_LOCAL_UTC_OFFSET="+0900")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("publish clone missing", r.stderr)
        self.assertFalse((self.agents / "rest.ipe.mossgarden-publish.plist").exists())

    def test_refuses_clone_not_on_main(self):
        self.make_clone(branch="feature/x")
        r = self.run_install(MOSSGARDEN_LOCAL_UTC_OFFSET="+0900")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not on main", r.stderr)

    def test_renders_plist_for_the_publish_clone_and_marks_it(self):
        clone = self.make_clone()
        r = self.run_install(MOSSGARDEN_LOCAL_UTC_OFFSET="+0900")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (self.agents / "rest.ipe.mossgarden-publish.plist").read_text()
        self.assertNotIn("__HOME__", text)
        self.assertIn("%s/ipe-publish/mossgarden-rest/ops/journal_gate.sh" % self.home, text)
        self.assertIn("<key>MOSSGARDEN_PUBLISH_DIR</key><string>%s/ipe-publish/mossgarden-rest</string>" % self.home, text)
        self.assertNotIn("Developer/mossgarden-rest", text.split("<plist", 1)[1])
        self.assertEqual(git("config", "--local", "ipe.publishClone", cwd=clone), "true")
        if shutil.which("plutil"):
            self.assertEqual(sh(["plutil", "-lint", str(self.agents / "rest.ipe.mossgarden-publish.plist")]).returncode, 0)

    def test_rejects_unsafe_home(self):
        r = self.run_install(MOSSGARDEN_HOME="/tmp/a&b", MOSSGARDEN_LOCAL_UTC_OFFSET="+0900", MOSSGARDEN_SKIP_CLONE_CHECK="1")
        self.assertNotEqual(r.returncode, 0)


# Frozen copies of a real post (they satisfy the build_site content rules); the tests plant them under TODAY.
POST_KO = '---\ntitle: "첫 TestFlight 빌드가 올라간 과정"\ndescription: "MVP를 끝내고 내부 테스트용 첫 빌드를 올리기까지, 배포 스크립트가 한 번 멈춘 이야기입니다."\n---\niOS용 방치형 게임 이끼정원의 첫 MVP를, 배포 스크립트가 첫 시도를 한 번 멈춰 세운 뒤에 내부 테스트용 TestFlight 1.0.0(1)로 올렸습니다. 처리에 3분쯤 걸렸고, 심사 제출이나 외부 공개는 하지 않았습니다.\n\n## MVP에 담은 것\n\n첫 MVP는 식물 8종, 오프라인 정산, 계절, 도감, 저장, 설정까지 담아 한 덩어리로 맞췄습니다. 그리고 내부 테스트용 TestFlight 1.0.0(1)로 올렸습니다. 업로드가 처리되는 데 3분쯤 걸렸고, 심사 제출이나 외부 공개는 하지 않았습니다.\n\n## 첫 시도는 실패했습니다\n\n배포 스크립트 안에서 테스트 통과 검사(그린 게이트)를 돌릴 때, 「번호를 올리지 않는다」는 환경 변수가 테스트 쪽으로 새어 들어가 테스트가 깨졌고, 스크립트는 그 자리에서 멈췄습니다. 멈춰 준 덕분에 잘못된 빌드는 올라가지 않았습니다. 하위 프로세스가 바깥 환경을 물려받지 않도록 고친 뒤에 다시 올렸습니다.\n\n배포가 번거로워도 테스트가 그린이 아니면 올리지 않는 규칙은 계속 가져갑니다.\n\n## 자주 묻는 질문\n\n### 이끼정원의 첫 TestFlight 빌드에는 무엇이 들어 있나요?\n식물 8종, 오프라인 정산, 계절, 도감, 저장, 설정이며 내부 테스트용 1.0.0(1)로 올렸습니다.\n\n### 이끼정원은 App Store 심사에 제출됐나요?\n아니요. 이 빌드는 내부 테스트용으로만 올렸고, 심사 제출은 하지 않았습니다.\n'
POST_EN = '---\ntitle: "How the first TestFlight build went up"\ndescription: "After finishing the MVP, the first internal build went up, but the deploy script stopped us once along the way."\n---\nThe first MVP of Moss Garden, an idle game for iOS, went up to TestFlight as 1.0.0 (1) for internal testing after a deploy script stopped the first attempt. Processing took about three minutes, and the build was not submitted for review or opened to external testers.\n\n## What was in the MVP\n\nThe first MVP came together with eight plants, offline settlement, seasons, a collection book, saving and settings. We then uploaded it to TestFlight as 1.0.0 (1) for internal testing. Processing took about three minutes, and we did not submit it for review or open it to external testers.\n\n## The first attempt failed\n\nWhen the deploy script ran the green gate, an environment variable meaning "don\'t bump the build number" leaked into the tests and broke them, and the script stopped right there. Thanks to that stop, no bad build was uploaded. We fixed it so child processes no longer inherit the outer environment, then uploaded again.\n\nDeploys can be a hassle, but we keep the rule: if the tests aren\'t green, nothing ships.\n\n## FAQ\n\n### What was in the first Moss Garden TestFlight build?\nEight plants, offline settlement, seasons, a collection book, saving and settings, uploaded as 1.0.0 (1) for internal testing.\n\n### Has Moss Garden been submitted for App Store review?\nNo. This build was only uploaded for internal testing, and we did not submit it for review.\n'


@unittest.skipUnless((REPO / "vendor" / "ipe_web_kit").is_dir(), "vendor/ipe_web_kit not installed")
class PublishDaily(unittest.TestCase):
    # A synthetic post (slug "synthetic-post", never a real journal slug) dated this day is planted in the seed (see seed_unbuilt_today): the tests must not depend on
    # which real posts the daily bot has already published, or on the wall clock (MOSSGARDEN_TODAY pins "today").
    TODAY = "2040-06-15"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.origin = self.tmp / "origin.git"
        create_publish_origin(self.origin, self.seed_unbuilt_today)
        self.clone = self.tmp / "ipe-publish" / "mossgarden-rest"
        git("clone", "-q", str(self.origin), str(self.clone), cwd=self.tmp)
        shutil.copytree(REPO / "vendor", self.clone / "vendor", dirs_exist_ok=True)
        git("config", "--local", "ipe.publishClone", "true", cwd=self.clone)
        self.add_translations_for_today()
        self.set_review(None)

    def seed_unbuilt_today(self, seed):
        """Make the seed's journal deterministic: drop real posts that are not built yet, add one unbuilt post dated TODAY (ko + en)."""
        journal = seed / "content" / "journal"
        for ko in journal.glob("????-??-??-*.md"):
            if ko.name.count(".") != 1:
                continue
            slug = ko.stem[len("2026-11-14-"):]
            if not (seed / "journal" / slug / "index.html").exists():
                for f in journal.glob(ko.stem + ".*md"):
                    f.unlink()
                ko.unlink(missing_ok=True)
        for suffix, text in (("", POST_KO), (".en", POST_EN)):
            (journal / ("%s-synthetic-post%s.md" % (self.TODAY, suffix))).write_text(text, encoding="utf-8")

    def add_translations_for_today(self):
        journal = self.clone / "content" / "journal"
        en = (journal / ("%s-synthetic-post.en.md" % self.TODAY)).read_text(encoding="utf-8")
        for lang in JOURNAL_LANGS:
            if lang in ("ko", "en"):
                continue
            (journal / ("%s-synthetic-post.%s.md" % (self.TODAY, lang))).write_text(en, encoding="utf-8")

    def push_journal(self, msg):
        git("add", "content/journal", cwd=self.clone)
        if sh(["git", "diff", "--cached", "--quiet"], cwd=self.clone).returncode:
            git("commit", "-q", "-m", msg, cwd=self.clone)
            git("push", "-q", "origin", "HEAD:main", cwd=self.clone)

    def run_publish(self, **extra):
        opts = {"MOSSGARDEN_PUBLISH_DIR": str(self.clone), "MOSSGARDEN_SKIP_NET": "1", "MOSSGARDEN_CHECK_CMD": "true",
                "MOSSGARDEN_TODAY": self.TODAY, **GIT_ENV, **extra}
        env = helpers.isolated_env(self.tmp / "home", **opts)
        return sh(["bash", str(OPS / "publish_daily.sh")], env=env)

    def head(self, repo):
        return git("rev-parse", "HEAD" if repo == self.clone else "main", cwd=repo)

    def set_review(self, value, en=True):
        """Set (or with value=None clear) today's copy_review line in the clone and push that to origin: the review state is part of the published main."""
        for f in sorted((self.clone / "content" / "journal").glob("%s-*.md" % self.TODAY)):
            if not en and f.name.endswith(".en.md"):
                continue
            text = re.sub(r"^copy_review:.*\n", "", f.read_text(encoding="utf-8"), flags=re.M)
            if value:
                text = text.replace("\n---\n", "\ncopy_review: %s\n---\n" % value, 1)
            f.write_text(text, encoding="utf-8")
        self.push_journal("test: copy review")

    def mark_reviewed(self, value=None, en=True):
        self.set_review(value or "iris %s" % self.TODAY, en=en)

    def pending_count(self, r):
        return int(re.search(r"COPY_REVIEW_PENDING (\d+)", r.stdout).group(1))

    def test_publishes_todays_post_and_pushes_to_origin(self):
        self.mark_reviewed()
        before = self.head(self.origin)
        r = self.run_publish()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("publish_daily: pushed ", r.stdout)
        after = self.head(self.origin)
        self.assertNotEqual(before, after)
        self.assertEqual(after, self.head(self.clone))
        self.assertEqual(git("diff", "--name-only", "--diff-filter=D", before, after, cwd=self.origin), "")
        self.assertIn("journal: publish", git("log", "-1", "--format=%s", cwd=self.origin))
        self.assertEqual(git("status", "--porcelain", cwd=self.clone), "")
        self.assertFalse((self.clone / ".git" / "publish.lock").exists())
        # the same day's post is now committed on main and there is no pending-live slot, so a second run the same day has nothing to do
        (self.clone / ".git" / "mossgarden-publish").mkdir(parents=True, exist_ok=True)
        (self.clone / ".git" / "mossgarden-publish" / "live.state").unlink(missing_ok=True)
        r2 = self.run_publish()
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertIn("nothing to publish", r2.stdout.strip().splitlines()[-1])
        self.assertEqual(self.head(self.origin), after)

    def test_second_run_same_day_leaves_published_at_and_commits_alone(self):
        self.mark_reviewed()
        r = self.run_publish()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        times = self.clone / "content" / "journal" / "published_at.json"
        first_bytes = times.read_bytes()
        self.assertIn('"synthetic-post"', first_bytes.decode("utf-8"))
        commits = git("rev-list", "--count", "HEAD", cwd=self.clone)
        origin_head = self.head(self.origin)
        r2 = self.run_publish()           # same day again: kept time, nothing to publish
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertIn("nothing to publish", r2.stdout.strip().splitlines()[-1])
        self.assertEqual(times.read_bytes(), first_bytes)
        self.assertEqual(git("rev-list", "--count", "HEAD", cwd=self.clone), commits)
        self.assertEqual(self.head(self.origin), origin_head)
        self.assertEqual(git("status", "--porcelain", cwd=self.clone), "")

    def test_post_without_copy_review_is_skipped(self):
        before = self.head(self.origin)
        r = self.run_publish()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("NO_COPY_REVIEW content/journal/%s-" % self.TODAY, r.stdout)
        self.assertIn("nothing to publish", r.stdout.strip().splitlines()[-1])
        self.assertEqual(self.head(self.origin), before)
        self.assertEqual(git("status", "--porcelain", cwd=self.clone), "")

    def test_english_version_without_copy_review_is_skipped(self):
        self.mark_reviewed(en=False)
        before = self.head(self.origin)
        r = self.run_publish()
        self.assertIn("NO_COPY_REVIEW content/journal/%s-" % self.TODAY, r.stdout)
        self.assertIn(".en.md", r.stdout)
        self.assertEqual(self.head(self.origin), before)

    def test_malformed_copy_review_does_not_count(self):
        self.mark_reviewed(value="iris 2026/11/14")
        before = self.head(self.origin)
        r = self.run_publish()
        self.assertIn("NO_COPY_REVIEW", r.stdout)
        self.assertEqual(self.head(self.origin), before)

    def test_all_twelve_languages_reviewed_publishes(self):
        self.mark_reviewed()
        r = self.run_publish()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("LANG_MISSING", r.stdout)
        self.assertNotIn("NO_COPY_REVIEW", r.stdout)
        self.assertIn("publish_daily: pushed ", r.stdout)

    def test_missing_language_file_skips(self):
        self.mark_reviewed()
        (self.clone / "content" / "journal" / ("%s-synthetic-post.ja.md" % self.TODAY)).unlink()
        self.push_journal("test: drop ja")
        before = self.head(self.origin)
        r = self.run_publish()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("LANG_MISSING content/journal/%s-synthetic-post.ja.md" % self.TODAY, r.stdout)
        self.assertIn("nothing to publish", r.stdout.strip().splitlines()[-1])
        self.assertEqual(self.head(self.origin), before)

    def test_one_language_without_copy_review_skips(self):
        self.mark_reviewed()
        ja = self.clone / "content" / "journal" / ("%s-synthetic-post.ja.md" % self.TODAY)
        ja.write_text(re.sub(r"^copy_review:.*\n", "", ja.read_text(encoding="utf-8"), flags=re.M), encoding="utf-8")
        self.push_journal("test: ja not reviewed")
        before = self.head(self.origin)
        r = self.run_publish()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("NO_COPY_REVIEW content/journal/%s-synthetic-post.ja.md" % self.TODAY, r.stdout)
        self.assertIn("nothing to publish", r.stdout.strip().splitlines()[-1])
        self.assertEqual(self.head(self.origin), before)

    def test_already_published_post_is_not_blocked_by_missing_languages(self):
        journal = self.clone / "content" / "journal"
        self.assertTrue((journal / ("%s-synthetic-post.md" % self.TODAY)).exists())
        files = {"2026-11-12-old-post%s.md" % suffix: (journal / ("%s-synthetic-post%s.md" % (self.TODAY, suffix))).read_text(encoding="utf-8")
                 for suffix in ("", ".en")}
        self.add_posts_to_origin(files)
        (self.clone / "journal" / "old-post").mkdir(parents=True)
        (self.clone / "journal" / "old-post" / "index.html").write_text("<!doctype html>", encoding="utf-8")
        git("add", "journal", cwd=self.clone)
        git("commit", "-q", "-m", "test: old post published", cwd=self.clone)
        git("push", "-q", "origin", "HEAD:main", cwd=self.clone)
        self.mark_reviewed()
        r = self.run_publish()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("LANG_MISSING content/journal/2026-11-12", r.stdout)
        self.assertIn("publish_daily: pushed ", r.stdout)

    def add_posts_to_origin(self, files):
        for name, text in files.items():
            (self.clone / "content" / "journal" / name).write_text(text, encoding="utf-8")
        self.push_journal("test: journal posts")

    def unreviewed_copy_of(self, src, dst_name):
        text = re.sub(r"^copy_review:.*\n", "", src.read_text(encoding="utf-8"), flags=re.M)
        return {dst_name: text}

    def test_yesterdays_unreviewed_post_blocks_todays_reviewed_post(self):
        files = {}
        for src in sorted((self.clone / "content" / "journal").glob("2026-11-13-*.md")):
            files.update(self.unreviewed_copy_of(src, src.name.replace("2026-11-13-", "2026-11-13-unreviewed-")))
        self.add_posts_to_origin(files)
        self.mark_reviewed()
        before = self.head(self.origin)
        r = self.run_publish()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("NO_COPY_REVIEW content/journal/2026-11-13-unreviewed-", r.stdout)
        self.assertIn("nothing to publish", r.stdout.strip().splitlines()[-1])
        self.assertEqual(self.head(self.origin), before)

    def test_future_unreviewed_post_does_not_block(self):
        files = {}
        for src in sorted((self.clone / "content" / "journal").glob("%s-*.md" % self.TODAY)):
            files.update(self.unreviewed_copy_of(src, "2099-01-01-future-" + src.name[len(self.TODAY) + 1:]))
        self.add_posts_to_origin(files)
        self.mark_reviewed()
        r = self.run_publish()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("NO_COPY_REVIEW", r.stdout)
        self.assertIn("publish_daily: pushed ", r.stdout)

    def test_copy_review_line_with_cr_and_trailing_space_counts(self):
        for f in sorted((self.clone / "content" / "journal").glob("%s-*.md" % self.TODAY)):
            text = f.read_text(encoding="utf-8").replace("\n---\n", "\ncopy_review: iris %s \r\n---\n" % self.TODAY, 1)
            f.write_bytes(text.encode("utf-8"))
        git("add", "content/journal", cwd=self.clone)
        git("commit", "-q", "-m", "test: CRLF review line", cwd=self.clone)
        git("push", "-q", "origin", "HEAD:main", cwd=self.clone)
        r = self.run_publish()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("NO_COPY_REVIEW", r.stdout)
        self.assertIn("publish_daily: pushed ", r.stdout)

    def test_counts_unreviewed_future_posts(self):
        n = self.pending_count(self.run_publish())
        journal = self.clone / "content" / "journal"
        shutil.copy(journal / ("%s-synthetic-post.md" % self.TODAY), journal / "2099-01-01-pending-check.md")
        self.push_journal("test: future post")
        self.assertEqual(self.pending_count(self.run_publish()), n + 1)

    def test_no_post_today_is_nothing_to_publish(self):
        r = self.run_publish(MOSSGARDEN_TODAY="2030-01-01")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("NO_POST", r.stdout)
        self.assertIn("nothing to publish", r.stdout.strip().splitlines()[-1])

    def test_unmarked_clone_is_refused(self):
        git("config", "--local", "--unset", "ipe.publishClone", cwd=self.clone)
        r = self.run_publish()
        self.assertEqual(r.returncode, 0)
        self.assertIn("SKIP", r.stdout)
        self.assertIn("publish clone", r.stdout)

    def test_dirty_tree_and_wrong_branch_skip_without_touching_anything(self):
        (self.clone / "scratch.txt").write_text("wip")
        r = self.run_publish()
        self.assertIn("SKIP — working tree is not clean", r.stdout)
        self.assertEqual((self.clone / "scratch.txt").read_text(), "wip")
        (self.clone / "scratch.txt").unlink()
        git("checkout", "-q", "-b", "feature/x", cwd=self.clone)
        self.assertIn("not main", self.run_publish().stdout)

    def test_failed_green_gate_rolls_back_and_pushes_nothing(self):
        self.mark_reviewed()
        before, base = self.head(self.origin), self.head(self.clone)
        r = self.run_publish(MOSSGARDEN_CHECK_CMD="false")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ROLLBACK", r.stdout)
        self.assertEqual(self.head(self.origin), before)
        self.assertEqual(self.head(self.clone), base)
        self.assertEqual(git("status", "--porcelain", cwd=self.clone), "")

    def test_default_dir_is_the_publish_clone_not_the_work_clone(self):
        text = (OPS / "publish_daily.sh").read_text()
        self.assertIn("$HOME/ipe-publish/mossgarden-rest", text)
        self.assertNotIn("$HOME/Developer/mossgarden-rest", text)

    def test_default_live_state_path_is_under_the_publish_clone_not_the_cwd(self):
        """Critical 2: with no MOSSGARDEN_LIVE_STATE, the state must land in <REPO>/.git/... regardless of cwd (launchd runs from /).
        Set a HOME that does not exist as a publish clone so the run SKIPs right after the path is computed — the point is that
        nothing tried to mkdir `$(pwd)/.git/...` (which would die under `set -e` when cwd is /)."""
        env = helpers.isolated_env(self.tmp / "home", MOSSGARDEN_PUBLISH_DIR="%s/nope" % self.tmp, MOSSGARDEN_TODAY=self.TODAY,
                                   MOSSGARDEN_SKIP_NET="1", **GIT_ENV)
        r = sh(["bash", str(OPS / "publish_daily.sh")], cwd="/", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("SKIP", r.stdout)
        self.assertNotIn("mossgarden-publish", r.stdout)
        text = (OPS / "publish_daily.sh").read_text()
        # the default must be rooted at the publish clone ($REPO), never the cwd; the ${REPO:-<default>} guard keeps it defined even if the early exit is removed
        self.assertIn('LIVE_STATE="${MOSSGARDEN_LIVE_STATE:-${REPO:-$HOME/ipe-publish/mossgarden-rest}/.git/mossgarden-publish/live.state}"', text)
        self.assertNotIn("$(pwd)/.git/mossgarden-publish", text)




@unittest.skipUnless((REPO / "vendor" / "ipe_web_kit").is_dir(), "vendor/ipe_web_kit not installed")
class PublishDailyLiveCheck(unittest.TestCase):
    """ops/publish_daily.sh live check: a failed deploy keeps the slot as pending-live and starts a FRESH deploy run
    (`gh workflow run deploy.yml --ref main` — a plain `gh run rerun` reuses the failed run's artifacts, e.g. "Multiple artifacts named
    github-pages", and keeps failing). Each tick: 200 -> done (state cleared); otherwise dispatch a new run until the per-slot cap
    (MOSSGARDEN_LIVE_MAX_DISPATCH, default 2); at the cap log FAILED and leave the slot open (exit 0). A pending-live slot is handled right after
    the lock/clean checks (before fetch/rebase/push/kit sync): the tick only re-checks live and dispatches, never builds/commits. The state file
    lives at <REPO>/.git/mossgarden-publish/live.state (MOSSGARDEN_LIVE_STATE overrides it). One origin/clone template is built once in
    setUpClass and copied per test (only this class's tests need a working clone)."""
    TODAY = "2026-11-15"

    @classmethod
    def setUpClass(cls):
        cls.tmpl = Path(tempfile.mkdtemp(prefix="publish-live-template-"))
        cls.origin = cls.tmpl / "origin.git"
        create_publish_origin(cls.origin)
        cls.tmpl_clone = cls.tmpl / "clone"
        git("clone", "-q", str(cls.origin), str(cls.tmpl_clone), cwd=cls.tmpl)
        shutil.copytree(REPO / "vendor", cls.tmpl_clone / "vendor", dirs_exist_ok=True)
        git("config", "--local", "ipe.publishClone", "true", cwd=cls.tmpl_clone)
        seed_before_first_testflight(cls.tmpl_clone, cls.TODAY)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmpl, True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.shared_origin = self.tmp / "origin.git"
        shutil.copytree(self.origin, self.shared_origin)     # a throw-away origin copy; the class template stays pristine
        self.clone = self.tmp / "ipe-publish" / "mossgarden-rest"
        shutil.copytree(self.tmpl_clone, self.clone)
        git("remote", "set-url", "origin", str(self.shared_origin), cwd=self.clone)
        self.home = self.tmp / "home"
        self.state = self.tmp / "live.state"

    def stub(self, name, body):
        p = self.tmp / name
        p.write_text(body, encoding="utf-8")
        p.chmod(0o755)
        return str(p)

    def ok_check(self):
        return self.stub("live-ok.sh", "#!/bin/bash\nexit 0\n")

    def bad_check(self):
        return self.stub("live-bad.sh", "#!/bin/bash\necho 'sitemap: 1 problem: still 404' >&2\nexit 1\n")

    def dispatch_stub(self):
        return self.stub("dispatch.sh", "#!/bin/bash\necho DISPATCH >> %s\n" % (self.tmp / "dispatches.txt"))

    def run_publish(self, live_check, dispatch=True, **extra):
        opts = {"MOSSGARDEN_PUBLISH_DIR": str(self.clone), "MOSSGARDEN_TODAY": self.TODAY,
                "MOSSGARDEN_CHECK_CMD": "true", "MOSSGARDEN_KIT_CHECK_CMD": "true", "MOSSGARDEN_LIVE_WAIT": "0",
                "MOSSGARDEN_LIVE_CHECK_CMD": live_check, "MOSSGARDEN_LIVE_STATE": str(self.state),
                "MOSSGARDEN_INDEXNOW_CMD": "true", **GIT_ENV, **extra}
        # only the default dispatch needs the `gh` binary; an injected command or "" does not, so the stub is used when one is wanted.
        opts.setdefault("MOSSGARDEN_LIVE_DISPATCH_CMD", self.dispatch_stub() if dispatch else "")
        return sh(["bash", str(OPS / "publish_daily.sh")], env=helpers.isolated_env(self.home, **opts))

    def seed_pending(self, dispatches):
        """A pending-live slot left by an earlier tick (written straight to the state file — the first publish run is not needed)."""
        self.state.write_text("LIVE_DATE=%s\nLIVE_SLUG=first-testflight\nLIVE_DISPATCHES=%s\n" % (self.TODAY, dispatches))

    def state_text(self):
        return self.state.read_text() if self.state.exists() else ""

    def last(self, r):
        line = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
        return line.split("publish_daily: ", 1)[-1]

    def dispatch_count(self):
        f = self.tmp / "dispatches.txt"
        return len(f.read_text().splitlines()) if f.exists() else 0

    def test_push_tick_confirms_http_first_and_dispatches_nothing(self):
        """W3: the tick that PUSHES only confirms the first HTTP 200 — a still-404 right after the push is expected (the push IS the deploy trigger) and
        must NOT start a fresh run. It records the real slug with dispatch 0 and ends "pending-live ... (dispatch 0/2)"; the dispatch is the NEXT tick's job."""
        r = self.run_publish(self.bad_check())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("publish_daily: pushed ", r.stdout)
        self.assertEqual(self.last(r), "pending-live first-testflight (dispatch 0/2) — retry on the next tick")
        self.assertEqual(self.dispatch_count(), 0)
        self.assertIn("LIVE_DATE=%s" % self.TODAY, self.state_text())
        self.assertIn("LIVE_SLUG=first-testflight", self.state_text())
        self.assertIn("LIVE_DISPATCHES=0", self.state_text())
        self.assertEqual(git("status", "--porcelain", cwd=self.clone), "")
        # the next pending tick is where the retry (a fresh run) happens
        before = git("rev-parse", "main", cwd=self.shared_origin)
        r2 = self.run_publish(self.bad_check())
        self.assertEqual(self.last(r2), "pending-live first-testflight (dispatch 1/2) — retry on the next tick")
        self.assertEqual(self.dispatch_count(), 1)
        self.assertNotIn("publish_daily: pushed ", r2.stdout)
        self.assertNotIn("publish_daily: committed ", r2.stdout)
        self.assertEqual(git("rev-parse", "main", cwd=self.shared_origin), before)

    def test_post_push_wait_failure_leaves_pending_state_for_the_next_tick(self):
        """W2: the pending state is written right after the push succeeds, BEFORE the sleep / live check. So a crash between the push and the live
        check (here: an injected `sleep` that dies under MOSSGARDEN_LIVE_WAIT > 0) leaves today's real slug parked as pending-live (dispatch 0) —
        the day is not lost, and the next tick re-checks the live site (dispatching then) instead of closing the slot as done."""
        self.stub("sleep", "#!/bin/bash\necho interrupted >&2\nexit 70\n")
        failed = self.run_publish(self.bad_check(), MOSSGARDEN_LIVE_WAIT="1", PATH="%s:/usr/bin:/bin" % self.tmp)
        self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
        self.assertIn("interrupted", failed.stdout + failed.stderr)
        self.assertIn("publish_daily: pushed ", failed.stdout)             # the push itself succeeded before the crash
        self.assertIn("LIVE_DATE=%s" % self.TODAY, self.state_text())
        self.assertIn("LIVE_SLUG=first-testflight", self.state_text())
        self.assertIn("LIVE_DISPATCHES=0", self.state_text())
        self.assertEqual(self.dispatch_count(), 0)
        before = git("rev-parse", "main", cwd=self.shared_origin)
        r = self.run_publish(self.bad_check())                            # next tick: pending path, dispatch now
        self.assertEqual(self.last(r), "pending-live first-testflight (dispatch 1/2) — retry on the next tick")
        self.assertNotIn("publish_daily: committed ", r.stdout)
        self.assertNotIn("publish_daily: pushed ", r.stdout)
        self.assertEqual(self.dispatch_count(), 1)
        self.assertEqual(git("rev-parse", "main", cwd=self.shared_origin), before)

    def test_failed_push_recovers_and_checks_http_without_dispatching_first(self):
        before = git("rev-parse", "main", cwd=self.shared_origin)
        hook = self.shared_origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        failed = self.run_publish(self.bad_check())
        self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
        self.assertIn("FAIL — push (commit kept locally", failed.stdout)
        self.assertFalse(self.state.exists())
        self.assertEqual(git("rev-parse", "main", cwd=self.shared_origin), before)
        self.assertEqual(self.dispatch_count(), 0)
        leftover = git("rev-parse", "HEAD", cwd=self.clone)
        self.assertNotEqual(leftover, before)

        hook.unlink()
        r = self.run_publish(self.bad_check())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.last(r), "pending-live first-testflight (dispatch 0/2) — retry on the next tick")
        self.assertIn("still 404", r.stderr)
        self.assertIn("LIVE_SLUG=first-testflight", self.state_text())
        self.assertEqual(self.dispatch_count(), 0)
        self.assertEqual(git("rev-parse", "main", cwd=self.shared_origin), leftover)

        pending = self.run_publish(self.bad_check())
        self.assertEqual(self.last(pending), "pending-live first-testflight (dispatch 1/2) — retry on the next tick")
        self.assertEqual(self.dispatch_count(), 1)
        self.assertEqual(git("rev-parse", "main", cwd=self.shared_origin), leftover)

    def test_live_state_write_failure_recovers_the_already_pushed_commit(self):
        self.state.mkdir()
        failed = self.run_publish(self.bad_check())
        self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
        self.assertIn("FAILED — cannot save live state", failed.stdout)
        self.assertTrue(self.state.is_dir())
        self.assertEqual(list(self.state.iterdir()), [])  # mv must not put the temporary file in it
        pushed = git("rev-parse", "HEAD", cwd=self.clone)
        self.assertEqual(git("rev-parse", "main", cwd=self.shared_origin), pushed)
        self.assertEqual(git("status", "--porcelain", cwd=self.clone), "")
        self.assertEqual(self.dispatch_count(), 0)

        self.state.rmdir()
        r = self.run_publish(self.bad_check())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("still 404", r.stderr)
        self.assertEqual(self.last(r), "pending-live first-testflight (dispatch 0/2) — retry on the next tick")
        self.assertIn("LIVE_SLUG=first-testflight", self.state_text())
        self.assertEqual(self.dispatch_count(), 0)
        self.assertEqual(git("rev-parse", "main", cwd=self.shared_origin), pushed)

    def test_skip_net_does_not_leave_a_live_retry_after_a_mock_push(self):
        calls = self.tmp / "live-calls.txt"
        live = self.stub("unexpected-live.sh", "#!/bin/bash\necho LIVE >> %s\nexit 1\n" % calls)
        first = self.run_publish(live, MOSSGARDEN_SKIP_NET="1")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn("publish_daily: pushed ", first.stdout)
        self.assertFalse(self.state.exists())
        second = self.run_publish(live, MOSSGARDEN_SKIP_NET="1")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertFalse(self.state.exists())
        self.assertFalse(calls.exists())
        self.assertEqual(self.dispatch_count(), 0)

    def test_skip_net_never_confirms_or_dispatches_already_pending_state(self):
        self.seed_pending(0)
        before = self.state_text()
        calls = self.tmp / "live-calls.txt"
        live = self.stub("unexpected-live.sh", "#!/bin/bash\necho LIVE >> %s\nexit 1\n" % calls)
        for _ in range(2):
            r = self.run_publish(live, MOSSGARDEN_SKIP_NET="1")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(self.last(r), "pending-live first-testflight (dispatch 0/2) — live checks disabled")
        self.assertFalse(calls.exists())
        self.assertEqual(self.dispatch_count(), 0)
        self.assertEqual(self.state_text(), before)

    def test_dispatch_default_is_a_fresh_run_and_the_gh_guard_applies_to_it_only(self):
        # the dispatch default is a FRESH workflow run; `gh run rerun` (which reuses the failed run's artifacts) only appears in the rationale comment.
        # The gh-binary check applies to that default only (an injected command bypasses it).
        script = (OPS / "publish_daily.sh").read_text()
        self.assertRegex(script, r"LIVE_DISPATCH_CMD=\"\$\{MOSSGARDEN_LIVE_DISPATCH_CMD-gh workflow run deploy\.yml --ref main\}")
        self.assertIn("LIVE_DISPATCH_KIND=default", script)
        self.assertNotIn("gh run rerun", "\n".join(l for l in script.splitlines() if not l.lstrip().startswith("#")))
        # the tick that pushes confirms HTTP only; the pending tick's live_check_slot handles dispatch
        self.assertIn("confirm_publication", script)
        r = self.run_publish(self.bad_check())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.last(r), "pending-live first-testflight (dispatch 0/2) — retry on the next tick")
        self.assertIn("LIVE_DATE=%s" % self.TODAY, self.state_text())
        self.assertIn("LIVE_DISPATCHES=0", self.state_text())
        self.assertEqual(self.dispatch_count(), 0)
        self.assertEqual(git("status", "--porcelain", cwd=self.clone), "")

    def test_failed_dispatches_do_not_consume_the_retry_budget(self):
        self.seed_pending(0)
        failing = self.stub("dispatch-fail.sh", "#!/bin/bash\necho DISPATCH >> %s\nexit 1\n" % (self.tmp / "dispatches.txt"))
        for _ in range(2):
            r = self.run_publish(self.bad_check(), MOSSGARDEN_LIVE_DISPATCH_CMD=failing)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertNotIn("FAILED", r.stdout + r.stderr)
            self.assertEqual(self.last(r), "pending-live first-testflight (dispatch 0/2) — retry on the next tick")
            self.assertIn("LIVE_DISPATCHES=0", self.state_text())
        self.assertEqual(self.dispatch_count(), 2)

    def test_pending_tick_refuses_to_auto_publish_a_second_post(self):
        """Regression for the gate coupling: a pending tick must not commit a fresh post while the slot is open.
        A post dated today but not yet built (the committed journal/ has no page for it) is present, and the live check fails —
        the tick must only re-check live and dispatch, never build/commit/push, so journal_gate.py's DONE_RE never sees a close."""
        text = (self.clone / "content" / "journal" / ("%s-first-testflight.md" % self.TODAY)).read_text(encoding="utf-8")
        (self.clone / "content" / "journal" / ("%s-second-post.md" % self.TODAY)).write_text(text, encoding="utf-8")
        git("add", "content/journal", cwd=self.clone)
        git("commit", "-q", "-m", "test: second post today", cwd=self.clone)
        git("push", "-q", "origin", "HEAD:main", cwd=self.clone)
        self.seed_pending(0)
        before = git("rev-parse", "main", cwd=self.shared_origin)
        r = self.run_publish(self.bad_check())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.last(r), "pending-live first-testflight (dispatch 1/2) — retry on the next tick")
        self.assertNotIn("pushed ", r.stdout)          # gate's DONE_RE would match a real close — it must not appear
        self.assertNotIn("deployed ", r.stdout)
        self.assertEqual(git("rev-parse", "main", cwd=self.shared_origin), before)

    def test_state_file_is_key_value_and_has_a_matching_extension(self):
        # Warning 3: the file is plain key=value with a ".state" extension (not a ".json" holding non-JSON text), written atomically via a tmp+mv.
        r = self.run_publish(self.bad_check())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.state.name, "live.state")
        text = self.state_text()
        for line in text.strip().splitlines():
            self.assertRegex(line, r"^LIVE_(DATE|SLUG|DISPATCHES)=[^\s]+$")
        self.assertNotIn("{", text)                       # not JSON
        self.assertFalse(self.state.with_name(self.state.name + ".tmp").exists())   # tmp was moved into place

    def test_corrupt_state_file_is_dropped_and_the_tick_proceeds(self):
        """A corrupt state file must not wedge every later tick: read it safely, warn, drop it. Here nothing told us to expect a pending
        slot, so (state dropped) the tick proceeds as a normal fresh run — and still ends cleanly (rc 0)."""
        self.state.write_text("this is not a key=value file\nLIVE_DISPATCHES=oops\n")
        r = self.run_publish(self.ok_check())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("corrupt", r.stdout)
        self.assertFalse(self.state.exists())          # the unreadable state was dropped, not left to wedge the next tick
        self.assertEqual(self.dispatch_count(), 0)

    def test_next_tick_live_200_closes_the_slot_without_dispatching(self):
        self.seed_pending(1)
        r = self.run_publish(self.ok_check())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.last(r), "deployed first-testflight")
        self.assertFalse(self.state.exists())
        self.assertEqual(self.dispatch_count(), 0)

    def test_new_run_is_dispatched_at_most_twice_per_slot(self):
        self.seed_pending(0)
        self.assertEqual(self.last(self.run_publish(self.bad_check())), "pending-live first-testflight (dispatch 1/2) — retry on the next tick")
        self.assertEqual(self.dispatch_count(), 1)
        self.assertEqual(self.last(self.run_publish(self.bad_check())), "pending-live first-testflight (dispatch 2/2) — retry on the next tick")
        self.assertEqual(self.dispatch_count(), 2)                     # the cap
        self.assertIn("LIVE_DISPATCHES=2", self.state_text())

    def test_at_the_cap_it_logs_FAILED_and_dispatches_no_more_but_live_can_still_close(self):
        self.seed_pending(2)
        r = self.run_publish(self.bad_check())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("FAILED — live check still failing after 2 new deploy run(s)", r.stdout)
        self.assertEqual(self.dispatch_count(), 0)                     # no dispatch past the cap
        self.assertIn("LIVE_DISPATCHES=2", self.state_text())          # slot left open
        r2 = self.run_publish(self.ok_check())                         # ... and it still closes once the site is up
        self.assertEqual(self.last(r2), "deployed first-testflight")
        self.assertFalse(self.state.exists())
        self.assertEqual(self.dispatch_count(), 0)

    def test_live_ok_runs_indexnow_and_stays_done(self):
        submitted = self.tmp / "indexnow.txt"
        r = self.run_publish(self.ok_check(), MOSSGARDEN_INDEXNOW_CMD="bash %s" % self.stub("indexnow.sh", "#!/bin/bash\necho INDEXNOW >> %s\n" % submitted))
        self.assertEqual(self.last(r), "deployed first-testflight")
        self.assertEqual(submitted.read_text().splitlines(), ["INDEXNOW"])
        self.assertFalse(self.state.exists())
        self.assertEqual(self.dispatch_count(), 0)

    def test_absent_dispatch_command_logs_and_crashes_nothing(self):
        # MOSSGARDEN_LIVE_DISPATCH_CMD="" means "no dispatch at all" — it must never fall back to the real gh. Empty PATH (but keep bash reachable).
        # A PENDING tick (seeded) is the one that would dispatch; with no dispatch command it must log that and keep the slot pending.
        self.seed_pending(0)
        bare_path = str(Path("/usr/bin")) + ":/bin"
        r = self.run_publish(self.bad_check(), dispatch=False, PATH=bare_path)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("no dispatch command is set", r.stdout)
        self.assertEqual(self.last(r), "pending-live first-testflight (dispatch 0/2) — retry on the next tick")
        self.assertEqual(self.dispatch_count(), 0)
        self.assertIn("LIVE_DISPATCHES=0", self.state_text())

    def test_injected_dispatch_command_does_not_need_gh_installed(self):
        # Warning 4: the `command -v gh` guard applies to the DEFAULT gh command only — an injected command must dispatch even without gh on PATH.
        # A PENDING tick (seeded) is the one that dispatches.
        self.seed_pending(0)
        bare_path = str(Path("/usr/bin")) + ":/bin"
        r = self.run_publish(self.bad_check(), PATH=bare_path)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.last(r), "pending-live first-testflight (dispatch 1/2) — retry on the next tick")
        self.assertEqual(self.dispatch_count(), 1)          # the stub ran despite no gh
        self.assertIn("LIVE_DISPATCHES=1", self.state_text())

    def test_pending_tick_does_not_build_or_move_origin(self):
        self.seed_pending(0)
        origin_before = git("rev-parse", "main", cwd=self.shared_origin)
        clone_before = git("rev-parse", "HEAD", cwd=self.clone)
        r = self.run_publish(self.bad_check())
        # a pending tick re-checks live only: it never builds/commits (journal: publish) nor pushes to origin/main
        self.assertNotIn("publish_daily: committed ", r.stdout)
        self.assertNotIn("publish_daily: pushed ", r.stdout)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.clone), clone_before)
        self.assertEqual(git("rev-parse", "main", cwd=self.shared_origin), origin_before)

    def test_pending_slot_does_not_block_a_new_day(self):
        self.seed_pending(1)
        r = self.run_publish(self.ok_check(), MOSSGARDEN_TODAY="2026-11-16")
        self.assertIn("dropping stale live state", r.stdout)
        self.assertNotIn("pending-live", self.last(r))


if __name__ == "__main__":
    unittest.main()
