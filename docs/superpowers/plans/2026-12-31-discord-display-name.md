# Discord display name Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show the user's Discord nickname and avatar in mitaroku's account menu instead of the Discord id.

**Architecture:** The SSO portal keeps the Discord display name in its session and bridge ticket and returns it as a percent-encoded `X-Discord-Display-Name` header from `/auth`. The mitaroku nginx role forwards that header, the middleware stores it in `User.first_name`, and the menu button shows the avatar.

**Tech Stack:** Portal: FastAPI, SQLAlchemy, alembic, pytest. mitaroku: Django 6.1, nginx via Ansible, pytest.

**Spec:** `docs/superpowers/specs/2026-12-31-discord-display-name-design.md`

## Global Constraints

- Chat in Russian, code, commits, PR text and docs in English; single quotes in mitaroku Python, the portal keeps its own double-quote style.
- Commits end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`; PR bodies end with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`.
- Header name: `X-Discord-Display-Name`. Value: `urllib.parse.quote(name, safe='')` of the UTF-8 name, at most 64 characters before encoding.
- The Discord id stays the only account key; the name is never used to look up or create a user.
- Never touch the dev database `mitaroku` (port 55432); mitaroku tests use their own test database as usual.
- Portal repo is `/home/zelgray/PycharmProjects/meow-elite-club-portal` (branch `feat/display-name-header`); mitaroku branch is `feat/discord-display-name`. Pushes, PRs and merges for both are pre-approved by the user for this feature only. Portal merges first.

## Review Focus

- A name with emoji, CJK, `%`, `/`, spaces or a newline reaches mitaroku intact or sanitized and never breaks a response.
- A session created before the migration (no name) still authenticates and sends no name header; mitaroku keeps the stored name.
- A client-supplied `X-Discord-Display-Name` never reaches the app from open locations.
- A name longer than 150 characters, or a header that does not decode, never crashes a request.
- Two users with the same nickname stay separate accounts.

---

### Task 1: Portal stores and returns the display name

**Files:**
- Modify: `sources/src/meow_elite_club_portal/models_db.py` (Session), `db.py` (`session_create`), `sessions.py` (`create_session`, `resolve_session_details`), `auth.py` (`get_session_details`), `bridge.py` (`issue_ticket`, `consume_ticket`), `app.py` (callback, `/auth`, `/bridge/issue`, `/bridge/consume`, `_avatar_url_for_session`)
- Create: `sources/src/meow_elite_club_portal/alembic/versions/<new>_add_session_display_name.py` (down_revision = current head, check with `alembic heads`)
- Test: `tests/test_auth_endpoint.py`, `tests/test_bridge.py`

**Interfaces:**
- Produces: `resolve_session_details` and `get_session_details` return `tuple[str, list[str], str | None, str | None, str | None]` = `(discord_user_id, guild_ids, email, avatar_hash, display_name)`; `consume_ticket` returns the same 5-tuple; `issue_ticket(..., email=None, avatar_hash=None, display_name=None)`; `create_session(..., display_name=None)`; `session_create(..., display_name=None)`; helper `display_name_from_user(user: dict) -> str | None` in `app.py` (global_name, else username; stripped, at most 64 chars; empty → None).

- [ ] **Step 1: Write the failing tests.** In `tests/test_bridge.py`: `test_ticket_round_trips_display_name` (issue with `display_name='Кира ✨'`, consume returns it as the fifth item) and `test_ticket_without_display_name_gives_none`. In `tests/test_auth_endpoint.py`: `test_auth_returns_percent_encoded_display_name` (session with name `Кира ✨ 100%` → header equals `quote('Кира ✨ 100%', safe='')`, and the header is pure ASCII), `test_auth_omits_display_name_header_when_session_has_none`, and `test_display_name_from_user_prefers_global_name` (parametrised: global_name set → it; global_name `None` → username; both blank → `None`; 80-character name → 64 characters; surrounding whitespace stripped). Follow the existing fixtures in these files for creating a session.
- [ ] **Step 2: Run them and see them fail.** Run: `cd /home/zelgray/PycharmProjects/meow-elite-club-portal && source ../venv/bin/activate 2>/dev/null; pytest tests/test_bridge.py tests/test_auth_endpoint.py -q` (use the repo's own venv/command from its CLAUDE.md if different). Expected: the new tests fail.
- [ ] **Step 3: Implement.** Add the nullable `display_name` String column to `Session` with a comment like the neighbours; the alembic migration adds and drops it; thread `display_name` through the signatures in Interfaces, widening each 4-tuple to the 5-tuple and updating every unpacking site (`app.py` lines that unpack `session_info`, `details`, `ticket_data`). In the callback compute `display_name_from_user(user)` and pass it to `create_session`. In `/auth` add `headers['X-Discord-Display-Name'] = quote(display_name, safe='')` when set. Update the `/auth` docstring and the README/CLAUDE.md header lists that name the `X-Discord-*` headers.
- [ ] **Step 4: Run the whole portal suite and the repo's linters.** Expected: all pass; `alembic heads` shows one head.
- [ ] **Step 5: Commit** in the portal repo: `feat: pass the Discord display name to gated services`.

### Task 2: mitaroku nginx forwards the header

**Files:**
- Modify: `ansible/roles/mitaroku/templates/nginx-location.conf.j2`, header comment lines in the same file
- Test: `tests/test_deploy_role.py`

**Interfaces:**
- Consumes: the header name from the Global Constraints.
- Produces: nginx variable `$discord_display_name`, set from `$upstream_http_x_discord_display_name` in every gated location, cleared (`""`) in every open location.

- [ ] **Step 1: Failing test.** Add `'X-Discord-Display-Name'` to `DISCORD_HEADERS` in `tests/test_deploy_role.py` (the gated and open-location tests are parametrised on it) and update the "four headers" wording in test names and comments to "all the Discord headers". Run `pytest tests/test_deploy_role.py -q`; expected: fails on the template.
- [ ] **Step 2: Implement** the `auth_request_set $discord_display_name $upstream_http_x_discord_display_name;` and `proxy_set_header X-Discord-Display-Name $discord_display_name;` lines in each gated location, and `proxy_set_header X-Discord-Display-Name "";` in each open one; update the file's header comment ("four headers" → "the X-Discord-* headers").
- [ ] **Step 3: Run** `pytest tests/test_deploy_role.py -q` and `ansible-lint`, `yamllint --strict` as CI does. Expected: pass.
- [ ] **Step 4: Commit:** `feat(deploy): forward the Discord display name header`.

### Task 3: mitaroku stores the name

**Files:**
- Modify: `sources/accounts/portal.py` (`sync_user`, new `decode_display_name`), `sources/accounts/middleware.py`
- Test: `tests/test_portal_auth.py`

**Interfaces:**
- Produces: `decode_display_name(raw: str) -> str` in `accounts/portal.py`: percent-decodes as UTF-8 (invalid bytes → empty string), removes control characters (Unicode category `C*`), collapses surrounding whitespace, truncates to 150; `sync_user(user, *, email, avatar_url, access_level, display_name='')` stores a non-empty decoded name in `first_name` when it differs, adding `'first_name'` to the saved fields.

- [ ] **Step 1: Failing tests** in `tests/test_portal_auth.py`: `test_display_name_header_sets_first_name` (header `quote('Кира ✨', safe='')` → `user.first_name == 'Кира ✨'`, and `get_full_name()` shows it), `test_missing_display_name_keeps_stored_name`, `test_display_name_update_replaces_old_one`, `test_same_nickname_two_users_stay_separate` (two ids, same name, two users), plus a parametrised `test_decode_display_name` covering: `%` literal (`100%25` → `100%`), newline and NUL stripped, a 200-character name cut to 150, invalid percent-escape `%E0%A4%A` and invalid UTF-8 `%FF` → empty, a name made only of spaces → empty.
- [ ] **Step 2: Run, see them fail.** `source .venv/bin/activate && pytest tests/test_portal_auth.py -q`.
- [ ] **Step 3: Implement** `decode_display_name` and the `sync_user` branch; the middleware passes `request.META.get('HTTP_X_DISCORD_DISPLAY_NAME', '')`. Update the module docstring of `portal.py` and the `sync_user` docstring.
- [ ] **Step 4: Run** `pytest tests/test_portal_auth.py -q`, then the whole suite. Expected: pass.
- [ ] **Step 5: Commit:** `feat: show the Discord display name`.

### Task 4: Avatar in the menu button, docs

**Files:**
- Modify: `sources/web/templates/web/_header.html`, `sources/web/static/web/app.css`, `README.md` (Authentication section), `docs/superpowers/specs/2026-10-09-mitaroku-requirements-design.md` only if it states that the menu shows the id
- Test: `tests/test_shell.py`

**Interfaces:**
- Consumes: `user.avatar_url` (already synced), `initials` filter.

- [ ] **Step 1: Failing tests** in `tests/test_shell.py`: `test_menu_button_shows_avatar_image_when_set` (rendered `/library/` for a user with `avatar_url` contains `<img` with that URL, `alt=""` and `referrerpolicy="no-referrer"`), `test_menu_button_falls_back_to_initials_without_avatar` (no `avatar_url` → no `<img` inside `.mt-avatar`, initials present), and `test_menu_shows_first_name_not_the_id` (user with `first_name='Кира'` → menu identity shows `Кира`, not the username).
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement.** In `.mt-avatar` render the `<img>` when `user.avatar_url` is set, keeping the initials as the fallback behind it (the image is hidden on `onerror` via Alpine `x-data="{ ok: true }"` and `@error="ok = false"`, initials shown with `x-show="!ok"`; without JS both are present, so keep the initials visually behind the image). CSS: `.mt-avatar img { width: 100%; height: 100%; object-fit: cover; }`, `overflow: hidden`.
- [ ] **Step 4: Run the whole suite, pre-commit and a manual render** of the header with and without an avatar (start the dev server on a scratch DB, never `mitaroku`). Expected: pass.
- [ ] **Step 5: Commit:** `feat: show the Discord avatar in the account menu`.

### Task 5: Ship

- [ ] **Step 1:** Portal: push `feat/display-name-header`, open the PR (body ends with the Claude Code line), wait for CI green, squash-merge (pre-approved); check Semaphore deployed it and the migration ran (`/auth` still 401 without a session, portal login works).
- [ ] **Step 2:** mitaroku: push `feat/discord-display-name` with the design doc and this plan, open the PR, wait for CI green, squash-merge (pre-approved).
- [ ] **Step 3:** Deploy mitaroku from this machine (`cd ansible && ansible-playbook -i inventories/zelgray.work playbooks/deploy.yml`) unless the Semaphore template already does it; verify `curl -sI https://mitaroku.zelgray.work/` still redirects to the portal and the containers are healthy.
- [ ] **Step 4:** Tell the owner to log out on the portal home page and then open mitaroku and log in through Discord again (a plain re-login keeps the old nameless session); update the project memory.
