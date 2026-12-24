"""One test per phase 2 fix."""
import asyncio
from unittest import mock

from asgiref.sync import sync_to_async
from django.test import TestCase, TransactionTestCase

from game.consumers import DisconnectionManager, GameConsumer
from . import test_flow
from .test_flow import make_room

BAD_NAME = "a');alert(1)//"
TAG_NAME = '<img src=x onerror=alert(1)>'


class NameTests(TestCase):
    def test_names_are_never_written_into_javascript(self):
        room, clients = make_room(['host', BAD_NAME, TAG_NAME])
        page = clients[0].get(f'/room/{room.code}/lobby/').content.decode()
        self.assertNotIn('kickPlayer(' + str(room.members.get(display_name=BAD_NAME).id), page)
        self.assertNotIn(TAG_NAME, page)
        self.assertIn('data-name="a&#x27;);alert(1)//"', page)

    def test_unused_endpoints_are_gone(self):
        room, clients = make_room(['host', 'bob'])
        for url in [f'/api/room/{room.code}/status/', f'/room/{room.code}/kick/', f'/room/{room.code}/settings/']:
            self.assertEqual(clients[0].get(url).status_code, 404, url)


class GameSecurityTests(TransactionTestCase):
    connect = test_flow.TurnTests.connect
    wait_for = test_flow.TurnTests.wait_for

    async def start(self, show_score=False):
        room, clients = await sync_to_async(make_room)(['host', 'bob'])
        room.settings_show_score = show_score
        await sync_to_async(room.save)()
        sockets = [await self.connect(room, c) for c in clients]
        await sockets[0].send_json_to({'type': 'start_game'})
        for socket in sockets:
            await self.wait_for(socket, 'game_starting')
        for socket in sockets:
            await socket.send_json_to({'type': 'player_ready'})
            await asyncio.sleep(0.2)
        started = await self.wait_for(sockets[0], 'game_started')
        await self.wait_for(sockets[1], 'game_started')
        turn = 0 if started['current_turn']['name'] == 'host' else 1
        return room, clients, sockets, turn

    async def stop(self, room, sockets):
        DisconnectionManager.cleanup_room(room.code)
        for socket in sockets:
            await socket.disconnect()
        DisconnectionManager.cleanup_room(room.code)

    async def test_two_tabs_get_one_call_per_turn(self):
        room, clients, sockets, turn = await self.start()
        sockets.append(await self.connect(room, clients[turn]))
        try:
            await asyncio.gather(
                sockets[turn].send_json_to({'type': 'call_number', 'number': 1}),
                sockets[2].send_json_to({'type': 'call_number', 'number': 2}),
            )
            await asyncio.sleep(1)
            current_round = await sync_to_async(room.get_current_round)()
            self.assertEqual(len(current_round.called_numbers), 1)
        finally:
            await self.stop(room, sockets)

    async def scores_seen_by_first_player(self, show_score):
        room, _, sockets, turn = await self.start(show_score)
        try:
            await sockets[turn].send_json_to({'type': 'call_number', 'number': 3})
            message = await self.wait_for(sockets[0], 'number_called')
            return {p['name']: p['completed_lines'] for p in message['round_players']}
        finally:
            await self.stop(room, sockets)

    async def test_hidden_scores_are_not_sent(self):
        self.assertEqual(await self.scores_seen_by_first_player(False), {'host': 0, 'bob': None})

    async def test_visible_scores_are_sent(self):
        self.assertEqual(await self.scores_seen_by_first_player(True), {'host': 0, 'bob': 0})

    async def test_internal_errors_are_not_shown(self):
        room, clients = await sync_to_async(make_room)(['host'])
        socket = await self.connect(room, clients[0])
        try:
            with mock.patch.object(GameConsumer, 'handle_start_game', side_effect=RuntimeError('secret detail')), \
                    self.assertLogs('game.consumers', 'ERROR'):
                await socket.send_json_to({'type': 'start_game'})
                error = await self.wait_for(socket, 'error')
            self.assertNotIn('secret', error['message'])
        finally:
            await self.stop(room, [socket])
