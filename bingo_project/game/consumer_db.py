"""Database reads and writes used by the game socket."""
import random
from django.utils import timezone
from datetime import timedelta
from django.db import transaction
from channels.db import database_sync_to_async
from .models import Room, RoomMember, GameRound, RoundPlayer, CalledNumberHistory
from .utils import determine_winners
from .realtime_state import CONNECTIONS, STARTED_AT, DisconnectionManager


class DatabaseMixin:
    @database_sync_to_async
    def timer_state(self):
        room = Room.objects.get(code=self.room_code)
        # Members from before a restart who have not come back are not really connected
        for member in room.members.filter(connection_status='connected', joined_at__lt=STARTED_AT):
            if not CONNECTIONS.get(member.id):
                member.mark_disconnected()

        current_round = room.get_current_round()
        state = {
            'setup_left': None,
            'turn': None,
            'grace': room.settings_grace_period,
            'disconnected': list(room.members.filter(connection_status='disconnected').values_list('id', flat=True)),
        }
        if not current_round:
            return state
        left = 0
        if current_round.turn_deadline:
            left = (current_round.turn_deadline - timezone.now()).total_seconds()
        left = max(1, left)
        if current_round.status == 'setup':
            state['setup_left'] = left
        elif current_round.status == 'playing' and current_round.current_turn:
            player = current_round.current_turn
            state['turn'] = (left, player.room_member_id, player.is_bot_controlled)
        return state

    @database_sync_to_async
    def is_bot_member(self, member_id):
        current_round = Room.objects.get(code=self.room_code).get_current_round()
        return bool(current_round and current_round.players.filter(
            room_member_id=member_id, is_bot_controlled=True).exists())

    @database_sync_to_async
    def scores_are_hidden(self):
        room = Room.objects.filter(code=self.room_code).first()
        if not room or room.settings_show_score:
            return False
        current_round = room.get_current_round()
        # Scores are revealed to everyone once the game is over
        return bool(current_round and current_round.status in ('setup', 'playing'))

    @database_sync_to_async
    def get_room(self):
        try:
            return Room.objects.get(code=self.room_code)
        except Room.DoesNotExist:
            return None

    @database_sync_to_async
    def get_member(self):
        if not self.member_id:
            return None
        try:
            return RoomMember.objects.get(id=self.member_id, room__code=self.room_code, connection_status__in=['connected', 'disconnected'])
        except RoomMember.DoesNotExist:
            return None

    @database_sync_to_async
    def get_member_by_id(self, member_id):
        try:
            return RoomMember.objects.get(id=member_id, room__code=self.room_code)
        except RoomMember.DoesNotExist:
            return None

    @database_sync_to_async
    def get_current_round(self):
        try:
            room = Room.objects.get(code=self.room_code)
            return room.get_current_round()
        except Room.DoesNotExist:
            return None
        except Exception as e:
            return None

    @database_sync_to_async
    def get_round_player(self, member_id):
        try:
            room = Room.objects.get(code=self.room_code)
            current_round = room.get_current_round()
            if current_round: 
                return current_round.players.filter(room_member_id=member_id).first()
        except: 
            pass
        return None

    @database_sync_to_async
    def get_round_players_data(self):
        try:
            room = Room.objects.get(code=self.room_code)
            current_round: GameRound = room.get_current_round()
            if not current_round:
                return []
            
            players:RoundPlayer = current_round.players.select_related('room_member','room_member__user').filter( room_member__connection_status__in=['connected', 'disconnected'])
            result = []
            for p in players:
                player_data = {
                    'id': p.id,
                    'member_id': p.room_member.id,
                    'name': p.display_name,
                    'role': p.role,
                    'is_host': p.is_host,
                    'is_ready': p.is_ready,
                    'completed_lines': p.completed_lines,
                    'connection_status': p.connection_status,
                    'is_bot_controlled': p.is_bot_controlled,
                    'user': None
                }
                if p.room_member.user:
                    player_data['user'] = {
                        'id':  p.room_member.user.id,
                        'username':  p.room_member.user.username,
                    }
                result.append(player_data)
            return result
        
        except Exception as e:
            print(f"Error in get_round_players_data:  {e}")
            return []

    @database_sync_to_async
    def get_round_players_count(self, only_connected=False):
        try:
            room = Room.objects.get(code=self.room_code)
            current_round: GameRound = room.get_current_round()
            if not current_round:
                return 0
            if only_connected:
                return current_round.players.filter(
                    room_member__connection_status='connected'
                ).count()
            return current_round.players.filter(
                room_member__connection_status__in=RoomMember.PRESENT
            ).count()
        except:
            return 0

    @database_sync_to_async
    def get_grace_period(self):
        try:
            room = Room.objects.get(code=self.room_code)
            return room.settings_grace_period
        except: 
            return 10

    @database_sync_to_async
    def get_connected_voters_count(self, exclude_member_id):
        try:
            room:Room = Room.objects.get(code=self.room_code)
            return room.members.filter(
                connection_status='connected'
            ).exclude(id=exclude_member_id).count()
        except:
            return 0

    @database_sync_to_async
    def mark_member_connected(self, member_id, channel_name):
        try:
            member = RoomMember.objects.get(id=member_id)
            member.mark_connected(channel_name)
        except: 
            pass

    @database_sync_to_async
    def mark_member_disconnected(self, member_id):
        try:
            member = RoomMember.objects.get(id=member_id)
            member.mark_disconnected()
        except:
            pass

    @database_sync_to_async
    def mark_all_players_ready(self):
        room = Room.objects.get(code=self.room_code)
        current_round: GameRound = room.get_current_round()
        if current_round:
            current_round.players.update(is_ready=True)
            return True
        return False

    @database_sync_to_async
    def set_player_bot_controlled(self, member_id, value):
        try:
            room = Room.objects.get(code=self.room_code)
            current_round: GameRound = room.get_current_round()
            if current_round:
                current_round.players.filter(room_member_id=member_id).update(is_bot_controlled=value)
        except:
            pass

    @database_sync_to_async
    def is_player_bot_controlled(self, round_player_id):
        try:
            return RoundPlayer.objects.filter(id=round_player_id, is_bot_controlled=True).exists()
        except:
            return False

    @database_sync_to_async
    def get_bot_players(self):
        try:
            room = Room.objects.get(code=self.room_code)
            current_round: GameRound = room.get_current_round()
            if not current_round:
                return []
            bot_players = current_round.players.filter(is_bot_controlled=True)
            return [{
                'id': p.id,
                'member_id': p.room_member.id,
            } for p in bot_players]
        except:
            return []

    @database_sync_to_async
    def leave_room_db(self, member_id):
        """Remove member from room.  Returns new host name if host changed."""
        try:
            member = RoomMember.objects.get(id=member_id, room__code=self.room_code)
            
            # Always cancel timers/vote state for this member
            DisconnectionManager.cancel_disconnection_timer(self.room_code, member.id)
            DisconnectionManager.clear_vote_kick(self.room_code, member.id)
            
            new_host_member = member.leave_room()

            # Check if room is empty AFTER leaving
            should_cleanup = member.room.get_available_members_count() == 0
            
            if should_cleanup:
                member.room.is_active = False
                member.room.save()

            if new_host_member:
                return (new_host_member.display_name, new_host_member.id, should_cleanup)
            return (None, None, should_cleanup)
        except:
            return None, None, False

    @database_sync_to_async
    def start_setup_phase(self, duration):
        room: Room = Room.objects.get(code=self.room_code)
        current_round: GameRound = room.get_current_round()
        if current_round:
            current_round.status = 'setup'
            current_round.turn_deadline = timezone.now() + timedelta(seconds=duration)
            current_round.started_at = timezone.now()
            current_round.save()
        
            board_size = room.settings_board_size
            for player in current_round.players.all():
                player:RoundPlayer
                board = player.generate_board(board_size)
                player.board = board
                player.save(update_fields=['board'])
        else:
            print("No active round found when starting setup phase")

    @database_sync_to_async
    def mark_player_ready(self, player_id):
        RoundPlayer.objects.filter(id=player_id).update(is_ready=True)

    @database_sync_to_async
    def save_player_board(self, player_id, board):
        RoundPlayer.objects.filter(id=player_id).update(board=board)

    @database_sync_to_async
    def start_playing_phase(self):
        room: Room = Room.objects.get(code=self.room_code)
        current_round: GameRound = room.get_current_round()
        if not current_round:
            return None
        if current_round.status != 'setup': return None

        current_round.status = 'playing'
        first_player: RoundPlayer = current_round.get_next_turn_player()
        if first_player:
            current_round.current_turn = first_player
            current_round.turn_deadline = timezone.now() + timedelta(seconds=room.settings_turn_duration)
        current_round.save(update_fields=['status', 'current_turn', 'turn_deadline'])
        
        if first_player:
            return {
                'id': first_player.id,
                'member_id': first_player.room_member.id,
                'name': first_player.display_name,
            }
        return None

    @database_sync_to_async
    def get_current_turn_id(self):
        room = Room.objects.get(code=self.room_code)
        current_round: GameRound = room.get_current_round()
        return current_round.current_turn_id if current_round else None

    @database_sync_to_async
    def get_called_numbers(self):
        room = Room.objects.get(code=self.room_code)
        current_round = room.get_current_round()
        return current_round.called_numbers if current_round else []

    @database_sync_to_async
    def add_called_number_atomic(self, number, player_id):
        with transaction.atomic():
            room: Room = Room.objects.select_for_update().get(code=self.room_code)
            current_round: GameRound = room.get_current_round()
            if not current_round:
                return False, "No active round"
            

            if number in current_round.called_numbers:
                return False, "Number already called"
            current_round = GameRound.objects.select_for_update().get(id=current_round.id)
            player = RoundPlayer.objects.select_for_update().get(id=player_id)
            
            current_round.called_numbers.append(number)
            current_round.save(update_fields=["called_numbers"])

            CalledNumberHistory.objects.create(
                game_round=current_round,
                number=number,
                called_by=player
            )
            return True, None

    @database_sync_to_async
    def check_winners(self, calling_player_id):
        room = Room.objects.get(code=self.room_code)
        current_round = room.get_current_round()
        calling_player = RoundPlayer.objects.get(id=calling_player_id)
        
        winners = determine_winners(current_round, calling_player)
        
        return [{
            'id': w.id,
            'member_id': w.room_member.id,
            'name':  w.display_name,
            'completed_lines': w.completed_lines,
        } for w in winners]

    @database_sync_to_async
    def set_next_turn(self):
        room = Room.objects.get(code=self.room_code)
        current_round: GameRound = room.get_current_round()
        
        next_player: RoundPlayer = current_round.get_next_turn_player()
        if next_player:
            current_round.current_turn = next_player
            current_round.turn_deadline = timezone.now() + timedelta(seconds=room.settings_turn_duration)
            current_round.save()
            return {
                'id': next_player.id,
                'member_id': next_player.room_member.id,
                'name': next_player.display_name,
                'is_bot_controlled': next_player.is_bot_controlled,
            }
        return None

    @database_sync_to_async
    def get_available_numbers(self, current_round: GameRound):
        return current_round.get_available_numbers()

    @database_sync_to_async
    def end_game(self, winner_ids:list):
        room = Room.objects.get(code=self.room_code)
        room.get_current_round().end_game(winner_ids)

    @database_sync_to_async
    def update_room_settings(self, settings):
        room = Room.objects.get(code=self.room_code)
        
        if 'setup_duration' in settings:
            room.settings_setup_duration = max(15, min(120, int(settings['setup_duration'])))
        if 'turn_duration' in settings:
            room.settings_turn_duration = max(10, min(90, int(settings['turn_duration'])))
        if 'max_players' in settings:
            room.settings_max_players = max(2, min(15, int(settings['max_players'])))
        if 'grace_period' in settings:
            room.settings_grace_period = max(5, min(60, int(settings['grace_period'])))
        if 'show_score' in settings:
            room.settings_show_score = bool(settings['show_score'])
        if 'board_size' in settings:
            room.settings_board_size = max(5, min(10, int(settings['board_size'])))

        room.save()
        return {
            'setup_duration': room.settings_setup_duration,
            'turn_duration': room.settings_turn_duration,
            'max_players': room.settings_max_players,
            'grace_period': room.settings_grace_period,
            'show_score': room.settings_show_score,
            'board_size': room.settings_board_size,
        }

    @database_sync_to_async
    def kick_member(self, member_id):
        member = RoomMember.objects.filter(
            id=member_id, room__code=self.room_code, connection_status__in=RoomMember.PRESENT
        ).first()
        if not member or member.is_host or member.id == self.member_id:
            return None
        member.kick()
        DisconnectionManager.cancel_disconnection_timer(self.room_code, member.id)
        DisconnectionManager.clear_vote_kick(self.room_code, member.id)
        return {'name': member.display_name}

    @database_sync_to_async
    def create_new_round(self):
        room = Room.objects.get(code=self.room_code)
        board_size = room.settings_board_size
        # Check and create in one synchronous step, so only one request wins
        current_round = room.get_current_round()
        if current_round and current_round.status != 'finished':
            return None
        new_round = GameRound.create_new_round(room)


        members = list(room.get_active_members())
        random.shuffle(members)
        for order, member in enumerate(members, start=1):
            RoundPlayer.objects.create(
                game_round=new_round,
                room_member=member,
                board=RoundPlayer.generate_board(board_size),  # Pass size
                turn_order=order
            )
        
        return {'round_number': new_round.round_number}

    @database_sync_to_async
    def deactivate_room(self):
        try:
            room = Room.objects.get(code=self.room_code)
            room.is_active = False
            room.save(update_fields=['is_active'])
        except:
            pass
