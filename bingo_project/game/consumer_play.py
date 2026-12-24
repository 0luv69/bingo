"""Board setup, turns and winning."""
import json
import random
import asyncio
from django.utils import timezone
from datetime import timedelta
from .utils import validate_board
from .realtime_state import TURN_LOCKS, DisconnectionManager


class PlayMixin:
    async def start_turn_timer(self, duration, current_member_id, is_bot_call = False):
        """Start a timer that auto-picks a number when turn expires."""
        
        async def on_turn_timeout():
            try:
                # Wait for turn duration
                await asyncio.sleep(duration)
                await self.handle_turn_timeout(current_member_id, is_bot_call)
            except asyncio.CancelledError:
                pass  # Timer was cancelled (player made a move)
        
        task = asyncio.create_task(on_turn_timeout())
        DisconnectionManager.set_turn_timer(self.room_code, task)

    async def handle_turn_timeout(self, expected_member_id, is_bot_call = False):
        async with TURN_LOCKS[self.room_code]:
            await self._turn_timeout(expected_member_id, is_bot_call)

    async def _turn_timeout(self, expected_member_id, is_bot_call):
        """Handle when a player's turn times out - auto-pick a number."""
        room = await self.get_room()
        current_round = await self.get_current_round()
        max_number = room.settings_board_size ** 2

        if not current_round or current_round.status != 'playing':
            await self.send_error('Game not in progress')
            return  
        
        current_turn_id = await self.get_current_turn_id()
        round_player = await self.get_round_player(expected_member_id)
        if not round_player or current_turn_id != round_player.id:
            return
        
        # Auto-pick a number
        available_numbers = await self.get_available_numbers(current_round)
        if not available_numbers: print("No available numbers to auto-pick") ; return
        number = random.choice(available_numbers)

        if not isinstance(number, int) or number < 1 or number > max_number:
            await self.send_error('Invalid number')
            return
        
        # Call the number
        success, error = await self.add_called_number_atomic(number, round_player.id)
        if not success:
            # If failed, send error but what do after error no idea yer still in palnning
            print("Auto-pick failed to call number:", number)
            await self.send_error(error or 'Failed to call number')
            return
        
        winners = await self.check_winners(round_player.id)

        next_player_data = await self.set_next_turn()
        is_auto_pick = True

        # Get updated data
        round_players = await self.get_round_players_data()
        called_numbers = await self.get_called_numbers()

        show_score = room.settings_show_score

        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'number_called',
                'number':  number,
                'is_auto_pick': is_auto_pick,
                'is_bot_called': is_bot_call,
                'called_numbers': called_numbers,
                'next_turn': next_player_data,
                'duration': room.settings_turn_duration,
                # 'deadline': (timezone.now() + timedelta(seconds=room.settings_turn_duration)).isoformat(),
                'round_players': round_players,
                'show_score': show_score,
            }
        )

        # Handle winners
        if winners:
            await self.handle_game_won(winners)
        else:
            # Start timer for next player
            if next_player_data.get('is_bot_controlled'):
                # If next player is bot controlled, set a short delay
                delay = random.uniform(2, 4)
                await self.start_turn_timer(delay, next_player_data['member_id'], is_bot_call=True)
            else:
                await self.start_turn_timer(room.settings_turn_duration, next_player_data['member_id'])

    async def handle_start_game(self, data):
        """Host starts the game."""
        member = await self.get_member()
        if not member or not (member.is_host or member.is_co_host):
            await self.send_error('Only host can start the game')
            return
        
        room = await self.get_room()
        current_round = await self.get_current_round()
        
        if not current_round or current_round.status != 'waiting':
            await self.send_error('Cannot start game now')
            return
        
        players_count = await self.get_round_players_count(only_connected=True)
        if players_count < 2:
            await self.send_error('Need at least 2 players')
            return
        
        # Start setup phase
        setup_duration = room.settings_setup_duration
        await self.start_setup_phase(setup_duration)

        # Start backend setup timer to auto-transition to playing phase
        await self.start_setup_timer(setup_duration)
        
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'game_starting',
                'status': 'setup',
                'duration': setup_duration,
                'deadline': (timezone.now() + timedelta(seconds=setup_duration)).isoformat(),
                'message': f'Arrange your board!  You have {setup_duration} seconds.',
                'round_players': await self.get_round_players_data(),
            }
        )

    async def start_setup_timer(self, duration):
        """Start backend setup timer and auto-ready when expired."""
        async def on_setup_timeout():
            try:
                await asyncio.sleep(duration)
                await self.handle_setup_timeout()
            except asyncio.CancelledError:
                pass

        task = asyncio.create_task(on_setup_timeout())
        DisconnectionManager.set_setup_timer(self.room_code, task)

    async def handle_setup_timeout(self):
        """Auto-ready all players and start game when setup time expires."""
        current_round = await self.get_current_round()
        if not current_round or current_round.status != 'setup':
            return

        await self.mark_all_players_ready()
        round_players = await self.get_round_players_data()




        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'player_ready_update',
                'member_id': None,
                'member_name': 'System',
                'ready_count': len(round_players),
                'total_count': len(round_players),
                'round_players': round_players,
            }
        )

        await self.transition_to_playing()

    async def handle_player_ready(self, data):
        """Player marks themselves as ready."""
        member = await self.get_member()
        current_round = await self.get_current_round()
        
        if not member or not current_round:
            return
        
        if current_round.status != 'setup':
            await self.send_error('Not in setup phase')
            return
        
        # Mark player ready
        round_player = await self.get_round_player(member.id)
        if not round_player:
            await self.send_error('Player not found in round')
            return
        
        await self.mark_player_ready(round_player.id)
        
        # Get updated data
        round_players = await self.get_round_players_data()
        ready_count = sum(1 for p in round_players if p['is_ready'])
        total_count = len(round_players)
        
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'player_ready_update',
                'member_id': member.id,
                'member_name': member.display_name,
                'ready_count':  ready_count,
                'total_count': total_count,
                'round_players': round_players,
            }
        )
        
        # Check if all ready
        if ready_count == total_count:
            await self.transition_to_playing()

    async def handle_update_board(self, data):
        """Player updates their board arrangement."""
        member = await self.get_member()
        room = await self.get_room()
        board_size = room.settings_board_size
        current_round = await self.get_current_round()
        
        if not member or not current_round: 
            return
        
        if current_round.status != 'setup':
            await self.send_error('Cannot update board now')
            return
        
        new_board = data.get('board')
        if not new_board or not validate_board(new_board, board_size):
            await self.send_error(f'Invalid board (expected {board_size}x{board_size})')
            return
        
        round_player = await self.get_round_player(member.id)
        if not round_player or round_player.is_ready:
            await self.send_error('Cannot update board')
            return
        
        await self.save_player_board(round_player.id, new_board)
        
        await self.send(text_data=json.dumps({
            'type': 'board_updated',
            'success': True
        }))

    async def handle_call_number(self, data):
        async with TURN_LOCKS[self.room_code]:
            await self._call_number(data)

    async def _call_number(self, data):
        """Player calls a number."""
        member = await self.get_member() 
        current_round = await self.get_current_round()
        room = await self.get_room()
        max_number = room.settings_board_size ** 2
        
        if not member or not current_round:
            return
        
        if current_round.status != 'playing':
            await self.send_error('Game not in progress')
            return

        number = data.get('number')
        if not isinstance(number, int) or number < 1 or number > max_number:
            await self.send_error(f'Invalid number (must be 1-{max_number})')
            return
        
        round_player = await self.get_round_player(member.id)
        if not round_player: 
            return
        
        # Check turn
        current_turn_id = await self.get_current_turn_id()
        if current_turn_id != round_player.id:
            await self.send_error('Not your turn')
            return
        
        # Check if number already called
        called_numbers = await self.get_called_numbers()
        if number in called_numbers:
            await self.send_error('Number already called')
            return
        
        # Cancel the turn timer since player made a move
        DisconnectionManager.cancel_turn_timer(self.room_code)

        # Call the number
        success, error = await self.add_called_number_atomic(number, round_player.id)
        if not success:
            # If failed, send error but what do after error no idea yer still in palnning
            print("Auto-pick failed to call number:", number)
            await self.send_error(error or 'Failed to call number')
            return
        
        # Check for winners
        winners = await self.check_winners(round_player.id)
        
        # Get next turn
        next_player_data = await self.set_next_turn()
        is_auto_pick = False
        
        # Get updated data
        round_players = await self.get_round_players_data()
        called_numbers = await self.get_called_numbers()

        show_score = room.settings_show_score
        
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'number_called',
                'number':  number,
                'is_auto_pick': is_auto_pick,
                'called_numbers': called_numbers,
                'next_turn': next_player_data,
                'duration': room.settings_turn_duration,
                #'deadline': (timezone.now() + timedelta(seconds=room.settings_turn_duration)).isoformat(),
                'round_players': round_players,
                'show_score': show_score,
            }
        )
        # Handle winners
        if winners:
            DisconnectionManager.cancel_turn_timer(self.room_code)
            await self.handle_game_won(winners)
        else:
            # Start timer for next player
            if next_player_data.get('is_bot_controlled'):
                # If next player is bot controlled, set a short delay
                delay = random.uniform(2, 4)
                await self.start_turn_timer(delay, next_player_data['member_id'], is_bot_call=True)
            else:
                await self.start_turn_timer(room.settings_turn_duration, next_player_data['member_id'])
            ...

    async def handle_game_won(self, winners):
        """Handle game won."""
        await self.end_game([w['id'] for w in winners])
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'game_won',
                'winners': winners,
                'is_tie': len(winners) > 1,
                'round_players': await self.get_round_players_data(),
            }
        )

    async def transition_to_playing(self):
        """Transition from setup to playing phase."""
        room = await self.get_room()
        first_player = await self.start_playing_phase()

        show_score = room.settings_show_score

        if not first_player:
            # No players to start with -> keep state safe
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'error',
                    'message': 'Cannot start playing: no players available in this round.',
                }
            )
            return
        
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'game_started',
                'current_turn': first_player,
                'duration': room.settings_turn_duration,
                'round_players': await self.get_round_players_data(),
                'show_score': show_score,
            }
        )
        # Start turn timer for first player
        await self.start_turn_timer(room.settings_turn_duration, first_player['member_id'])
