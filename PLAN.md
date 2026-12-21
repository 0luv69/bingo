# BingoChamps update plan (21 December 2026)

No full rewrite. Keep Django, Channels and the game rules; rebuild the homepage and lobby; split `consumers.py`.

## Phases
| # | Work | Done when | Status |
|---|---|---|---|
| 1 | Django 6.1.4, requirements, `.env`, migration, cleanup, first tests, login crash | Check and tests pass | Done |
| 2 | Turn lock, safe names, server-side score hiding, secret key, generic errors | Two tabs give one call; script names show as text | Next |
| 3 | Member status, join service, kicks, host handover, rejoin, Play Again, two tabs, timer recovery, split consumers | Each bug has a passing test | |
| 4 | Alpine.js 3.17.5 (self-hosted), one socket.js, your toast, split templates | Lobby and game work on phone and desktop | |
| 5 | New homepage, reconnect banner, turn countdown, large boards | Owner approves screens | |
| 6 | Room settings and watch mode | Server enforces every setting | |
| 7 | Hosting: static files, HTTPS, backups, social login, email if needed | Two phones finish a game live | |
| Later | Leaderboard, profile, computer opponent, pre-pick, sounds | | |

Host with one server process: timers live in memory.

## Alpine
Used for screens, modals, settings and lists; a plain `socket.js` feeds an Alpine store. No React or htmx.
Show names with `x-text`, never `x-html`, and never inside `x-data` or `@click` text built by Django.

## Member rules
- `connection_status` is the only source of truth; remove `is_active`.
- Kicks 1 and 2: player can return, name stays reserved. Kick 3, "Final kick": banned, name freed.
- Vote kick acts like leaving and does not count.
- A player with a seat can rejoin a full or running game.
- Anyone can start a new round by default; Start Game stays host/co-host.
- Delete the unused HTTP kick, settings and status endpoints.

## Room settings
| Setting | Default |
|---|---|
| Board size | 5x5 |
| Max players (limit by board 5/6/7/8+: 8/10/12/15) | 8 |
| Setup, turn, grace time | 60 s, 20 s, 15 s |
| Show scores | Off |
| Who can start a new round | Anyone |
| Rejoin during a game | On |
| New players during a game | Watch (or Wait) |

## New players during a running game
- The host chooses **Watch** or **Wait**.
- Either way they join the room at once and play in the next round automatically.
- Watch: called numbers, whose turn, players, and scores if shown. Never anyone's board. No calling or voting.
- Wait: a waiting screen with the players and the number of calls so far, not a blank spinner.
- Waiting and watching players count toward max players.

## Homepage
Same style as inner pages; one name field; Create room or Join with code and QR; "Return to your game";
short public room rows without player lists or usernames; correct rules text; name limit 20 everywhere.

## Toast
One copy in `base.html` using the owner's `toast.js` and CSS. Needs: `*_light` type mapping, title support,
merging of repeats with at most three queued, and the missing CSS variables (`--toast-*`, `--shadow-dropdown`).
