from django.test import TestCase

from . import services
from .models import Pin, SavedBoardState


class SavedBoardStateTests(TestCase):
    def test_state_is_owned_and_unchanged_refreshes_do_not_write(self):
        params = {"filters": {"overdue": {"client_name": "Example Supply"}}}
        self.assertTrue(services.save_board_state("alice", "board", params, []))
        stamp = SavedBoardState.objects.get().updated_at
        self.assertFalse(services.save_board_state("alice", "board", params, []))
        self.assertEqual(SavedBoardState.objects.get().updated_at, stamp)
        self.assertEqual(services.board_state("alice", "board"), (params, []))
        self.assertEqual(services.board_state("bob", "board"), ({}, []))
        self.assertTrue(services.save_board_state("alice", "board", {}, []))
        self.assertEqual(services.board_state("alice", "board"), ({}, []))

    def test_pruning_keeps_pinned_state(self):
        Pin.objects.create(owner_sub="alice", title="Saved board", spec_key="saved")
        services.save_board_state("alice", "saved", {"period": "today"}, [])
        for number in range(services.MAX_UNPINNED_STATES + 1):
            services.save_board_state("alice", str(number), {"period": "today"}, [])
        self.assertEqual(services.board_state("alice", "0"), ({}, []))
        self.assertEqual(services.board_state("alice", "saved"), ({"period": "today"}, []))
        self.assertEqual(SavedBoardState.objects.count(), services.MAX_UNPINNED_STATES + 1)

    def test_an_older_write_does_not_replace_a_clear(self):
        self.assertTrue(services.save_board_state("alice", "board", {"period": "today"}, [], 5))
        self.assertTrue(services.clear_board_state("alice", "board", 8))
        self.assertFalse(services.save_board_state("alice", "board", {"period": "today"}, [], 5))
        self.assertEqual(services.board_state("alice", "board"), ({}, []))
        self.assertEqual(SavedBoardState.objects.get().revision, 8)
        self.assertTrue(services.save_board_state("alice", "board", {"period": "week"}, [], 9))
        self.assertEqual(services.board_state("alice", "board"), ({"period": "week"}, []))

    def test_a_clear_before_the_first_save_keeps_that_save_out(self):
        self.assertFalse(services.clear_board_state("alice", "board", 4))
        self.assertFalse(services.save_board_state("alice", "board", {"period": "today"}, [], 3))
        self.assertEqual(services.board_state("alice", "board"), ({}, []))
        self.assertEqual(SavedBoardState.objects.get().revision, 4)
