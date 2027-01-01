#!/usr/bin/env python3
"""v1.1.13 Regression: runtime files are not allowed to be written into the App bundle (it breaks the signature seal → TCC authorization invalidation) + removed Doubao vehicle control page."""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAC_DIR = os.path.join(ROOT, "mac")
WIN_DIR = os.path.join(ROOT, "win", "scripts")
if MAC_DIR not in sys.path:
    sys.path.insert(0, MAC_DIR)

import sshkey  # noqa: E402


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class TestRunDirOutsideBundle(unittest.TestCase):
    def test_run_dir_is_appdata_run(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(sshkey, "appdata_dir", return_value=td):
                d = sshkey.run_dir()
            self.assertEqual(d, os.path.join(td, "run"))
            self.assertTrue(os.path.isdir(d))

    def test_agent_server_writes_to_run_dir_not_bundle(self):
        for d in (MAC_DIR, WIN_DIR):
            src = _read(os.path.join(d, "agent_server.py"))
            self.assertIn("RUNDIR = Path(sshkey.run_dir())", src, d)
            self.assertIn("LOG = RUNDIR / 'agent_srv.log'", src, d)
            self.assertIn("JOB = RUNDIR / 'job.txt'", src, d)
            self.assertIn("RESD = RUNDIR / 'remote'", src, d)
            self.assertIn("fp = RUNDIR / 'fixip.sh'", src, d)
            # The old intra-package writing style is not allowed to return
            self.assertNotIn("ROOT / 'agent_srv.log'", src, d)
            self.assertNotIn("ROOT / 'fixip.sh'", src, d)

    def test_rev_ssh_server_log_in_run_dir(self):
        for d in (MAC_DIR, WIN_DIR):
            src = _read(os.path.join(d, "rev_ssh_server.py"))
            self.assertIn('LOG = os.path.join(sshkey.run_dir(), "rev_ssh.log")', src, d)

    def test_make_fixip_dst_in_run_dir(self):
        src = _read("mac/make_fixip.py")
        self.assertIn("dst = os.path.join(sshkey.run_dir(), 'fixip.sh')", src)
        self.assertNotIn("dst = os.path.join(HERE, 'fixip.sh')", src)
        # The template is still read-only from within the package
        self.assertIn("tpl_path = os.path.join(HERE, 'fixip.template.sh')", src)

    def test_make_usb_diag_log_in_run_dir(self):
        src = _read("mac/make_usb.py")
        self.assertIn("os.path.join(sshkey.run_dir(),", src)
        self.assertNotIn("os.path.dirname(os.path.abspath(__file__)),\n                         'usb_diag_%s_%s.log'", src)

    def test_swift_run_dir_outside_bundle(self):
        sw = _read("mac/app/RootSSH/main.swift")
        self.assertIn("static var runDir: String", sw)
        self.assertIn("/Library/Application Support/TeslaRootSSH/run", sw)
        # Service output log writes to runDir, no longer writes to scriptsDir
        self.assertIn('let logPath = Paths.runDir + "/" + script + ".out"', sw)
        self.assertNotIn('let logPath = Paths.scriptsDir + "/" + script + ".out"', sw)
        # log tail also goes to runDir
        self.assertIn('cd \\(Backend.q(Paths.runDir)) && tail -n 40', sw)

    def test_win_run_dir_outside_scripts(self):
        cs = _read("win/Backend.cs")
        self.assertIn('public static string RunDir', cs)
        self.assertIn('"TeslaRootSSH", "run"', cs)
        self.assertIn('public static string OutputPath => Path.Combine(Backend.RunDir, "fixip.sh");',
                      _read("win/Fixip.cs"))
        self.assertIn('var logPath = Path.Combine(Backend.RunDir, logName);', _read("win/ServiceMgr.cs"))
        dl = _read("win/DebugLog.cs")
        for name in ("rev_ssh.log", "agent_srv.log", "rev.out", "agent.out"):
            self.assertIn('Path.Combine(Backend.RunDir, "%s")' % name, dl)

    def test_scripts_parity_after_move(self):
        for fname in ("sshkey.py", "agent_server.py", "rev_ssh_server.py"):
            with open(os.path.join(MAC_DIR, fname), "rb") as fm, \
                    open(os.path.join(WIN_DIR, fname), "rb") as fw:
                self.assertEqual(fm.read(), fw.read(), fname)


class TestDoubaoRemoved(unittest.TestCase):
    def test_files_gone(self):
        for rel in ("mac/assistant_mod.py", "win/scripts/assistant_mod.py",
                    "win/PageAssistant.cs", "tests/test_assistant_mod.py"):
            self.assertFalse(os.path.exists(os.path.join(ROOT, rel)), rel)

    def test_no_references_left(self):
        for rel in ("mac/app/RootSSH/main.swift", "win/MainForm.cs", "mac/build.sh",
                    "README.md"):
            src = _read(rel)
            for needle in ("assistant_mod", "Doubao", "PageAssistant", "AssistantView", "assistantStatus"):
                self.assertNotIn(needle, src, "%s still mentions %s" % (rel, needle))

    def test_page_enum_six_pages(self):
        sw = _read("mac/app/RootSSH/main.swift")
        self.assertIn("case home, config, cmd, files, ai, mcu", sw)
        cs = _read("win/MainForm.cs")
        self.assertIn('Wrap("⑥ Car machine patch", PageMcu.Build())', cs)
        self.assertIn("TRS_PAGE=1..6", cs)
        rd = _read("README.md")
        self.assertIn("## Six pages", rd)


if __name__ == "__main__":
    unittest.main()
