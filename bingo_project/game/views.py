from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.utils import timezone
from .models import Room, RoomMember, GameRound, RoundPlayer
from .utils import get_room_member, get_or_create_round_player
from .services import join_room
from django.contrib.auth import login
from allauth.socialaccount.models import SocialLogin, SocialAccount
from django.contrib.auth import get_user_model
from django.db import models
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
from django.db.models import Count, Q

User = get_user_model()
LENGTH_NAME = 30




def home_view(request):
    """
    Landing page - Create or Join a room.
    """
    active_rooms = Room.objects.filter(
        is_active=True
    , visibility_type='public'
    ).annotate(
        player_count=Count('members', filter=Q(members__connection_status='connected'))
    ).filter(player_count__gt=0).order_by('-created_at')[:5]  # Show latest 5 rooms


    
    context = {
        'active_rooms': active_rooms,
    }
    return render(request,'game/home.html', context)

def logout_view(request):
    """
    Logout view.Clears session and redirects to home.
    """
    # Clear session
    request.session.flush()
    messages.warning(request, 'You have been logged out.')
    return redirect('home')

def login_view(request):
    """
    Login page view.
    If user is already authenticated, redirect to home.
    """
    if request.user.is_authenticated:
        return redirect('home')
    
    # Get the 'next' parameter for redirect after login
    next_url = request.GET.get('next', '/')
    
    return render(request, 'login.html', {
        'next':  next_url,
    })

def list_rooms(request):
    """
    List active public rooms with filtering, sorting, and pagination.
    """
    
    # Base queryset
    rooms = Room.objects.filter(
        is_active=True,
        visibility_type='public'
    ).annotate(
        player_count=Count('members', filter=Q(members__connection_status='connected'))
    ).filter(
        player_count__gt=0   # ✅ Exclude empty rooms
    )

    # ═══════════════════════════════════════════════════════════════
    # SEARCH
    # ═══════════════════════════════════════════════════════════════
    search_query = request.GET.get('search', '').strip()
    if search_query:
        rooms = rooms.filter(
            Q(code__icontains=search_query) |
            Q(members__display_name__icontains=search_query, members__role='host', members__connection_status='connected')
        ).distinct()
    
    print("Rooms count after search filter:", rooms.count())
    # ═══════════════════════════════════════════════════════════════
    # FILTERS
    # ═══════════════════════════════════════════════════════════════
    
    # Filter: Has available space
    has_space = request.GET.get('has_space', '')
    if has_space == 'true':
        rooms = rooms.filter(player_count__lt=models.F('settings_max_players'))
    
    # Filter: Board size
    board_size = request.GET.get('board_size', '')
    if board_size and board_size.isdigit():
        rooms = rooms.filter(settings_board_size=int(board_size))
    
    # Filter: Minimum players (room has activity)
    min_players = request.GET.get('min_players', '')
    if min_players and min_players.isdigit():
        rooms = rooms.filter(player_count__gte=int(min_players))
    
    # Filter: Maximum players (not too crowded)
    max_players = request.GET.get('max_players', '')
    if max_players and max_players.isdigit():
        rooms = rooms.filter(player_count__lte=int(max_players))
    
    # Filter: Game status (waiting, playing, etc.)
    status = request.GET.get('status', '')
    if status:
        # This requires a subquery or annotation for current round status
        rooms = rooms.filter(rounds__status=status).distinct()
    
    # ═══════════════════════════════════════════════════════════════
    # SORTING
    # ═══════════════════════════════════════════════════════════════
    sort_by = request.GET.get('sort', 'newest')
    
    sort_options = {
        'newest': '-created_at',
        'oldest': 'created_at',
        'most_players': '-player_count',
        'least_players': 'player_count',
        'board_size_asc': 'settings_board_size',
        'board_size_desc': '-settings_board_size',
    }
    
    order_field = sort_options.get(sort_by, '-created_at')
    rooms = rooms.order_by(order_field)
    
    # ═══════════════════════════════════════════════════════════════
    # PAGINATION
    # ═══════════════════════════════════════════════════════════════
    total_count = rooms.count()
    per_page = int(request.GET.get('per_page', 12))
    per_page = min(max(per_page, 6), 30)  # Clamp between 6 and 30
    
    paginator = Paginator(rooms, per_page)
    page = request.GET.get('page', 1)
    
    try:
        active_rooms = paginator.page(page)
    except PageNotAnInteger:
        active_rooms = paginator.page(1)
    except EmptyPage:
        active_rooms = paginator.page(paginator.num_pages)


    # ═══════════════════════════════════════════════════════════════
    # AUTO-REFRESH SETTING
    # ═══════════════════════════════════════════════════════════════
    per_refresh = request.GET.get('per_refresh', '15')  # Default: off (0)
    try:
        per_refresh = int(per_refresh)
        if per_refresh != 0:
            per_refresh = min(max(per_refresh, 5), 120)
    except (ValueError, TypeError):
        per_refresh = 0  # Default to 0 seconds if invalid
    
    # ═══════════════════════════════════════════════════════════════
    # CONTEXT
    # ═══════════════════════════════════════════════════════════════
    
    # Build current filters dict for template
    current_filters = {
        'search': search_query,
        'has_space': has_space,
        'board_size': board_size,
        'min_players': min_players,
        'max_players': max_players,
        'status': status,
        'sort': sort_by,
        'per_page': per_page,
        'per_refresh': per_refresh,
    }
    
    # Check if any filters are active
    has_active_filters = any([
        search_query, has_space, board_size, min_players, max_players, status
    ])
    
    context = {
        'active_rooms': active_rooms,
        'total_count': total_count,
        'current_filters': current_filters,
        'has_active_filters': has_active_filters,
        'page_obj': active_rooms,  # For pagination template
        'paginator': paginator,
        
        # For filter dropdowns
        'board_size_choices': Room.BOARD_SIZE_CHOICES,
        'sort_options': [
            ('newest', 'Newest First'),
            ('oldest', 'Oldest First'),
            ('most_players', 'Most Players'),
            ('least_players', 'Least Players'),
            ('board_size_desc', 'Largest Board'),
            ('board_size_asc', 'Smallest Board'),
        ],
        'per_page_options': [6, 12, 18, 24, 30],
        'per_refresh_options': [
            (0, 'Off'),
            (10, '10s'),
            (15, '15s'),
            (30, '30s'),
            (45, '45s'),
            (60, '60s'),
        ],
    }
    
    return render(request, 'game/list-rooms.html', context)


# Phase 1: Basic room creation and joining
def create_room_view(request):
    """
    Create a new room and join as host.
    
    POST: Create room, create member as host, create first round, redirect to lobby
    """
    if request.method != 'POST':
        return redirect('home')
    
    player_name = request.POST.get('player_name', '').strip()
    room_type = request.POST.get('room_type', 'public').strip().lower()
    
    if room_type not in ('public', 'private'):
        room_type = 'public'

    if not player_name: 
        messages.error(request, 'Please enter your name.')
        return redirect('home')
    
    if len(player_name) > LENGTH_NAME:
        messages.error(request, f'Name must be {LENGTH_NAME} characters or less.')
        return redirect('home')
    
    # Ensure session exists
    if not request.session.session_key:
        request.session.create()
    
    # Create room
    room = Room.objects.create(code=Room.generate_room_code(), visibility_type=room_type)
    
    # Create room member as host
    user = request.user if request.user.is_authenticated else None
    member = RoomMember.objects.create(
        room=room,
        user=user,
        session_key=request.session.session_key if not user else None,
        display_name=player_name,
        role='host'
    )
    
    # Create first game round
    game_round = GameRound.create_new_round(room)

    # Create round player
    get_or_create_round_player(game_round, member)
    
    # Store in session
    request.session['current_room_code'] = room.code
    request.session['current_member_id'] = member.id
    
    messages.success(request, f'Room {room.code} created!  Share this code with friends.')
    return redirect('lobby', room_code=room.code)

def join_room_view(request):
    """
    Join an existing room.
    
    POST: Find room, create member, redirect to lobby
    """
    if request.method != 'POST':
        return redirect('home')
    
    player_name = request.POST.get('player_name', '').strip()
    room_code = request.POST.get('room_code', '').strip().upper()
    
    if not player_name:
        messages.error(request, 'Please enter your name.')
        return redirect('home')
    
    if len(player_name) > LENGTH_NAME:
        messages.error(request, f'Name must be {LENGTH_NAME} characters or less.')
        return redirect('home')
    
    if not room_code:
        messages.error(request, 'Please enter a room code.')
        return redirect('home')
      
    # Find room
    try:
        room: Room = Room.objects.get(code=room_code)
    except Room.DoesNotExist:
        messages.error(request, f'Room {room_code} not found.')
        return redirect('home')
    
    # Ensure session exists
    if not request.session.session_key:
        request.session.create()

    user = request.user if request.user.is_authenticated else None
    session_key = request.session.session_key if not user else None
    member, reason = join_room(room, player_name, user, session_key)
    if not member:
        messages.error(request, reason)
        return redirect('home')

    # Store in session
    request.session['current_room_code'] = room.code
    request.session['current_member_id'] = member.id

    messages.success(request, f'Joined room {room.code}!')
    return redirect('lobby', room_code=room.code)

def join_room_direct_view(request, room_code):
    """Direct join page via link/QR code."""
    room_code = room_code.upper()
    
    try:
        room = Room.objects.get(code=room_code)
    except Room.DoesNotExist:
        messages.error(request, f'Room {room_code} not found.')
        return redirect('home')
    
    user = request.user if request.user.is_authenticated else None
    session_key = None if user else request.session.session_key
    can_join, reason = room.can_join(get_room_member(room, user, session_key))
    page = {'room': room, 'can_join': can_join, 'reason': reason}

    if request.method != 'POST':
        return render(request, 'game/join_direct.html', page)

    if not can_join:
        messages.error(request, reason)
        return redirect('home')
    player_name = request.POST.get('player_name', '').strip()
    if not player_name:
        messages.error(request, 'Please enter your name.')
        return render(request, 'game/join_direct.html', page)
    if len(player_name) > LENGTH_NAME:
        messages.error(request, f'Name must be {LENGTH_NAME} characters or less.')
        return render(request, 'game/join_direct.html', page)

    if not request.session.session_key:
        request.session.create()
    session_key = None if user else request.session.session_key
    member, reason = join_room(room, player_name, user, session_key)
    if not member:
        messages.error(request, reason)
        return render(request, 'game/join_direct.html', page)

    request.session['current_room_code'] = room.code
    request.session['current_member_id'] = member.id
    messages.success(request, f'Joined room {room.code}!')
    return redirect('lobby', room_code=room.code)


# Phase 2: Lobby and Game views
def lobby_view(request, room_code):
    """
    Waiting room before game starts.
    Shows players, settings, share options.
    """
    try:
        room = Room.objects.get(code=room_code)
    except Room.DoesNotExist:
        messages.error(request, f'Room {room_code} not found.')
        return redirect('home')
    
    # Get current member
    member_id = request.session.get('current_member_id')
    current_member = RoomMember.objects.filter(id=member_id, room=room).first() if member_id else None

    if not current_member:
        messages.error(request, 'You are not in this room. Please join the room first.')
        return redirect('home')
    
    if current_member.connection_status == 'banned':
        messages.error(request, "You have been banned from this room. You can't rejoin.")
        return redirect('home')
    if current_member.connection_status not in RoomMember.PRESENT:
        messages.info(request, 'Join the room again to continue.')
        return redirect('join_room_direct', room_code=room.code)
    
    
    # Get current round
    current_round = room.get_current_round()
    
    # If game in progress, redirect to game
    if current_round and current_round.status in ['setup', 'playing']: 
        return redirect('game', room_code=room.code)
    
    # Get all active members
    members = room.get_active_members()
    
    # Get round players if round exists
    round_players = []
    current_round_player = None
    if current_round:
        round_players = current_round.players.select_related('room_member').all().filter(room_member__connection_status__in=['connected', 'disconnected'])
        current_round_player = current_round.players.filter(room_member=current_member).first()
    
    round_history = room.rounds.filter(status='finished').order_by('-round_number').prefetch_related('winners__room_member')

    context = {
        'room': room,
        'current_member': current_member,
        'current_round':  current_round,
        'current_round_player': current_round_player,
        'members':  members,
        'round_players': round_players,
        'is_host': current_member.is_host,
        'is_co_host': current_member.is_co_host,
        'share_url': request.build_absolute_uri(f'/join/{room.code}/'),
        'round_history': round_history,
    }
    
    return render(request, 'game/lobby.html', context)

def game_view(request, room_code):
    """
    Main game board page.
    Handles setup and playing phases.
    """
    room = get_object_or_404(Room, code=room_code)
    
    # Get current member
    member_id = request.session.get('current_member_id')
    current_member = RoomMember.objects.filter(id=member_id, room=room).first() if member_id else None

    if not current_member:
        messages.error(request, 'You are not in this room.')
        return redirect('home')

    if current_member.connection_status not in RoomMember.PRESENT:
        messages.error(request, 'You have been removed from this room. Please contact the host to rejoin.')
        return redirect('home')
    
    # Get current round
    current_round: GameRound = room.get_current_round()
    
    if not current_round or current_round.status == 'waiting':
        return redirect('lobby', room_code=room.code)
    
    # Get current player in round
    current_player = current_round.players.filter(room_member=current_member).first()
    
    if not current_player:
        messages.error(request, 'You are not in this game round.')
        return redirect('lobby', room_code=room.code)
    

    # Get all active members
    members = room.get_active_members()

    # Get round players if round exists
    round_players = []
    if current_round:
        round_players = current_round.players.select_related('room_member').all().filter(room_member__connection_status__in=['connected', 'disconnected'])

    
    # Determine if it's current player's turn
    is_my_turn = (current_round.current_turn_id == current_player.id) if current_round.current_turn else False
    

    round_history = room.rounds.filter(status='finished').order_by('-round_number').prefetch_related('winners__room_member')

    # Calculate remaining time
    remaining_seconds = 0
    if current_round.turn_deadline:
        delta = current_round.turn_deadline - timezone.now()
        remaining_seconds = max(0, int(delta.total_seconds()))

    context = {
        'room': room,
        'current_round': current_round,
        'current_member': current_member,
        'current_player': current_player,
        'members': members,
        'round_players': round_players,
        'is_my_turn': is_my_turn,
        'is_host': current_member.is_host,
        'called_numbers': current_round.called_numbers,
        'remaining_seconds': remaining_seconds,
        'round_history': round_history,
        'show_login':  False,
        # Add these for dynamic board
        'board_size_range': range(6, room.settings_board_size + 1),  # Circles after B-I-N-G-O
        'show_score': room.settings_show_score,
    }
    
    return render(request, 'game/game.html', context)


def leave_room_view(request, room_code):
    """
    Leave the current room.
    Handles host transfer if needed.
    """
    messages.info(request, 'You left the room. check 1231213')
    return redirect('home')
