"""Leaving, rejoining, tabs, kicks and timer recovery."""
import asyncio
from datetime import timedelta
from unittest.mock import patch

from asgiref.sync import async_to_sync, sync_to_async
from channels.testing import WebsocketCommunicator
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from bingo_project.asgi import application
from game import consumer_db
from game.consumers import DisconnectionManager, GameConsumer
from game.models import RoomMember

from .test_flow import make_room


def member(room, name):
    return room.members.get(display_name=name)


def rejoin(client, room, name):
    client.post('/join/', {'player_name': name, 'room_code': room.code})


def set_status(room, status):
    room.rounds.update(status=status)


class MembershipTests(TransactionTestCase):
    def test_left_player_is_not_in_next_round(self):  # bug 1
        room, _ = make_room(['host', 'bob', 'cat'])
        member(room, 'bob').leave_room()
        set_status(room, 'finished')
        consumer = GameConsumer()
        consumer.room_code = room.code
        async_to_sync(consumer.create_new_round)()
        players = room.get_current_round().players.all()
        self.assertEqual(sorted(p.display_name for p in players), ['cat', 'host'])

    def test_host_then_new_host_leaving(self):  # bug 2
        room, _ = make_room(['host', 'bob', 'cat'])
        member(room, 'host').leave_room()
        self.assertEqual(member(room, 'bob').role, 'host')
        member(room, 'bob').leave_room()
        self.assertEqual(member(room, 'cat').role, 'host')

    def test_returning_host_does_not_make_two_hosts(self):
        room, clients = make_room(['host', 'bob'])
        member(room, 'host').leave_room()
        rejoin(clients[0], room, 'host')
        self.assertEqual(list(room.members.filter(role='host').values_list('display_name', flat=True)), ['bob'])

    def test_seat_holder_can_rejoin_full_running_game(self):  # bug 3
        room, clients = make_room(['host', 'bob'])
        room.settings_max_players = 2
        room.save()
        set_status(room, 'playing')
        member(room, 'bob').mark_disconnected()
        page = clients[1].get(f'/join/{room.code}/')
        self.assertTrue(page.context['can_join'])
        response = clients[1].post(f'/join/{room.code}/', {'player_name': 'bob'})
        self.assertEqual(response.status_code, 302)
        self.assertIn('/lobby/', response.url)
        stranger = Client().post(f'/join/{room.code}/', {'player_name': 'dan'})
        self.assertEqual(stranger.url, '/')
        self.assertEqual(room.members.count(), 2)


class KickTests(TestCase):
    def test_two_kicks_can_return_third_bans_and_frees_name(self):
        room, clients = make_room(['host', 'bob'])
        for _ in range(2):
            member(room, 'bob').kick()
            Client().post('/join/', {'player_name': 'bob', 'room_code': room.code})
            self.assertEqual(room.members.count(), 2)  # name stays reserved
            rejoin(clients[1], room, 'bob')
            self.assertEqual(member(room, 'bob').connection_status, 'connected')
        bob = member(room, 'bob')
        bob.kick()
        rejoin(clients[1], room, 'bob')
        bob.refresh_from_db()
        self.assertEqual(bob.connection_status, 'banned')
        Client().post('/join/', {'player_name': 'bob', 'room_code': room.code})
        self.assertEqual(room.members.filter(connection_status='connected', display_name='bob').count(), 1)


class SocketTests(TransactionTestCase):
    async def connect(self, room, client):
        cookie = f"sessionid={client.cookies['sessionid'].value}".encode()
        socket = WebsocketCommunicator(application, f'/ws/room/{room.code}/', headers=[(b'cookie', cookie)])
        connected, _ = await socket.connect()
        self.assertTrue(connected)
        await asyncio.sleep(0.2)
        return socket

    async def finish(self, room, *sockets):
        DisconnectionManager.cleanup_room(room.code)
        for socket in sockets:
            await socket.disconnect()
        DisconnectionManager.cleanup_room(room.code)

    async def status(self, room, name):
        return (await sync_to_async(member)(room, name)).connection_status

    async def test_closing_one_of_two_tabs(self):  # bug 5
        room, clients = await sync_to_async(make_room)(['host', 'bob'])
        first = await self.connect(room, clients[1])
        second = await self.connect(room, clients[1])
        await first.disconnect()
        self.assertEqual(await self.status(room, 'bob'), 'connected')
        await second.disconnect()
        self.assertEqual(await self.status(room, 'bob'), 'disconnected')
        await self.finish(room)

    async def test_kicked_player_closing_tab_stays_kicked(self):
        room, clients = await sync_to_async(make_room)(['host', 'bob'])
        socket = await self.connect(room, clients[1])
        await sync_to_async(lambda: member(room, 'bob').kick())()
        await socket.disconnect()
        self.assertEqual(await self.status(room, 'bob'), 'kicked')
        await self.finish(room)

    async def test_restart_restores_turn_timer(self):  # bug 12
        room, clients = await sync_to_async(make_room)(['host', 'bob'])

        def mid_game():  # as the database looks after a restart: no timers, expired turn
            current = room.get_current_round()
            current.status = 'playing'
            current.current_turn = current.players.order_by('turn_order').first()
            current.turn_deadline = timezone.now() - timedelta(seconds=30)
            current.save()

        await sync_to_async(mid_game)()
        with patch.object(consumer_db, 'STARTED_AT', timezone.now()):
            socket = await self.connect(room, clients[0])
        self.assertEqual(await self.status(room, 'bob'), 'disconnected')
        await asyncio.sleep(1.5)
        current = await sync_to_async(room.get_current_round)()
        self.assertEqual(len(current.called_numbers), 1)
        await self.finish(room, socket)

    async def test_lonely_disconnected_player_gets_a_vote_later(self):  # bug 13
        room, clients = await sync_to_async(make_room)(['host', 'bob'])
        await sync_to_async(lambda: member(room, 'bob').mark_disconnected())()
        socket = await self.connect(room, clients[0])
        member_id = (await sync_to_async(member)(room, 'bob')).id
        self.assertIsNotNone(DisconnectionManager.get_disconnection_timer(room.code, member_id))
        await self.finish(room, socket)

    async def test_tied_vote_timeout_restarts_grace(self):  # bug 13
        room, clients = await sync_to_async(make_room)(['host', 'bob'])
        await sync_to_async(lambda: room.__class__.objects.filter(pk=room.pk).update(settings_grace_period=0))()
        await sync_to_async(lambda: member(room, 'bob').mark_disconnected())()
        consumer = GameConsumer()
        consumer.room_code, consumer.member_id = room.code, None
        member_id = (await sync_to_async(member)(room, 'bob')).id
        sent = []

        class Layer:
            async def group_send(self, group, message):
                await asyncio.sleep(0)
                sent.append(message['type'])

        consumer.channel_layer, consumer.room_group_name = Layer(), 'x'
        DisconnectionManager.start_vote_kick(room.code, member_id, 'bob', None)
        vote = asyncio.create_task(consumer.complete_vote_kick(member_id, {'kick': 1, 'keep': 1}))
        DisconnectionManager.get_vote_kick(room.code, member_id)['task'] = vote
        await asyncio.wait([vote])
        self.assertIn('player_timerestarted', sent)
        DisconnectionManager.cleanup_room(room.code)


class MigrationTests(TransactionTestCase):
    def test_inactive_members_become_left(self):
        def migrate(name):
            executor = MigrationExecutor(connection)
            executor.migrate([('game', name)])
            return MigrationExecutor(connection).loader.project_state([('game', name)]).apps

        apps = migrate('0011_profile')
        try:
            room = apps.get_model('game', 'Room').objects.create(code='ABC234')
            apps.get_model('game', 'RoomMember').objects.create(
                room=room, display_name='old', session_key='s', is_active=False)
        finally:
            migrate('0012_remove_roommember_is_active')
        self.assertEqual(RoomMember.objects.get().connection_status, 'left')


class FullGameTests(SocketTests.__base__):
    connect = SocketTests.connect
    finish = SocketTests.finish

    async def wait_for(self, socket, message_type):
        while True:
            message = await socket.receive_json_from(timeout=3)
            self.assertNotEqual(message['type'], 'error', message)
            if message['type'] == message_type:
                return message

    async def test_play_to_a_winner_then_play_again_and_leave(self):
        room, clients = await sync_to_async(make_room)(['host', 'bob'])
        sockets = [await self.connect(room, c) for c in clients]
        try:
            await sockets[0].send_json_to({'type': 'update_settings', 'settings': {'show_score': True}})
            await self.wait_for(sockets[0], 'settings_updated')
            await sockets[0].send_json_to({'type': 'start_game'})
            await self.wait_for(sockets[1], 'game_starting')
            for socket in sockets:
                await socket.send_json_to({'type': 'player_ready'})
                await asyncio.sleep(0.2)
            started = await self.wait_for(sockets[0], 'game_started')
            turn = 0 if started['current_turn']['name'] == 'host' else 1
            for number in range(1, 26):
                await sockets[turn].send_json_to({'type': 'call_number', 'number': number})
                await self.wait_for(sockets[turn], 'number_called')
                await asyncio.sleep(0.2)  # the winner is saved after the call is sent
                status = (await sync_to_async(room.get_current_round)()).status
                if status == 'finished':
                    break
                turn = 1 - turn
            await self.wait_for(sockets[0], 'game_won')
            await sockets[1].send_json_to({'type': 'new_round'})
            await self.wait_for(sockets[1], 'new_round_created')
            await sockets[0].send_json_to({'type': 'leave_room'})
            left = await self.wait_for(sockets[1], 'player_left')
            self.assertEqual(left['new_cohost_name'], 'bob')
        finally:
            await self.finish(room, *sockets)
