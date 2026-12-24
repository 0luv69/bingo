"""Joining a room, shared by the home page form and the direct link."""
from .models import RoomMember
from .utils import get_or_create_round_player, get_room_member


def join_room(room, name, user, session_key):
    """Returns (member, None) on success or (None, reason)."""
    member = get_room_member(room, user, session_key)
    can_join, reason = room.can_join(member)
    if not can_join:
        return None, reason

    taken = room.members.exclude(connection_status='banned').filter(display_name__iexact=name)
    if member:
        taken = taken.exclude(id=member.id)
    if taken.exists():
        return None, f'"{name}" Name already taken in room "{room.code}". Choose another.'

    if member:
        member.display_name = name
        if member.connection_status not in RoomMember.PRESENT:
            member.connection_status = 'connected'
            member.role = 'player'
        member.save()
    else:
        member = RoomMember.objects.create(
            room=room, user=user, session_key=session_key, display_name=name, role='player'
        )

    current_round = room.get_current_round()
    if current_round and current_round.status == 'waiting':
        get_or_create_round_player(current_round, member)
    room.ensure_host()
    return member, None
