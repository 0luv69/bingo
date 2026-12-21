"""Win and board rules. Run: python manage.py test game"""
from django.test import SimpleTestCase, TestCase

from game.models import GameRound, Room, RoomMember, RoundPlayer
from game.utils import check_completed_lines, determine_winners, generate_winning_lines, validate_board


def ordered_board(size=5):
    return [[row * size + col + 1 for col in range(size)] for row in range(size)]


class BoardTests(SimpleTestCase):
    def test_generated_boards_are_valid_for_every_size(self):
        for size in range(5, 11):
            self.assertTrue(validate_board(RoundPlayer.generate_board(size), size))

    def test_duplicate_number_is_rejected(self):
        board = ordered_board()
        board[0][0] = 2
        self.assertFalse(validate_board(board, 5))

    def test_rows_columns_and_two_diagonals(self):
        self.assertEqual(len(generate_winning_lines(7)), 16)

    def test_completed_row_is_counted_once(self):
        lines = check_completed_lines(ordered_board(), [1, 2, 3, 4, 5], [], 5)
        self.assertEqual(lines, [0])
        self.assertEqual(check_completed_lines(ordered_board(), [1, 2, 3, 4, 5], lines, 5), [0])


class WinnerTests(TestCase):
    def setUp(self):
        room = Room.objects.create(code='TST222')
        self.round = GameRound.create_new_round(room)
        self.players = []
        for n, name in enumerate(['a', 'b'], start=1):
            member = RoomMember.objects.create(room=room, session_key=name, display_name=name)
            self.players.append(RoundPlayer.objects.create(
                game_round=self.round, room_member=member, board=ordered_board(), turn_order=n))

    def test_five_lines_needed_on_5x5(self):
        self.round.called_numbers = list(range(1, 21))  # four full rows
        self.assertEqual(determine_winners(self.round, self.players[0]), [])

    def test_caller_wins_when_both_complete(self):
        self.round.called_numbers = list(range(1, 26))
        self.assertEqual(determine_winners(self.round, self.players[1]), [self.players[1]])
