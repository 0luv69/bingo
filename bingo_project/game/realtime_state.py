"""Timers, locks and open sockets. In memory, so run one server process."""
import asyncio
from collections import defaultdict

from django.utils import timezone

VOTE_GRACE_ADDITIONAL_SECONDS = 5
BOT_TAKEOVER_DELAY = 4 


# One lock per room, so only one number can be called per turn.
# Works within a single server process, like the timers below.
TURN_LOCKS = defaultdict(asyncio.Lock)
# Open sockets per member id, so closing one of two tabs changes nothing
CONNECTIONS = defaultdict(set)
# Used to spot members left over from before a server restart
STARTED_AT = timezone.now()


def cancel_task(task):
    """Cancel a timer, unless it is the one running this code."""
    if not task:
        return
    try:
        current = asyncio.current_task()
    except RuntimeError:
        current = None
    if task is not current:
        task.cancel()


def is_live(task):
    return bool(task) and not task.done()

 
class DisconnectionManager:
    """
    Manages disconnection timers and vote kicks across all rooms.
    Uses class-level storage to persist across consumer instances.
    """

    # {room_code: {member_id: asyncio.Task}}
    disconnection_timers = {}
    
    # {room_code: {target_member_id: {'votes': {'kick': set(), 'keep': set()}, 'target_name': str}}}
    vote_kicks = {}

    #  Turn timers {room_code: asyncio.Task}
    turn_timers = {}

    # Setup timers {room_code: asyncio.Task}
    setup_timers = {}


    @classmethod
    def get_disconnection_timer(cls, room_code, member_id):
        return cls.disconnection_timers.get(room_code, {}).get(member_id)
    
    @classmethod
    def set_disconnection_timer(cls, room_code, member_id, task):
        if room_code not in cls.disconnection_timers:
            cls.disconnection_timers[room_code] = {}
        cls.disconnection_timers[room_code][member_id] = task
    
    @classmethod
    def cancel_disconnection_timer(cls, room_code, member_id):
        if room_code in cls.disconnection_timers:
            task = cls.disconnection_timers.get(room_code, {}).get(member_id)
            if task:
                cancel_task(task)
                del cls.disconnection_timers[room_code][member_id]
                if not cls.disconnection_timers[room_code]:
                    # Clean up room entry if empty
                    del cls.disconnection_timers[room_code]
                return True
        return False
       
    @classmethod
    def get_vote_kick(cls, room_code, member_id):
        return cls.vote_kicks.get(room_code, {}).get(member_id)
    
    @classmethod
    def start_vote_kick(cls, room_code, member_id, target_name, task):
        if room_code not in cls.vote_kicks:
            # Initialize room entry, if not present
            cls.vote_kicks[room_code] = {}

        cls.vote_kicks[room_code][member_id] = {
            'votes': {'kick': set(), 'keep': set()},
            'target_name': target_name,
            'task': task
        }

    @classmethod
    def add_vote(cls, room_code, member_id, voter_id, vote):
        """Add a vote. Returns True if vote was added."""
        vote_data = cls.get_vote_kick(room_code, member_id)
        if not vote_data:
            return False, 'No active vote kick for this member.'
        
        # Prevent voting more than once
        if voter_id in vote_data['votes']['kick'] or voter_id in vote_data['votes']['keep']:
            return False, "Can't vote more than once."
        # Remove previous vote from this voter
        vote_data['votes']['keep'].discard(voter_id)
        
        # Add new vote
        vote_data['votes'][vote].add(voter_id)
        return True, 'Vote added.'
    
    @classmethod
    def get_vote_counts(cls, room_code, member_id):
        vote_data = cls.get_vote_kick(room_code, member_id)
        if not vote_data:
            return {'kick': 0, 'keep': 0}
        return {
            'kick': len(vote_data['votes']['kick']),
            'keep': len(vote_data['votes']['keep'])
        }
        
    @classmethod
    def clear_vote_kick(cls, room_code, member_id):
        if room_code in cls.vote_kicks and member_id in cls.vote_kicks[room_code]:
            task = cls.vote_kicks[room_code][member_id].get('task')
            try:
                if task:
                    cancel_task(task)
            finally:
                del cls.vote_kicks[room_code][member_id]
                if not cls.vote_kicks[room_code]:
                    # Clean up room entry if empty
                    del cls.vote_kicks[room_code]
            return True
        return False


    @classmethod
    def get_setup_timer(cls, room_code):
        """Get the current setup timer for a room."""
        return cls.setup_timers.get(room_code)

    @classmethod
    def set_setup_timer(cls, room_code, task):
        cls.cancel_setup_timer(room_code)
        cls.setup_timers[room_code] = task

    @classmethod
    def cancel_setup_timer(cls, room_code):
        task = cls.setup_timers.pop(room_code, None)
        if task:
            cancel_task(task)
            return True
        return False



    @classmethod
    def get_turn_timer(cls, room_code):
        """Get the current turn timer for a room."""
        return cls.turn_timers.get(room_code)
    
    @classmethod
    def set_turn_timer(cls, room_code, task):
        """Set a turn timer for a room."""
        # Cancel existing timer first
        cls.cancel_turn_timer(room_code)
        cls.turn_timers[room_code] = task
    
    @classmethod
    def cancel_turn_timer(cls, room_code):
        """Cancel the turn timer for a room."""
        task = cls.turn_timers.pop(room_code, None)
        if task:
            cancel_task(task)
            return True
        return False

    @classmethod
    def cleanup_room(cls, room_code):
        """Call when room is deleted/deactivated"""
        # Cancel all timers for this room
        for member_id, task in cls.disconnection_timers.pop(room_code, {}).items():
            cancel_task(task)
        cls.cancel_setup_timer(room_code)
        cls.cancel_turn_timer(room_code)
        cls.vote_kicks.pop(room_code, None)
        lock = TURN_LOCKS.get(room_code)
        if lock and not lock.locked():
            del TURN_LOCKS[room_code]
