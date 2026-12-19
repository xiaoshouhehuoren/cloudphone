#!/usr/bin/env python3
"""RTC 后台观看回归：心跳不再回收已观看会话，页面隐藏也不停流。"""
import ast
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "host"
sys.path.insert(0, str(HOST))
SPEC = importlib.util.spec_from_file_location(
    "console_board_rtc_background", HOST / "console3.board.py"
)
console = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(console)

SOURCE = (HOST / "console3.board.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE, filename=str(HOST / "console3.board.py"))


def page_literal(name):
    for node in TREE.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name
            for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError("missing page literal: " + name)


class FakeSession:
    def __init__(self, *, viewed, alive=True, started_at=0.0, last_view=0.0):
        self.name = "fake"
        self.viewed = viewed
        self._alive = alive
        self.started_at = started_at
        self.last_view = last_view
        self.stopped = False

    def alive(self):
        return self._alive

    def stop(self):
        self.stopped = True


class RtcReaperTests(unittest.TestCase):
    def setUp(self):
        with console.RTC_LOCK:
            self._saved = dict(console.RTC_SESSIONS)
            console.RTC_SESSIONS.clear()

    def tearDown(self):
        with console.RTC_LOCK:
            console.RTC_SESSIONS.clear()
            console.RTC_SESSIONS.update(self._saved)

    def test_heartbeat_timeout_no_longer_reaps_viewed_session(self):
        st = FakeSession(viewed=True, alive=True, started_at=0.0, last_view=1.0)
        with console.RTC_LOCK:
            console.RTC_SESSIONS["wx2"] = st
        with patch.object(console, "_alog") as log:
            # 远超过旧的 45 秒心跳阈值，但管道活着且已经看过，应当一直保留。
            reaped = console.rtc_reap_idle(now=console.RTC_FIRST_VIEW + 3600.0)
        self.assertEqual(reaped, [])
        self.assertIn("wx2", console.RTC_SESSIONS)
        self.assertFalse(st.stopped)
        log.assert_not_called()
        self.assertFalse(hasattr(console, "RTC_IDLE_TIMEOUT"))

    def test_unviewed_prewarm_still_reaped_after_first_view_timeout(self):
        st = FakeSession(viewed=False, alive=True, started_at=100.0, last_view=100.0)
        with console.RTC_LOCK:
            console.RTC_SESSIONS["wx3"] = st
        with patch.object(console, "_alog") as log:
            before = 100.0 + console.RTC_FIRST_VIEW
            self.assertEqual(console.rtc_reap_idle(now=before), [])
            self.assertIn("wx3", console.RTC_SESSIONS)
            reaped = console.rtc_reap_idle(now=before + 0.01)
        self.assertEqual(reaped, ["wx3"])
        self.assertNotIn("wx3", console.RTC_SESSIONS)
        self.assertTrue(st.stopped)
        log.assert_called_once()

    def test_dead_pipeline_still_reaped_even_when_viewed(self):
        st = FakeSession(viewed=True, alive=False, started_at=0.0, last_view=1.0)
        with console.RTC_LOCK:
            console.RTC_SESSIONS["wx4"] = st
        with patch.object(console, "_alog"):
            reaped = console.rtc_reap_idle(now=200.0)
        self.assertEqual(reaped, ["wx4"])
        self.assertNotIn("wx4", console.RTC_SESSIONS)
        self.assertTrue(st.stopped)


class RtcClientBackgroundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = page_literal("PAGE")
        cls.mpage = page_literal("MPAGE")

    def test_desktop_ping_keeps_running_when_hidden(self):
        page = self.page
        start = page.index("RTCP.ping = setInterval")
        end = page.index("}, 15000);", start) + len("}, 15000);")
        ping_block = page[start:end]
        self.assertIn("post('/api/rtc/ping'", ping_block)
        self.assertNotIn("document.hidden", ping_block)
        self.assertNotIn("_rtcHideT", page)
        self.assertNotIn("_rtcPausedByHide", page)

    def test_mobile_ping_keeps_running_when_hidden(self):
        mpage = self.mpage
        start = mpage.index("pingT=setInterval")
        end = mpage.index("},15000);", start) + len("},15000);")
        ping_block = mpage[start:end]
        self.assertIn("post('/api/rtc/ping'", ping_block)
        self.assertNotIn("document.hidden", ping_block)
        self.assertNotIn("pausedByHide", mpage)
        self.assertNotIn("hideT", mpage)

    def test_visibility_only_resumes_video_not_reconnect_or_stop(self):
        for page in (self.page, self.mpage):
            start = page.index("document.addEventListener('visibilitychange'")
            end = page.index("function select" if page is self.page else "var IW=", start)
            block = page[start:end]
            self.assertNotIn("rtcStop", block)
            self.assertNotIn("rtcStart", block)
            self.assertNotIn("stopPC", block)
            self.assertNotIn("connect()", block)
            self.assertNotIn("rtcRelease", block)

    def test_explicit_release_on_pagehide_switch_and_final_fallback(self):
        page = self.page
        self.assertIn("rtcRelease(n)", page)
        self.assertIn("navigator.sendBeacon('/api/rtc/stop', body)", page)
        self.assertIn("if(prevRtc && prevRtc !== n) rtcRelease(prevRtc);", page)
        self.assertIn("rtcRelease(name);", page)
        self.assertIn("V.onended=function(){fail('画面结束')};", self.mpage)
        self.assertIn("window.addEventListener('pagehide',function(){releasePC();stopPC()});", self.mpage)
        self.assertIn("function releasePC()", self.mpage)
        self.assertIn("if(retries>=1)releasePC();", self.mpage)


if __name__ == "__main__":
    unittest.main()
