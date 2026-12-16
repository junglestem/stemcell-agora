"""Mental Break scores and the leaderboard (#363, current since #450): the score events, the gamer tag, the rollup and what the board shows. All of it is local to the tenant (#380): a test at the end
pins that no outbound stats sync exists. The drawer in a real browser is `frontend/test/browser.leaderboard.mjs`."""
import json
import uuid
from datetime import datetime, timedelta, timezone as tz
from unittest import mock

from django.db import IntegrityError
from django.test import TestCase

from . import screen, services
from .models import BoardState, Player, ScoreEvent, Standing


NOW = datetime(2026, 12, 13, 9, 0, tzinfo=tz.utc)


def run() -> str:
    return str(uuid.uuid4())


def play(sub="sub-a", game="snake", score=10, now=NOW, name="Ada Lovelace", **kw):
    return services.record_score(game=game, score=score, run=run(), sub=sub, name=name, now=now, **kw)[0]


def demo(initials="ACE", game="snake", score=10, now=NOW):
    return services.record_score(game=game, score=score, run=run(), initials=initials, now=now)[0]


class InitialsAndScreenTests(TestCase):
    def test_initials_come_from_the_name(self):
        self.assertEqual(services.initials_from_name("Ada Lovelace"), "AL")
        self.assertEqual(services.initials_from_name("John Ronald Reuel Tolkien"), "JRR")
        self.assertEqual(services.initials_from_name("madonna"), "MA")
        self.assertEqual(services.initials_from_name("  jean-luc  picard "), "JLP")
        self.assertEqual(services.initials_from_name("Émile Zola"), "ÉZ")

    def test_with_no_name_the_email_local_part_is_read_and_with_nothing_it_is_question_marks(self):
        self.assertEqual(services.initials_from_name("", "grace.hopper@example.test"), "GH")
        self.assertEqual(services.initials_from_name("", ""), "???")
        self.assertEqual(services.initials_from_name("1234", ""), "???")

    def test_initials_that_the_screen_refuses_are_not_used(self):
        self.assertEqual(services.initials_from_name("Anna Sue Smith"), "???")  # A-S-S

    def test_the_screen_refuses_listed_words_and_look_alikes_but_not_innocents(self):
        for bad in ("fuck", "Sh1t", "xxFUCKxx", "n1gga", "ASS", "sex", "H1TL3R"):
            self.assertFalse(screen.is_clean(bad), bad)
        for fine in ("Classic", "Assassin9", "Dragon7", "ACE", "Maple", "Grassy"):  # the three-letter words only refuse a whole tag
            self.assertTrue(screen.is_clean(fine), fine)
        self.assertTrue(screen.is_clean(""))


class GamerTagTests(TestCase):
    def test_a_valid_tag_is_stored_and_shown_back(self):
        self.assertEqual(services.set_tag("sub-a", " Snake9 ", name="Ada Lovelace"), "Snake9")
        self.assertEqual(services.tag_of("sub-a"), "Snake9")
        self.assertEqual(Player.objects.get(sub="sub-a").initials, "AL")

    def test_the_shape_is_three_to_twelve_letters_numbers_and_single_spaces(self):
        for bad in ("ab", "a" * 13, "  ab  ", "Major  Crash", "dash-ed", "émile", "<b>x</b>", "tag!", "tab\tbed", "Major\u00a0Crash", "a b c d e f g h", "Major Crash!"):
            with self.assertRaises(services.TagError, msg=bad):
                services.set_tag("sub-a", bad)
        self.assertEqual(services.tag_of("sub-a"), "")

    def test_a_tag_with_a_space_is_valid_and_is_trimmed(self):
        self.assertEqual(services.set_tag("sub-a", "Major Crash"), "Major Crash")  # the owner's own tag
        self.assertEqual(services.tag_of("sub-a"), "Major Crash")
        self.assertEqual(services.set_tag("sub-b", "  Two Words  "), "Two Words")
        self.assertEqual(services.set_tag("sub-c", "A B"), "A B")  # 3 characters, spaces counted
        self.assertEqual(services.set_tag("sub-d", "123456789012"), "123456789012")

    def test_the_profanity_screen_applies(self):
        with self.assertRaises(services.TagError):
            services.set_tag("sub-a", "Sh1thead")

    def test_a_tag_is_unique_per_deployment_regardless_of_case(self):
        services.set_tag("sub-a", "Ace123")
        with self.assertRaises(services.TagError):
            services.set_tag("sub-b", "ACE123")
        self.assertEqual(services.set_tag("sub-a", "ace123"), "ace123")  # one's own tag, re-cased, is fine

    def test_a_refused_tag_is_not_saved_and_leaves_the_players_tag_as_it_was(self):
        services.set_tag("sub-a", "Major Crash")
        services.set_tag("sub-b", "Neo42")
        with self.assertRaises(services.TagError):
            services.set_tag("sub-b", "major CRASH")  # taken, in any case
        self.assertEqual(services.tag_of("sub-b"), "Neo42")
        self.assertEqual(Player.objects.get(sub="sub-b").tag_key, "neo42")

    def test_spaces_do_not_make_a_taken_tag_different(self):
        services.set_tag("sub-a", "Major Crash")
        with self.assertRaises(services.TagError):
            services.set_tag("sub-b", " MAJOR CRASH ")

    def test_the_database_enforces_it_too(self):
        Player.objects.create(sub="a", tag="Ace", tag_key="ace")
        with self.assertRaises(IntegrityError):
            Player.objects.create(sub="b", tag="ACE", tag_key="ace")

    def test_an_empty_tag_clears_it_and_frees_the_name(self):
        services.set_tag("sub-a", "Ace123")
        self.assertEqual(services.set_tag("sub-a", ""), "")
        self.assertEqual(services.set_tag("sub-b", "Ace123"), "Ace123")


class RecordScoreTests(TestCase):
    def test_a_finished_game_is_one_event_with_only_the_final_score_and_result(self):
        event, created = services.record_score(game="snake", score=42, run=run(), result="loss", sub="sub-a", name="Ada Lovelace", now=NOW)
        self.assertTrue(created)
        self.assertEqual((event.sub, event.initials, event.game, event.score, event.result, event.recorded_at), ("sub-a", "", "snake", 42, "loss", NOW))
        self.assertEqual({f.name for f in ScoreEvent._meta.get_fields()}, {"id", "sub", "initials", "game", "score", "result", "run", "recorded_at"})  # no gameplay state

    def test_a_retried_post_is_the_same_event(self):
        r = run()
        first, c1 = services.record_score(game="snake", score=5, run=r, sub="sub-a", now=NOW)
        again, c2 = services.record_score(game="snake", score=500, run=r, sub="sub-a", now=NOW)
        self.assertEqual((c1, c2, first.pk, again.pk, again.score), (True, False, first.pk, first.pk, 5))
        self.assertEqual(ScoreEvent.objects.count(), 1)

    def test_a_public_entry_is_its_three_initials_with_no_account(self):
        event = demo("ace", score=7)
        self.assertEqual((event.sub, event.initials), ("", "ACE"))
        self.assertFalse(Player.objects.exists())

    def test_the_plausible_score_cap_is_per_game(self):
        for game, cap in services.GAME_CAPS.items():
            self.assertTrue(play(game=game, score=cap).pk)
            with self.assertRaises(services.ScoreError):
                services.record_score(game=game, score=cap + 1, run=run(), sub="sub-a")

    def test_refusals(self):
        base = {"game": "snake", "score": 5, "run": run(), "sub": "sub-a"}
        for patch in (
            {"game": "zork1"}, {"game": None}, {"game": "nope"}, {"score": -1}, {"score": True}, {"score": "9"}, {"score": None}, {"score": float("nan")}, {"score": float("inf")},
            {"result": "draw"}, {"run": "not-a-uuid"}, {"run": None},
        ):
            with self.assertRaises(services.ScoreError, msg=patch):
                services.record_score(**{**base, "run": run(), **patch})
        for initials in ("", "AB", "ABCD", "A1C", "A C", "ASS", "fuk"):
            with self.assertRaises(services.ScoreError, msg=initials):
                services.record_score(game="snake", score=5, run=run(), initials=initials)
        self.assertEqual(ScoreEvent.objects.count(), 0)

    def test_the_database_refuses_an_event_with_no_player(self):
        with self.assertRaises(IntegrityError):
            ScoreEvent.objects.create(sub="", initials="", game="snake", score=1, run=uuid.uuid4())

    def test_an_account_is_rate_limited_and_so_is_the_public_board_as_a_whole(self):
        for _ in range(services.ACCOUNT_RATE):
            play(score=1)
        with self.assertRaises(services.ScoreError):
            play(score=1)
        play(sub="sub-b", score=1)  # another account is unaffected
        play(now=NOW + timedelta(minutes=2), score=1)  # a minute later it clears
        for _ in range(services.DEMO_RATE):
            demo(score=1)
        with self.assertRaises(services.ScoreError):
            demo(score=1)


class PublishTests(TestCase):
    def test_a_score_recorded_today_is_on_the_board_at_once(self):
        """#450: the owner's Pac-Man 1,280 sat in ScoreEvent with no standing until tomorrow. A recorded score now refreshes today's board in the same call."""
        play(score=30, now=NOW - timedelta(days=1))
        self.assertEqual(services.publish(NOW), NOW.date())
        self.assertEqual([r.score for r in Standing.objects.all()], [30])
        play(sub="sub-b", score=99, now=NOW + timedelta(hours=1))  # no publish step, no waiting for tomorrow
        self.assertEqual([r.score for r in Standing.objects.all()], [99, 30])
        self.assertEqual(services.board("snake")["date"], NOW.date().isoformat())

    def test_the_first_score_of_a_day_with_no_board_yet_appears(self):
        play(game="pacman", score=1280)
        self.assertEqual(list(Standing.objects.values_list("game", "score")), [("pacman", 1280)])
        self.assertEqual(BoardState.objects.get().published_on, NOW.date())

    def test_republishing_the_same_day_incorporates_newer_events_and_has_no_once_a_day_gate(self):
        self.assertEqual(services.publish(NOW), NOW.date())
        ScoreEvent.objects.create(sub="sub-a", game="snake", score=7, run=uuid.uuid4(), recorded_at=NOW + timedelta(hours=1))  # an event that reached the table without a refresh
        self.assertEqual(services.publish(NOW + timedelta(hours=2)), NOW.date())  # not None: the second publish of the date runs
        self.assertEqual([r.score for r in Standing.objects.all()], [7])

    def test_a_day_with_no_new_scores_republishes_the_same_board(self):
        play(score=30)
        before = list(Standing.objects.values_list("game", "rank", "name", "score", "sub"))
        services.publish(NOW + timedelta(hours=3))
        self.assertEqual(list(Standing.objects.values_list("game", "rank", "name", "score", "sub")), before)
        self.assertEqual(Standing.objects.count(), 1)

    def test_a_failed_refresh_never_fails_the_score_post(self):
        with mock.patch.object(services, "publish", side_effect=RuntimeError("boom")), self.assertLogs("apps.moab.leaderboard.services", "ERROR"):
            event, created = services.record_score(game="snake", score=5, run=run(), sub="sub-a", now=NOW)
        self.assertTrue(created)
        self.assertEqual(ScoreEvent.objects.get().pk, event.pk)  # the event is kept; the collector's next cycle publishes it
        services.publish(NOW)
        self.assertEqual([r.score for r in Standing.objects.all()], [5])

    def test_a_retried_post_does_not_refresh(self):
        body = dict(game="snake", score=5, run=run(), sub="sub-a", now=NOW)
        services.record_score(**body)
        with mock.patch.object(services, "publish") as publish:
            services.record_score(**body)
        publish.assert_not_called()

    def test_a_refused_score_leaves_the_board_alone(self):
        play(score=5)
        with self.assertRaises(services.ScoreError):
            services.record_score(game="snake", score=-1, run=run(), sub="sub-a", now=NOW)
        self.assertEqual([r.score for r in Standing.objects.all()], [5])

    def test_the_published_date_is_the_last_refreshs(self):
        self.assertIsNone(services.board("snake")["date"] or None)
        services.publish(NOW)
        self.assertEqual(services.board("snake")["date"], "2026-12-13")
        services.publish(NOW + timedelta(days=1))
        self.assertEqual(services.board("snake")["date"], "2026-12-14")

    def test_yesterdays_board_is_replaced_not_accumulated(self):
        play(score=10, now=NOW - timedelta(days=3))
        services.publish(NOW)
        first = list(Standing.objects.values_list("pk", flat=True))
        services.publish(NOW + timedelta(days=1))
        self.assertEqual(Standing.objects.count(), 1)  # one row for one player, not two
        self.assertFalse(Standing.objects.filter(pk__in=first).exists())

    def test_ranked_by_each_players_best_score_with_ties_by_name(self):
        services.set_tag("sub-a", "Alpha")
        services.set_tag("sub-b", "Bravo")
        play("sub-a", score=10, now=NOW - timedelta(days=2))
        play("sub-a", score=50, now=NOW - timedelta(days=1))
        play("sub-a", score=20, now=NOW - timedelta(hours=5))
        play("sub-b", score=50, now=NOW - timedelta(days=1))
        play("sub-c", score=70, now=NOW - timedelta(days=1), name="Cy Young")
        services.publish(NOW)
        self.assertEqual([(r.rank, r.name, r.score) for r in Standing.objects.filter(game="snake")], [(1, "CY", 70), (2, "Alpha", 50), (3, "Bravo", 50)])

    def test_zero_scores_are_not_ranked_and_each_game_has_its_own_board(self):
        play(score=0, now=NOW - timedelta(hours=1))
        play(game="pacman", score=100, now=NOW - timedelta(hours=1))
        services.publish(NOW)
        self.assertEqual(list(Standing.objects.values_list("game", "score")), [("pacman", 100)])

    def test_a_board_holds_the_top_ten(self):
        for i in range(15):
            play(f"sub-{i:02d}", score=i + 1, now=NOW - timedelta(hours=1), name=f"Player {i:02d}")
        services.publish(NOW)
        scores = [r.score for r in Standing.objects.filter(game="snake")]
        self.assertEqual(scores, list(range(15, 5, -1)))

    def test_scores_tie_to_the_profile_never_the_tag(self):
        play("sub-a", score=40, now=NOW - timedelta(days=2))
        services.set_tag("sub-a", "First1")
        play("sub-a", score=60, now=NOW - timedelta(days=1))
        services.publish(NOW)
        self.assertEqual([(r.name, r.score) for r in Standing.objects.all()], [("First1", 60)])
        services.set_tag("sub-a", "Second2")  # the tag changes; the scores are the same scores
        self.assertEqual([r.name for r in Standing.objects.all()], ["First1"])  # the board does not move until the next refresh (the collector's cycle)
        services.publish(NOW + timedelta(days=1))
        self.assertEqual([(r.name, r.score) for r in Standing.objects.all()], [("Second2", 60)])  # one row, the whole history, the new tag
        self.assertEqual(ScoreEvent.objects.filter(sub="sub-a").count(), 2)

    def test_clearing_the_tag_falls_back_to_the_initials(self):
        services.set_tag("sub-a", "Second2", name="Ada Lovelace")
        play("sub-a", score=5, now=NOW - timedelta(days=1))
        services.set_tag("sub-a", "")
        services.publish(NOW)
        self.assertEqual(Standing.objects.get().name, "AL")

    def test_the_board_never_carries_a_real_name(self):
        play("sub-a", score=9, now=NOW - timedelta(hours=1), name="Ada Lovelace")
        play("sub-b", score=8, now=NOW - timedelta(hours=1), name="Charles Babbage")
        services.set_tag("sub-b", "Engine1")
        demo("ZZZ", score=7, now=NOW - timedelta(hours=1))
        services.publish(NOW)
        everything = json.dumps({
            "board": services.board("snake", sub="sub-a"),
            "rows": list(Standing.objects.values()), "players": list(Player.objects.values("tag", "initials")),
        })
        for name in ("Ada", "Lovelace", "Charles", "Babbage"):
            self.assertNotIn(name, everything)
        self.assertEqual([r.name for r in Standing.objects.all()], ["AL", "Engine1", "ZZZ"])
        self.assertEqual({f.name for f in Player._meta.get_fields()}, {"id", "sub", "tag", "tag_key", "initials", "updated_at"})  # nowhere to keep a name

    def test_demo_entries_are_initials_with_no_account_and_one_row_per_initials(self):
        demo("ACE", score=10, now=NOW - timedelta(hours=3))
        demo("ACE", score=30, now=NOW - timedelta(hours=2))
        demo("BOB", score=20, now=NOW - timedelta(hours=1))
        services.publish(NOW)
        self.assertEqual([(r.name, r.score, r.sub) for r in Standing.objects.all()], [("ACE", 30, ""), ("BOB", 20, "")])


class BoardTests(TestCase):
    def test_the_viewers_own_row_is_marked_and_nobody_elses(self):
        play("sub-a", score=5, now=NOW - timedelta(hours=1))
        play("sub-b", score=9, now=NOW - timedelta(hours=1), name="Bo Peep")
        services.publish(NOW)
        rows = services.board("snake", sub="sub-a")["rows"]
        self.assertEqual([(r["rank"], r["name"], r["score"], r["mine"]) for r in rows], [(1, "BP", 9, False), (2, "AL", 5, True)])
        self.assertEqual([r["mine"] for r in services.board("snake")["rows"]], [False, False])
        self.assertNotIn("sub", rows[0])

    def test_an_unknown_game_is_refused(self):
        with self.assertRaises(services.ScoreError):
            services.board("zork1")

    def test_before_any_publish_the_board_is_empty_and_undated(self):
        self.assertEqual(services.board("snake"), {"game": "snake", "date": "", "rows": []})


class ArcadeTopTests(TestCase):
    """The jungleGYM panel's data (#381): top three, only games with scores, local to the deployment."""

    def test_only_the_top_three_of_each_game_and_only_games_with_scores(self):
        for i, score in enumerate((50, 40, 30, 20, 10)):
            play(sub=f"sub-{i}", game="snake", score=score, now=NOW - timedelta(hours=1))
        play(sub="sub-a", game="pacman", score=7, now=NOW - timedelta(hours=1))
        services.publish(NOW)
        data = services.arcade_top()
        self.assertEqual(data["date"], "2026-12-13")
        self.assertEqual([g["game"] for g in data["games"]], ["pacman", "snake"], "the unplayed games are not listed at all: no empty states")
        snake = next(g for g in data["games"] if g["game"] == "snake")
        self.assertEqual([r["score"] for r in snake["rows"]], [50, 40, 30])
        self.assertEqual([r["rank"] for r in snake["rows"]], [1, 2, 3])

    def test_a_name_is_the_tag_or_initials_and_the_viewers_own_row_is_marked(self):
        play("sub-a", game="snake", score=9, now=NOW - timedelta(hours=1))
        play("sub-b", game="snake", score=8, now=NOW - timedelta(hours=1), name="Bo Peep")
        services.set_tag("sub-b", "Pixel", name="Bo Peep")
        demo("ACE", game="snake", score=7, now=NOW - timedelta(hours=1))
        services.publish(NOW)
        rows = services.arcade_top(sub="sub-a")["games"][0]["rows"]
        self.assertEqual([(r["name"], r["mine"]) for r in rows], [("AL", True), ("Pixel", False), ("ACE", False)])

    def test_nothing_published_is_an_empty_list_not_an_error(self):
        self.assertEqual(services.arcade_top(), {"date": "", "games": []})

    def test_the_panel_lists_only_this_deployments_own_games(self):
        play(game="snake", score=9, now=NOW - timedelta(hours=1))
        services.publish(NOW)
        self.assertEqual([g["game"] for g in services.arcade_top()["games"]], ["snake"])
