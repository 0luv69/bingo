"""Game socket. See consumer_play, consumer_lobby and consumer_db."""
import json
import logging
from django.utils import timezone
from datetime import timedelta
from channels.generic.websocket import AsyncWebsocketConsumer
from .realtime_state import BOT_TAKEOVER_DELAY, TURN_LOCKS, CONNECTIONS, DisconnectionManager, is_live
from .consumer_db import DatabaseMixin
from .consumer_lobby import LobbyMixin
from .consumer_play import PlayMixin

logger = logging.getLogger(__name__)


class GameConsumer(LobbyMixin, PlayMixin, DatabaseMixin, AsyncWebsocketConsumer):
    """WebSocket consumer: connection handling and outgoing messages."""

    async def connect(self):
        self.room_code = self.scope['url_route']['kwargs']['room_code']
        self.room_group_name = f'bingo_{self.room_code}'
        
        # Get member from session
        session = self.scope.get('session', {})
        self.member_id = session.get('current_member_id')

        if not self.member_id:
            await self.accept()
            await self.send(text_data=json.dumps({
                "type": "connection_error",
                "reason": "Member ID not found in session"
            }))
            await self.close()
            return 

        # Verify member exists and is active
        member = await self.get_member()
        if not member:
            await self.accept()
            await self.send( text_data=json.dumps({
                "type": "connection_error",
                "reason": "Member is not active in this room"
            }))
            await self.close()
            return 
        

        # Join room group
        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()
        CONNECTIONS[member.id].add(self.channel_name)

        was_disconnected = member.connection_status == 'disconnected'

        # Cancel any pending disconnection timer & vote kick
        DisconnectionManager.cancel_disconnection_timer(self.room_code, member.id)
        DisconnectionManager.clear_vote_kick(self.room_code, member.id)
        
        current_round = await self.get_current_round()
        if was_disconnected or await self.is_bot_member(member.id):
            if current_round and current_round.status == 'playing':
                # Disable bot control
                await self.disable_bot_control(member.id)
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'player_reconnected_from_bot',
                        'member_id': member.id,
                        'member_name': member.display_name,
                        'message': f'{member.display_name} reconnected and resumed control',
                        'round_players': await self.get_round_players_data(),
                    }
                )
                

        await self.mark_member_connected(member.id, self.channel_name)
        
        # Broadcast player connected
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'player_connected',
                'member_id': member.id,
                'member_name': member.display_name,
                'is_reconnection': was_disconnected,
                'round_players': await self.get_round_players_data(),
            }
        )
        await self.recover_timers()

    async def recover_timers(self):
        """Re-create timers lost to a restart or an empty lobby."""
        async with TURN_LOCKS[self.room_code]:
            state = await self.timer_state()
            if state['setup_left'] is not None and not is_live(DisconnectionManager.get_setup_timer(self.room_code)):
                await self.start_setup_timer(state['setup_left'])
            if state['turn'] and not is_live(DisconnectionManager.get_turn_timer(self.room_code)):
                await self.start_turn_timer(*state['turn'])
        for member_id in state['disconnected']:
            if (not is_live(DisconnectionManager.get_disconnection_timer(self.room_code, member_id))
                    and not DisconnectionManager.get_vote_kick(self.room_code, member_id)):
                await self.start_disconnection_timer(member_id, state['grace'])

    async def disconnect(self, close_code):

        # Removing if member_id is not set for this consumer
        if not hasattr(self, 'member_id') or not self.member_id:
            await self.channel_layer.group_discard(self.room_group_name, self.channel_name)
            return

        sockets = CONNECTIONS.get(self.member_id, set())
        sockets.discard(self.channel_name)
        if sockets:  # another tab is still open
            await self.channel_layer.group_discard(self.room_group_name, self.channel_name)
            return
        CONNECTIONS.pop(self.member_id, None)

        member = await self.get_member()

        # If member not found, just remove from group
        if not member:
            await self.channel_layer.group_discard(self.room_group_name, self.channel_name)
            return

        # Check if member has left (not intentionally left)
        if member.connection_status == 'connected':
            # Unexpected disconnect - start grace period
            await self.mark_member_disconnected(member.id)
            current_round = await self.get_current_round()

            if current_round and current_round.status in ['setup', 'playing']:
                # Quick takeover for active game
                grace_period = BOT_TAKEOVER_DELAY
            else:
                # Full grace period for lobby
                grace_period = await self.get_grace_period()

            # Notify others
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type':  'player_disconnected',
                    'member_id': member.id,
                    'member_name': member.display_name,
                    'grace_period': grace_period,
                    'deadline': (timezone.now() + timedelta(seconds=grace_period)).isoformat(),
                    'round_players': await self.get_round_players_data(),
                }
            )

            # Start disconnection timer
            await self.start_disconnection_timer(member.id, grace_period)
        
        # Leave room group for player left
        await self.channel_layer.group_discard(self.room_group_name, self.channel_name)

    async def receive(self, text_data):
        try:
            data = json.loads(text_data)
            message_type = data.get('type', '')
            
            handlers = {
                'start_game': self.handle_start_game,
                'player_ready': self.handle_player_ready,
                'update_board': self.handle_update_board,
                'call_number': self.handle_call_number,
                'update_settings': self.handle_update_settings,
                'kick_player':  self.handle_kick_player,
                'new_round': self.handle_new_round,
                'leave_room': self.handle_leave_room,
                'cast_vote': self.handle_cast_vote,
            }
            
            handler = handlers.get(message_type)
            if handler:
                await handler(data)
            else:
                await self.send_error(f'Unknown message type: {message_type}')
                
        except json.JSONDecodeError:
            await self.send_error('Invalid JSON')
        except Exception:
            logger.exception('WebSocket message failed in room %s', self.room_code)
            await self.send_error('Something went wrong. Please try again.')

    async def dispatch(self, message):
        """Remove other players' scores before a broadcast leaves the server."""
        if 'round_players' in message and await self.scores_are_hidden():
            players = [
                p if p['member_id'] == self.member_id else {**p, 'completed_lines': None}
                for p in message['round_players']
            ]
            message = {**message, 'round_players': players}
        await super().dispatch(message)

    async def player_connected(self, event):
        await self.send(text_data=json.dumps({
            'type': 'player_connected',
            'member_id': event['member_id'],
            'member_name':  event['member_name'],
            'is_reconnection': event['is_reconnection'],
            'round_players': event['round_players'],
        }))

    async def player_disconnected(self, event):
        await self.send(text_data=json.dumps({
            'type': 'player_disconnected',
            'member_id': event['member_id'],
            'member_name': event['member_name'],
            'grace_period': event['grace_period'],
            'deadline': event['deadline'],
            'round_players': event['round_players'],
        }))

    async def player_voted_ended(self, event):
        await self.send(text_data=json.dumps({
            'type': 'player_voted_ended',
            'kicked_member_id': event['kicked_member_id'],
            'kicked_name': event['kicked_name'],
            'new_cohost_name': event['new_cohost_name'],
            'new_cohost_id': event['new_cohost_id'],
            'round_players': event['round_players'],
        }))

    async def player_timerestarted(self, event):
        await self.send(text_data=json.dumps({
            'type': 'player_timerestarted',
            'member_id': event['member_id'],
            'member_name': event['member_name'],
            'grace_period': event['grace_period'],
            'deadline': event['deadline'],
            'round_players': event['round_players'],
        }))

    async def player_left(self, event):
        await self.send(text_data=json.dumps({
            'type': 'player_left',
            'member_id': event['member_id'],
            'member_name': event['member_name'],
            'was_host':  event['was_host'],
            'new_cohost_id': event['new_cohost_id'],
            'new_cohost_name': event['new_cohost_name'],
            'round_players': event['round_players'],
        }))

    async def player_bot_controlled(self, event):
        await self.send(text_data=json.dumps({
            'type': 'player_bot_controlled',
            'member_id':  event['member_id'],
            'member_name': event['member_name'],
            'message': event['message'],
            'show_score': event['show_score'],
            'round_players': event['round_players'],
        }))

    async def player_reconnected_from_bot(self, event):
        await self.send(text_data=json.dumps({
            'type': 'player_reconnected_from_bot',
            'member_id': event['member_id'],
            'member_name':  event['member_name'],
            'message': event['message'],
            'round_players': event['round_players'],
        }))

    async def vote_kick_started(self, event):
        await self.send(text_data=json.dumps({
            'type': 'vote_kick_started',
            'target_member_id': event['target_member_id'],
            'target_member_name': event['target_member_name'],
            'total_voters': event['total_voters'],
            'total_time': event['total_time'],
        }))

    async def vote_updated(self, event):
        await self.send(text_data=json.dumps({
            'type': 'vote_updated',
            'target_member_id':  event['target_member_id'],
            'votes': event['votes'],
            'target_name': event['target_name'],
            'total_voters': event['total_voters'],
            'total_voted': event['total_voted'],
        }))

    async def game_starting(self, event):
        await self.send(text_data=json.dumps({
            'type': 'game_starting',
            'status': event['status'],
            'duration':  event['duration'],
            'deadline': event['deadline'],
            'message': event['message'],
            'round_players': event['round_players'],
        }))

    async def player_ready_update(self, event):
        await self.send(text_data=json.dumps({
            'type': 'player_ready',
            'member_id': event['member_id'],
            'member_name': event['member_name'],
            'ready_count': event['ready_count'],
            'total_count': event['total_count'],
            'round_players': event['round_players'],
        }))

    async def game_started(self, event):
        await self.send(text_data=json.dumps({
            'type': 'game_started',
            'current_turn': event['current_turn'],
            'duration': event['duration'],
            'round_players':  event['round_players'],
            'show_score': event['show_score'],
        }))

    async def number_called(self, event):
        await self.send(text_data=json.dumps({
            'type': 'number_called',
            'number': event['number'],
            'called_numbers': event['called_numbers'],
            'is_auto_pick': event['is_auto_pick'],
            'is_bot_called': event.get('is_bot_called', False),
            'next_turn': event['next_turn'],
            'duration': event['duration'],
            #'deadline': event['deadline'],
            'round_players': event['round_players'],
            'show_score': event['show_score'],
        }))

    async def game_won(self, event):
        await self.send(text_data=json.dumps({
            'type': 'game_won',
            'winners': event['winners'],
            'is_tie': event['is_tie'],
            'round_players': event['round_players'],
        }))

    async def settings_updated(self, event):
        await self.send(text_data=json.dumps({
            'type': 'settings_updated',
            'settings': event['settings'],
            'updated_by': event['updated_by'],
        }))

    async def player_kicked(self, event):
        await self.send(text_data=json.dumps({
            'type': 'player_kicked',
            'kicked_member_id': event['kicked_member_id'],
            'kicked_name': event['kicked_name'],
            'round_players': event['round_players'],
        }))

    async def new_round_created(self, event):
        await self.send(text_data=json.dumps({
            'type': 'new_round_created',
            'round_number': event['round_number'],
            'message': event['message'],
        }))

    async def send_error(self, message):
        await self.send(text_data=json.dumps({
            'type': 'error',
            'message': message
        }))
