# BingoChamps handoff (21 December 2026)

Read this and `PLAN.md`. Phase 1 is done; start at phase 2.

## Project
Real-time multiplayer Bingo, not hosted yet. Owner wants it reliable, then hosted.
Stack: Django 6.1.4, Channels 4.3.2, Daphne, django-allauth (Google), django-tailwind standalone,
SQLite, InMemoryChannelLayer, vanilla JS. Python 3.12+.

## Layout
- `bingo_project/bingo_project/`: settings, urls, asgi
- `bingo_project/game/`: models, views, consumers, utils, routing, tests/
- `bingo_project/templates/`: base, login, game/{home,lobby,game,list-rooms,join_direct}
- `bingo_project/theme/`: Tailwind

## Run
`.env` next to `requirements.txt` (see `env.example`), then in `bingo_project/`:
`python manage.py migrate`, `test game`, `runserver`.

## Game rules
- N x N board, N from 5 to 10. Win with any N complete rows, columns or diagonals.
- The caller wins if among the winners; otherwise players can tie.
- Phases: waiting, setup, playing, finished. The server owns turns and timers.
- A player who disconnects during play is replaced by a bot until they return.
- Guests are identified by session, users by account.

## Open bugs
Reproduced:
1. Two tabs can call two numbers in one turn. A per-room `asyncio.Lock` around manual and timeout calls fixed it on a test copy.
2. Players who left join the next round and get turns.
3. Host then co-host leaving gives the remaining player no host rights.
4. Seat holders cannot rejoin a running game.
5. Repeated Play Again creates several rounds.
6. Closing one of two tabs marks the player disconnected.
7. Direct join with an empty name crashes (wrong template path).
8. `room_type` accepts any value.

Found by reading:
9. Names are unescaped in `innerHTML` and `onclick`.
10. Line counts are sent to everyone even when scores are hidden.
11. Saving settings can turn `show_score` off.
12. Boards over 5x5 show one progress circle too many.
13. Direct joins get `turn_order` 0.
14. Other players' line counts are stale when the caller wins.
15. A restart loses timers and freezes games.
16. A disconnected lobby player can be stuck with no voters.
17. Player stats are never recorded.
18. Raw exception text is sent to clients.

Phase 2 covers 1, 9, 10, 18. Phase 3 covers 2-8 and 11-17.

## Also needed
- The owner has `toast.js` and toast CSS that are not in the project yet. Ask for both before phase 4.
- Google login is configured in the database (SocialApp), so a new server database needs it added in admin.

## Working rules
- One phase at a time. Deliver changed files as a zip with the same paths, plus `CHANGES.md`
  (replace, delete, commands) and an updated `HANDOFF.md` and `PLAN.md`.
- Add a test for each bug fixed.
