"""Joining a room and playing a turn over the real WebSocket consumer."""
import asyncio

from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.test import Client, TestCase, TransactionTestCase

from bingo_project.asgi import application
from game.consumers import DisconnectionManager
from game.models import Room


def make_room(names):
    clients = [Client() for _ in names]
    clients[0].post('/create/', {'player_name': names[0]})
    room = Room.objects.latest('id')
    for client, name in zip(clients[1:], names[1:]):
        client.post('/join/', {'player_name': name, 'room_code': room.code})
    return room, clients


class JoinTests(TestCase):
    def test_create_and_join(self):
        room, _ = make_room(['host', 'bob'])
        self.assertEqual(room.get_available_members_count(), 2)
        self.assertEqual(room.get_host().display_name, 'host')

    def test_name_already_taken(self):
        room, _ = make_room(['host', 'HOST'])
        self.assertEqual(room.members.count(), 1)

    def test_full_room(self):
        room, _ = make_room(['host', 'bob'])
        room.settings_max_players = 2
        room.save()
        Client().post('/join/', {'player_name': 'cat', 'room_code': room.code})
        self.assertEqual(room.members.count(), 2)


class TurnTests(TransactionTestCase):
    async def connect(self, room, client):
        cookie = f"sessionid={client.cookies['sessionid'].value}".encode()
        socket = WebsocketCommunicator(application, f'/ws/room/{room.code}/', headers=[(b'cookie', cookie)])
        connected, _ = await socket.connect()
        self.assertTrue(connected)
        return socket

    async def wait_for(self, socket, message_type):
        while True:
            message = await socket.receive_json_from(timeout=3)
            if message['type'] == message_type:
                return message

    async def test_only_the_player_in_turn_can_call(self):
        room, clients = await sync_to_async(make_room)(['host', 'bob'])
        sockets = [await self.connect(room, c) for c in clients]
        try:
            await sockets[0].send_json_to({'type': 'start_game'})
            for socket in sockets:
                await self.wait_for(socket, 'game_starting')
            for socket in sockets:
                await socket.send_json_to({'type': 'player_ready'})
                await asyncio.sleep(0.2)
            started = await self.wait_for(sockets[0], 'game_started')
            turn = 0 if started['current_turn']['name'] == 'host' else 1

            await sockets[1 - turn].send_json_to({'type': 'call_number', 'number': 7})
            error = await self.wait_for(sockets[1 - turn], 'error')
            self.assertEqual(error['message'], 'Not your turn')

            await sockets[turn].send_json_to({'type': 'call_number', 'number': 7})
            called = await self.wait_for(sockets[turn], 'number_called')
            self.assertEqual(called['called_numbers'], [7])
        finally:
            DisconnectionManager.cleanup_room(room.code)
            for socket in sockets:
                await socket.disconnect()
            DisconnectionManager.cleanup_room(room.code)
