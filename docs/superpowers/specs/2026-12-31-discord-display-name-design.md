# Discord display name in the account menu

## 1. Intent

The account menu shows the Discord user id (`322806275748397056`) as the user's name,
because mitaroku creates the account with the id as its username and the SSO portal
never tells it a name. The owner wants the Discord nickname there, and the Discord
avatar the portal already sends.

## 2. Goals, non-goals, anti-goals

Goals:

- The portal passes the user's Discord display name to gated services in a new header,
  `X-Discord-Display-Name`.
- mitaroku shows that name in the account menu (and as initials when there is no
  avatar), and shows the Discord avatar in the menu button.

Non-goals:

- No name field in mitaroku's Settings. The owner chose Discord as the only source.
- No change for the other gated services: they ignore a header they do not read.
- No background refresh of the name. It is a snapshot taken at portal login, like the
  avatar and the email.

Anti-goals:

- The name must never become an identity. The Discord id stays the only account key.
- A name with unusual characters must not break a response or a page.

## 3. Constraints and facts found

- The portal receives the Discord user object at the OAuth callback (`global_name`,
  `username`) but stores only id, guilds, email and avatar hash in the session and in
  the bridge ticket.
- Header values travel as latin-1 (ASGI response headers, nginx). A Discord name may
  hold any Unicode, so the header carries it percent-encoded (UTF-8) and mitaroku
  decodes it.
- Sessions that exist before the portal change have no name. Those users get the name at
  their next portal login. Until then mitaroku keeps what it has.

## 4. Approaches

- **A. Name from Discord via a new header (chosen).** Two repositories change, but the
  data is the real nickname and stays current at every login.
- B. A name field in mitaroku's Settings. One repository, but the user types a name that
  Discord already knows, and it can drift from the Discord one.
- C. Both: Discord by default, an override in Settings. More surface for a need nobody
  stated.

## 5. Design

### Portal (`meow-elite-club-portal`)

- `sessions` gets a nullable `display_name` column (alembic migration, same shape as
  `add_session_avatar_hash`).
- The OAuth callback computes the name as `global_name`, else `username`, trims it and
  caps it at 64 characters; empty becomes `None`. It goes into `create_session`, through
  `resolve_session_details`, `issue_ticket` and `consume_ticket`, so a `zw_session` created
  by the bridge carries it too.
- `/auth` returns `X-Discord-Display-Name: <percent-encoded UTF-8>` when the session has
  one. The value is `urllib.parse.quote(name, safe='')`.
- The session and ticket detail tuples grow from four to five items; every unpacking
  site is updated.

### mitaroku nginx role (infra needs no change)

- The gated locations read `$upstream_http_x_discord_display_name` and forward it as
  `X-Discord-Display-Name`; the open locations clear it, like the other four headers.

### mitaroku app

- `PortalAuthMiddleware` passes `HTTP_X_DISCORD_DISPLAY_NAME` to `sync_user`.
- `sync_user` percent-decodes it, strips control characters, trims it, caps it at the
  `first_name` column length (150) and stores it in `User.first_name` when it differs.
  An empty or undecodable value changes nothing. Existing templates already show
  `get_full_name()` and fall back to the username, so the menu and the initials need no
  change.
- The menu button shows the avatar image when `user.avatar_url` is set, else the
  initials. The image has an empty `alt`, `referrerpolicy="no-referrer"` and falls back
  to the initials if it fails to load. The handler is the native `onerror` attribute, not an
  Alpine `@error`: an image that fails while the page is still parsing fires its error
  before Alpine (loaded with `defer`) has started.
- mitaroku sets no Content Security Policy, so the Discord CDN host needs no allowance.

## 6. Rollout

1. Portal PR merged; Semaphore deploys it. The migration runs with the portal start-up
   as for the earlier session columns.
2. mitaroku PR merged, then `deploy.yml` run (or Semaphore). The nginx location file is
   rendered by the role, so one deploy carries both the nginx and the app change.
3. The owner logs out on the portal home page (this ends all their sessions, including
   the gated services' `zw_session`), then opens mitaroku and logs in through Discord.
   A plain "log in again" is not enough: the portal skips Discord while a valid
   `portal_session` exists and copies the old, nameless session through the bridge, and
   an existing `zw_session` stays in use until it expires (7 days). mitaroku's menu has
   no "Log out" item, because the production config sets no `portal_logout_url`.

## 7. What is left to the builder

Exact test layout, the helper names and the CSS for the avatar image.
