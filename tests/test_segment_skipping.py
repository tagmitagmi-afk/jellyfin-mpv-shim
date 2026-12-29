"""Skipping intros and credits: which segment is live, when it is offered,
and where segments come from when the server has none.

The decisions are driven through the real ``PlayerManager.update`` and
``Video``; only mpv and the server are faked.
"""

if __name__ == "__main__":
    import os
    import sys

    sys.path.insert(0, os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))

import sys
import types
import unittest
from unittest import mock

sys.argv = [sys.argv[0]]      # importing the shim reaches args.get_args()

from jellyfin_mpv_shim import media  # noqa: E402
from jellyfin_mpv_shim.chapter_segments import from_chapters  # noqa: E402
from jellyfin_mpv_shim.conf import settings  # noqa: E402
from jellyfin_mpv_shim.media import Intro, Video  # noqa: E402
from jellyfin_mpv_shim.player import PlayerManager  # noqa: E402

TICKS = 10000000


class _Player:
    playback_abort = False
    playback_time = 0.0

    def __init__(self):
        self.seeks = []

    def command(self, name, target, *_flags):
        assert name == "seek"
        self.seeks.append(target)
        self.playback_time = target

    def show_text(self, *_args):
        pass


def _episode(chapters, runtime=1440, **extra):
    return dict({
        "Id": "ep", "Type": "Episode", "RunTimeTicks": runtime * TICKS,
        "Chapters": [{"Name": name, "StartPositionTicks": start * TICKS}
                     for name, start in chapters]}, **extra)


def _video(item=None, client=None):
    video = Video.__new__(Video)
    video.intros = []
    video.intro_tried = False
    video.item = item or {}
    video.media_source = None
    video.client = client
    return video


class _Segments(unittest.TestCase):
    def setUp(self):
        self.use(intro="ask", outro="ask", recap="ask", preview="off",
                 commercial="off")

    def use(self, **actions):
        for kind, action in actions.items():
            patch = mock.patch.object(settings, "segment_" + kind, action)
            patch.start()
            self.addCleanup(patch.stop)


class TestTheLiveSegment(_Segments):
    def _pm(self, *segments):
        pm = PlayerManager.__new__(PlayerManager)
        pm._video = _video()
        pm._video.intros = [Intro(*seg) for seg in segments]
        pm._player = _Player()
        pm.evt_queue = types.SimpleNamespace(empty=lambda: True)
        pm.syncplay = types.SimpleNamespace(is_enabled=lambda: False)
        pm.last_update = types.SimpleNamespace(restart=lambda: None)
        pm._pump_trickplay = pm.timeline_handle = lambda: None
        pm.is_paused = lambda: False
        pm.should_send_timeline = False
        pm._hud_skip, pm.is_in_intro = None, False
        pm._osc_style_resolved, pm._last_intro_msg_time = "mpvtk", 0
        self.pushed = []
        pm.push_playstate = lambda: self.pushed.append(
            pm._hud_skip and pm._hud_skip.type)
        return pm

    def _at(self, pm, position):
        pm._player.playback_time = position
        PlayerManager.update(pm)

    def test_a_segment_running_into_the_next_is_announced(self):
        pm = self._pm(("Recap", 0, 60), ("Intro", 60, 150))
        for position in (5, 61, 62, 151):
            self._at(pm, position)
        self.assertEqual(self.pushed, ["Recap", "Intro", None])

    def test_skipping_one_offers_the_one_it_lands_in(self):
        pm = self._pm(("Recap", 0, 60), ("Intro", 60, 150))
        self._at(pm, 5)
        pm.skip_intro()
        PlayerManager.update(pm)
        self.assertEqual(pm._hud_skip.type, "Intro")

    def test_landing_a_hair_short_of_the_end_is_out(self):
        pm = self._pm(("Intro", 60, 150))
        self._at(pm, 149.999)
        self.assertIsNone(pm._hud_skip)

    def test_going_back_into_a_skipped_segment_offers_the_button(self):
        self.use(intro="always")
        pm = self._pm(("Intro", 60, 150))
        self._at(pm, 61)
        self.assertEqual(pm._player.seeks, [150])
        PlayerManager.update(pm)
        self.assertIsNone(pm._hud_skip, "offered what was just skipped")
        self._at(pm, 70)
        self.assertEqual(pm._player.seeks, [150], "fought the viewer")
        self.assertIsNotNone(pm._hud_skip)

    def test_an_overlapping_recap_does_not_hide_an_automatic_intro(self):
        self.use(intro="always")
        pm = self._pm(("Recap", 0, 150), ("Intro", 60, 140))
        self._at(pm, 10)
        self.assertEqual(pm._hud_skip.type, "Recap")
        self._at(pm, 61)
        self.assertEqual(pm._player.seeks, [140])
        self.assertTrue(pm._video.intros[1].has_triggered)
        self.assertFalse(pm._video.intros[0].has_triggered)


class TestTheLookup(_Segments):
    ANSWER = {"Items": [{"Type": "Intro", "StartTicks": 0,
                         "EndTicks": 90 * TICKS}]}

    def _get(self, answers, item=None, source="ep"):
        client = mock.Mock()
        client.jellyfin.get_media_segments.side_effect = answers
        video = _video(item, client)
        started = []
        with mock.patch.object(media.threading, "Thread",
                               side_effect=lambda **kw: types.SimpleNamespace(
                                   start=lambda: started.append(kw))):
            video.get_intro(source)
        return video, started

    @staticmethod
    def _spans(video):
        return [(s.type, s.start, s.end) for s in video.intros]

    def test_a_failed_request_is_retried(self):
        video, started = self._get([OSError(), OSError(), self.ANSWER])
        self.assertEqual(video.intros, [])
        with mock.patch.object(media.time, "sleep"):
            started[0]["target"](*started[0]["args"])
        self.assertEqual(self._spans(video), [("Intro", 0, 90)])

    def test_it_gives_up_eventually(self):
        video, started = self._get([OSError()] * 20)
        with mock.patch.object(media.time, "sleep"):
            started[0]["target"](*started[0]["args"])
        self.assertEqual(video.client.jellyfin.get_media_segments.call_count,
                         1 + len(media.SEGMENT_RETRY_DELAYS))

    def test_an_empty_answer_is_an_answer(self):
        _v, started = self._get([{"Items": []}])
        self.assertEqual(started, [])

    def test_chapters_fill_only_what_the_server_lacks(self):
        item = _episode([("OP", 30), ("Part A", 120), ("ED", 1300),
                         ("End", 1390)])
        video, _s = self._get([self.ANSWER], item)
        self.assertEqual(self._spans(video),
                         [("Intro", 0, 90), ("Outro", 1300, 1390)])

    def test_chapters_stand_in_while_the_request_is_failing(self):
        video, _s = self._get([OSError()],
                              _episode([("OP", 30), ("Part A", 120)]))
        self.assertEqual(self._spans(video), [("Intro", 30, 120)])

    def test_another_versions_chapters_are_not_used(self):
        item = _episode([("OP", 30), ("Part A", 120)],
                        MediaSources=[{"Id": "ep"}, {"Id": "other"}])
        self.assertEqual(self._get([{"Items": []}], item, "other")[0].intros,
                         [])
        self.assertEqual(len(self._get([{"Items": []}], item)[0].intros), 1)


class TestChapterNames(unittest.TestCase):
    ALL = ("Intro", "Outro", "Preview", "Recap")

    def _kinds(self, *chapters, runtime=1440):
        return from_chapters(_episode(chapters, runtime),
                             runtime * TICKS, self.ALL)

    def _kind_of(self, name):
        found = self._kinds((name, 0), ("Part A", 90))
        return found[0][0] if found else None

    def test_the_usual_names(self):
        for name, kind in {
                "OP": "Intro", "op1": "Intro", "NCOP": "Intro",
                "Opening": "Intro", "Opening Theme": "Intro",
                "Opening - Some Song": "Intro", "Intro": "Intro",
                "ED": "Outro", "ED 2": "Outro", "Ending": "Outro",
                "Credits": "Outro", "End Credits": "Outro",
                "Preview": "Preview", "Next Episode Preview": "Preview",
                "Recap": "Recap", "Previously on Some Show": "Recap",
        }.items():
            with self.subTest(name):
                self.assertEqual(self._kind_of(name), kind)

    def test_names_that_only_start_like_one(self):
        for name in ("Operation Dawn", "Opening the Gate", "Edward",
                     "The Ending", "Part A", "Chapter 01", "", "End"):
            with self.subTest(name):
                self.assertIsNone(self._kind_of(name))

    def test_intro_beside_an_op_is_the_cold_open(self):
        self.assertEqual(
            self._kinds(("Intro", 0), ("OP", 60), ("Part A", 150),
                        ("ED", 1200), ("Outro", 1290), ("Preview", 1380)),
            [("Intro", 60, 150), ("Outro", 1200, 1290),
             ("Preview", 1380, 1440)])

    def test_an_implausible_length_is_refused(self):
        self.assertEqual(self._kinds(("Opening", 0), ("Part A", 600)), [])

    def test_a_last_chapter_with_no_runtime_has_no_end(self):
        self.assertEqual(self._kinds(("Part A", 0), ("ED", 1300), runtime=0),
                         [])

    def test_films_are_left_alone(self):
        film = _episode([("Opening", 0), ("Scene 2", 90)], Type="Movie")
        self.assertEqual(from_chapters(film, 1440 * TICKS, self.ALL), [])


if __name__ == "__main__":
    unittest.main()
