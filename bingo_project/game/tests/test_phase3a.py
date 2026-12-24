"""One test for each phase 3a bug."""
import asyncio

from asgiref.sync import async_to_sync, sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import User
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from bingo_project.asgi import application
from game.consumers import DisconnectionManager, GameConsumer
from game.models import Profile, Room, RoundPlayer
from game.utils import determine_winners

from .test_flow import make_room


def consumer_for(room):
    consumer = GameConsumer()
    consumer.room_code = room.code
    return consumer


class PlayAgainTests(TransactionTestCase):
    def test_repeated_play_again_makes_one_round(self):  # bug 4
        room, _ = make_room(['host', 'bob'])
        first = room.get_current_round()
        first.status = 'finished'
        first.save()
        consumer = consumer_for(room)
        async_to_sync(consumer.create_new_round)()
        async_to_sync(consumer.create_new_round)()
        self.assertEqual(room.rounds.count(), 2)


class Phase3aTests(TestCase):
    def test_direct_join_bad_name_shows_form(self):  # bug 6
        room, _ = make_room(['host'])
        for name in ['', 'x' * 31]:
            response = Client().post(f'/join/{room.code}/', {'player_name': name})
            self.assertEqual(response.status_code, 200)

    def test_unknown_room_type_becomes_public(self):  # bug 7
        Client().post('/create/', {'player_name': 'host', 'room_type': 'secret'})
        self.assertEqual(Room.objects.get().visibility_type, 'public')

    def test_settings_read_the_checkbox(self):  # bug 8 (checks the template source)
        room, clients = make_room(['host'])
        page = clients[0].get(reverse('lobby', args=[room.code])).content.decode()
        self.assertIn("show_score: document.getElementById('show-score').checked", page)

    def test_large_board_has_one_circle_per_line(self):  # bug 9
        room, clients = make_room(['host', 'bob'])
        room.settings_board_size = 7
        room.save()
        current = room.get_current_round()
        current.status = 'playing'
        current.save()
        page = clients[0].get(reverse('game', args=[room.code])).content.decode()
        self.assertEqual(page.count('id="letter-'), 7)

    def test_turn_order_is_unique(self):  # bug 10
        room, _ = make_room(['host'])
        Client().post(f'/join/{room.code}/', {'player_name': 'bob'})
        orders = list(room.get_current_round().players.values_list('turn_order', flat=True))
        self.assertEqual(sorted(orders), [1, 2])

    def test_other_lines_counted_when_caller_wins(self):  # bug 11
        room, _ = make_room(['host', 'bob'])
        current = room.get_current_round()
        caller, other = current.players.order_by('turn_order')
        board = [[row * 5 + col + 1 for col in range(5)] for row in range(5)]
        RoundPlayer.objects.filter(game_round=current).update(board=board)
        current.called_numbers = list(range(1, 26))
        caller.refresh_from_db()
        self.assertEqual(determine_winners(current, caller), [caller])
        other.refresh_from_db()
        self.assertEqual(other.completed_lines, 12)


class StatsTests(TransactionTestCase):
    def test_stats_recorded_once_for_accounts(self):  # bug 14
        room, _ = make_room(['host', 'bob'])
        user = User.objects.create_user('amy')
        member = room.members.get(display_name='bob')
        member.user = user
        member.save()
        winner = room.get_current_round().players.get(room_member=member)
        consumer = consumer_for(room)
        async_to_sync(consumer.end_game)([winner.id])
        async_to_sync(consumer.end_game)([winner.id])
        profile = Profile.objects.get(user=user)
        self.assertEqual((profile.game_played, profile.game_won), (1, 1))
        self.assertEqual(Profile.objects.count(), 1)


class PlayAgainSocketTests(TransactionTestCase):
    async def test_two_play_again_messages(self):  # bug 4, through the socket
        room, clients = await sync_to_async(make_room)(['host', 'bob'])
        await sync_to_async(lambda: room.rounds.update(status='finished'))()
        sockets = []
        try:
            for client in clients:
                cookie = f"sessionid={client.cookies['sessionid'].value}".encode()
                socket = WebsocketCommunicator(application, f'/ws/room/{room.code}/', headers=[(b'cookie', cookie)])
                await socket.connect()
                sockets.append(socket)
            for socket in sockets:
                await socket.send_json_to({'type': 'new_round'})
            await asyncio.sleep(0.5)
            self.assertEqual(await sync_to_async(room.rounds.count)(), 2)
            for socket in sockets:
                types = []
                while not await socket.receive_nothing():
                    types.append((await socket.receive_json_from())['type'])
                self.assertEqual(types.count('new_round_created'), 1)
                self.assertNotIn('error', types)
        finally:
            DisconnectionManager.cleanup_room(room.code)
            for socket in sockets:
                await socket.disconnect()
            DisconnectionManager.cleanup_room(room.code)
