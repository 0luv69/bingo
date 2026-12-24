# Phase 1: foundation

## Apply

1. Back up your project folder, including `db.sqlite3`.
2. Copy the files from this zip over your project, keeping the folder paths.
3. Delete the files listed below. PowerShell, from the `Bingo` folder:

```powershell
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue test.py, bingo_project\requirements.txt, bingo_project\game\consumers_old.py, bingo_project\game\tests.py, bingo_project\game\adapters.py, bingo_project\game\commit.txt, bingo_project\static\js\disconnection_handler.js, bingo_project\templates\game\test.html, bingo_project\templates\merge_account.html, bingo_project\templates\other
```

4. Create `.env` in the `Bingo` folder from `env.example`. If you already have one, add the `DJANGO_` lines.
   Keep `DJANGO_DEBUG=True` on your computer, or the app will refuse to start without a secret key.
5. With Python 3.12 or newer, in a new virtual environment:

```
pip install -r requirements.txt
cd bingo_project
python manage.py migrate
python manage.py test game
python manage.py runserver
```

## Changed

- `requirements.txt`: one file, Django 6.1.4
- `bingo_project/bingo_project/settings.py`: secrets and hosts from `.env`, new allauth settings, `STATIC_ROOT`
- `env.example`, `.gitignore`
- `bingo_project/templates/login.html`: no longer crashes when Google login is not set up

## Added

- `bingo_project/game/migrations/0011_profile.py`
- `bingo_project/game/tests/` (11 tests)

## Good to know

- Game behavior is unchanged. The cheating and stuck-game bugs are still there (phases 2 and 3).
- `DEBUG` now defaults to off.
- To test from a phone, add your computer's LAN IP to `DJANGO_ALLOWED_HOSTS` and run `python manage.py runserver 0.0.0.0:8000`.
- Your existing CSS still works. `python manage.py tailwind build` rebuilds it (first run downloads Tailwind).
- The old secret key is in your Git history, so use a new one on the server.
