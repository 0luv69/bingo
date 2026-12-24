"""Disconnects, votes, kicks, leaving, settings and new rounds."""
import json
import random
import asyncio
from django.utils import timezone
from datetime import timedelta
from .models import GameRound
from .realtime_state import VOTE_GRACE_ADDITIONAL_SECONDS, DisconnectionManager


class LobbyMixin:
    async def start_disconnection_timer(self, member_id, grace_period):
        """Start grace period timer for a disconnected member."""
        # Cancel existing timer if any
        DisconnectionManager.cancel_disconnection_timer(self.room_code, member_id)

        async def on_grace_period_expired():
            try:
                await asyncio.sleep(grace_period)
                await self.handle_grace_period_expired(member_id)
            except asyncio.CancelledError:
                pass  # Timer was cancelled (player reconnected)

        task = asyncio.create_task(on_grace_period_expired())
        DisconnectionManager.set_disconnection_timer(self.room_code, member_id, task)

    async def handle_grace_period_expired(self, member_id):
        """Handle when grace period expires for a disconnected player."""

        # Verify member is still disconnected
        member = await self.get_member_by_id(member_id)
        if not member or member.connection_status != 'disconnected':
            return
        
        current_round: GameRound = await self.get_current_round()
        
        if current_round and current_round.status == 'playing':
            # GAME PHASE: Enable bot control
            await self.enable_bot_control(member_id)
            
            show_score = current_round.room.settings_show_score
            
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'player_bot_controlled',
                    'member_id': member_id,
                    'member_name': member.display_name,
                    'message': f'{member.display_name} is now controlled by bot',
                    'show_score': show_score,
                    'round_players': await self.get_round_players_data(),
                }
            )
            
            # If it's this player's turn, schedule bot play
            round_player = await self.get_round_player(member_id)
            current_turn_id = await self.get_current_turn_id()

            if round_player and current_turn_id == round_player.id:
                # Cancel the turn timer since player made a move
                DisconnectionManager.cancel_turn_timer(self.room_code)

                # if its this player's turn, schedule bot to pick a number
                delay = random.uniform(1, 3)
                await self.start_turn_timer(delay, member_id, is_bot_call=True)

        elif current_round and current_round.status == 'setup':
            # SETUP PHASE: Do nothing - setup timer will auto-ready everyone when it ends
            pass
        else:
            # LOBBY or SETUP PHASE: Start vote kick
            await self.initiate_vote_kick(member_id)

    async def enable_bot_control(self, member_id):
        """Enable bot control for a player."""
        await self.set_player_bot_controlled(member_id, True)

    async def disable_bot_control(self, member_id):
        """Disable bot control for a player."""
        await self.set_player_bot_controlled(member_id, False)

    async def initiate_vote_kick(self, member_id):
        """Start a vote kick for a disconnected player."""
        member = await self.get_member_by_id(member_id)
        if not member:
            return
        
        total_voters = await self.get_connected_voters_count(member_id)
        
        # If no voters (everyone else disconnected), auto-keep
        if total_voters == 0:
            DisconnectionManager.clear_vote_kick(self.room_code, member_id)
            return
        
        # create task for vote duration
        async def vote_kick_timer(target_member_id):
            try:
                grace_period = await self.get_grace_period()
                await asyncio.sleep(grace_period + VOTE_GRACE_ADDITIONAL_SECONDS)  # Extra VOTE_GRACE_ADDITIONAL_SECONDS seconds for voting
                
                # Get final votes
                votes = DisconnectionManager.get_vote_counts(self.room_code, target_member_id)
                
                # Complete vote kick
                await self.complete_vote_kick(target_member_id, votes)
            except asyncio.CancelledError:
                pass  # Timer was cancelled (vote completed early)

        task = asyncio.create_task(vote_kick_timer(member_id))

        # Start vote tracking
        DisconnectionManager.start_vote_kick(self.room_code, member_id, member.display_name, task)

        # Broadcast vote kick started
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'vote_kick_started',
                'target_member_id': member_id,
                'target_member_name': member.display_name,
                'total_voters': total_voters,
                'total_time': await self.get_grace_period() + 5,
            }
        )

    async def handle_cast_vote(self, data):
        """Handle a player casting their vote."""
        target_member_id = data.get('target_member_id')
        vote = data.get('vote')

        if not target_member_id or vote not in ['kick', 'keep']: 
            await self.send_error('Invalid vote data')
            return
        
        member = await self.get_member()
        if not member:
            await self.send_error('Member not found')
            return
        
        # Can't vote on yourself
        if member.id == target_member_id:
            await self.send_error("Can't vote on yourself")
            return

        # Check if vote kick is active
        vote_data = DisconnectionManager.get_vote_kick(self.room_code, target_member_id)
        if not vote_data:
            await self.send_error('No active vote for this player')
            return
        
        # Add vote
        added_vote, message = DisconnectionManager.add_vote(self.room_code, target_member_id, member.id, vote )
        if not added_vote:
            await self.send_error(message)
            return
        
        # Get counts
        votes = DisconnectionManager.get_vote_counts(self.room_code, target_member_id)
        total_voters = await self.get_connected_voters_count(target_member_id)
        total_voted = votes['kick'] + votes['keep']
        target_name = vote_data['target_name']
        
        
        # Broadcast vote update
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'vote_updated',
                'target_member_id': target_member_id,
                'votes': votes,
                'target_name': target_name,
                'total_voters': total_voters,
                'total_voted': total_voted,
            }
        )

        # Check if voting is complete
        if total_voted >= total_voters:
            await self.complete_vote_kick(target_member_id, votes)

    async def complete_vote_kick(self, target_member_id, votes):
        """Complete the vote kick and take action."""
        vote_data = DisconnectionManager.get_vote_kick(self.room_code, target_member_id)
        if not vote_data:
            return

        target_name = vote_data['target_name']
        kick_count = votes['kick']
        keep_count = votes['keep']


        
        # Determine result (majority wins, tie = keep)
        if kick_count <= 0 and keep_count <= 0:
            result = 'zero'
        elif kick_count > keep_count:
            result = 'kick'
        elif kick_count == keep_count:
            result = 'tie'
        else:
            result = 'keep'

        if result == 'kick' or result == 'zero':
            # Remove the player
            new_cohost_name, new_cohost_id, should_cleanup  = await self.leave_room_db(target_member_id)

            if should_cleanup:
                DisconnectionManager.cleanup_room(self.room_code)

            # Notify others
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'player_voted_ended',
                    'kicked_member_id': target_member_id,
                    'kicked_name': target_name,
                    'new_cohost_name': new_cohost_name,
                    'new_cohost_id': new_cohost_id,
                    'round_players': await self.get_round_players_data(),
                }
            )

            # clear vote task
            DisconnectionManager.clear_vote_kick(self.room_code, target_member_id)

        elif result == 'keep' or result == 'tie':
            grace_period = await self.get_grace_period()

            member = await self.get_member_by_id(target_member_id)
            if not member:
                return
            
            # clear vote task
            DisconnectionManager.clear_vote_kick(self.room_code, target_member_id)
            
            # Notify others
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type':  'player_timerestarted',
                    'member_id': member.id,
                    'member_name': member.display_name,
                    'grace_period': grace_period,
                    'deadline': (timezone.now() + timedelta(seconds=grace_period)).isoformat(),
                    'round_players': await self.get_round_players_data(),
                }
            )
            # Restart grace period
            await self.start_disconnection_timer(target_member_id, grace_period)

    async def handle_update_settings(self, data):
        """Host updates room settings."""
        member = await self.get_member()
        if not member or (not member.is_host and not member.is_co_host):
            await self.send_error('Only host or co-host can change settings')
            return
        
        room = await self.get_room()
        current_round = await self.get_current_round()
        
        if current_round and current_round.status not in ['waiting', 'finished']: 
            await self.send_error('Cannot change settings during game')
            return
        
        settings = data.get('settings', {})
        setting_data = await self.update_room_settings(settings)
        
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'settings_updated',
                'settings': setting_data,
                'updated_by': member.display_name,
            }
        )

    async def handle_kick_player(self, data):
        """Host kicks a player."""
        member = await self.get_member()
        if not member or (not member.is_host and not member.is_co_host):
            await self.send_error('Only host can kick players')
            return
        
        current_round = await self.get_current_round()
        if current_round and current_round.status not in ['waiting', 'finished']:
            await self.send_error('Cannot kick during game')
            return
        
        kick_member_id = data.get('member_id')
        kicked_member = await self.kick_member(kick_member_id)
        
        if kicked_member:
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'player_kicked',
                    'kicked_member_id': kick_member_id,
                    'kicked_name': kicked_member['name'],
                    'round_players': await self.get_round_players_data(),
                }
            )

    async def handle_leave_room(self, data):
        """Handle player intentionally leaving."""
        member = await self.get_member()
        if not member:
            await self.send_error('Member not found')
            return
        
        gameround: GameRound = await self.get_current_round()
        if gameround and gameround.status == 'playing':
            await self.send_error('Cannot leave during active game')
            return
        
        member_name = member.display_name
        member_id = member.id
        was_host = member.is_host
        
        # Remove from room
        new_cohost_name, new_cohost_id, should_cleanup = await self.leave_room_db(member_id)
        
        if should_cleanup:
            DisconnectionManager.cleanup_room(self.room_code)
        
        # Send confirmation to leaving player
        await self.send(text_data=json.dumps({
            'type': 'leave_confirmed',
            'redirect_url': f'/room/{self.room_code}/leave/',
        }))
        
        # Notify others
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'player_left',
                'member_id': member_id,
                'member_name': member_name,
                'was_host': was_host,
                'new_cohost_name': new_cohost_name,
                'new_cohost_id': new_cohost_id,
                'round_players': await self.get_round_players_data(),
            }
        )

    async def handle_new_round(self, data):
        """Host starts a new round (after game finished)."""
        current_round: GameRound = await self.get_current_round()
        if not current_round:
            return
        if current_round.status == 'waiting':
            return  # someone else already started the new round
        if current_round.status != 'finished':
            await self.send_error('Current round not finished')
            return

        # Read these before the new round exists
        bot_players = await self.get_bot_players()
        grace_time = current_round.room.settings_grace_period

        # Create new round
        new_round = await self.create_new_round()
        if not new_round:
            return  # a request that arrived at the same time made it first

        for bot in bot_players:
            await self.start_disconnection_timer(bot['member_id'], grace_time)

        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'new_round_created',
                'round_number': new_round['round_number'],
                'message': 'New round started!  Returning to lobby.',
            }
        )

    async def check_and_cleanup_empty_room(self):
        """Check if room is empty and cleanup if needed"""
        room = await self.get_room()
        if not room:
            return
        
        active_count = room.get_available_members_count()
        if active_count == 0:
            await self.deactivate_room()
            DisconnectionManager.cleanup_room(self.room_code)
