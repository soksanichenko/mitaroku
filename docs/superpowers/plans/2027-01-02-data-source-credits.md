# Data source credits Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Credit TMDB, AniList, TVmaze and Fribb anime-lists in the interface: a "Data sources" page with the TMDB logo and notice, and a footer line on every page.

**Architecture:** A login-protected page `/sources/` rendered from a new template and view, a small footer block in `web/base.html`, the official TMDB logo as a static file, Russian entries in the message catalog. No external requests.

**Tech Stack:** Django 6.1 templates, plain CSS in `web/static/web/app.css`, pytest.

**Spec:** `docs/superpowers/specs/2027-01-02-data-source-credits-design.md`

## Global Constraints

- Single quotes in Python, type annotations, Google-style docstrings; comments explain why.
- Run tests with `.venv/bin/python -m pytest -q -p no:cacheprovider`. Dev Postgres and Redis containers `mitaroku-postgres-1` and `mitaroku-redis-1` must be up (`docker start` if stopped). Never touch the dev database `mitaroku`.
- The TMDB notice text is fixed by TMDB's terms and stays in English in both locales, verbatim: `This application uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB.`
- The TMDB logo file is the official "alt short (blue)" SVG, stored unchanged; its SHA-256 is `8e7b30f73a4020692ccca9c88bafe5dcb6f8a62a4c6bc55cd9ba82bb2cd95f6c` (it is also in the official file name). Official URL: `https://www.themoviedb.org/assets/v4/logos/v2/blue_short-8e7b30f73a4020692ccca9c88bafe5dcb6f8a62a4c6bc55cd9ba82bb2cd95f6c.svg`.
- Provider links: `https://www.themoviedb.org`, `https://anilist.co`, `https://www.tvmaze.com`, `https://github.com/Fribb/anime-lists`, licence `https://creativecommons.org/licenses/by-sa/4.0/`.
- No external requests from the credits: links only, and the logo is served from `/static/`.
- Commit messages end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Do not push; the controller asks the owner first.
- Russian entries go in `sources/locale/ru/LC_MESSAGES/django.po`; the scoping test `tests/test_tracking_scoping.py` is not affected (no queries).

## Review Focus

- The footer must not end up behind the fixed bottom navigation on a phone, and must not cover content.
- The TMDB notice must be present verbatim in both locales, and the page must not hotlink any image.
- Long Russian strings must not overflow a 360 px wide screen; the blue logo must stay visible in the dark theme.
- The page and the footer must work for a user whose language is Russian and for one whose language is English, and the page must require login like the others.
- The static manifest build must still resolve every static reference (the new logo included).

---

### Task 1: The Data sources page

**Files:**
- Create: `sources/web/views/sources.py`, `sources/web/templates/web/sources.html`, `sources/web/static/web/tmdb-logo.svg`, `tests/test_web_sources.py`
- Modify: `sources/web/urls.py`, `sources/web/templates/web/settings.html` (Data section list), `sources/web/static/web/app.css`, `sources/locale/ru/LC_MESSAGES/django.po`, `README.md`, `tests/test_static_manifest.py` (add `/sources/` to `PAGES`)

**Interfaces:**
- Produces: URL name `sources`, path `/sources/`, view `sources_page(request: HttpRequest) -> HttpResponse` (GET only); static file `web/tmdb-logo.svg`.

- [ ] **Step 1: Write the failing tests** in `tests/test_web_sources.py` (`pytestmark = pytest.mark.django_db`, fixtures `client`, `portal_headers`, `alice`; Russian by setting `alice.profile.interface_language = 'ru'` and saving, as `tests/test_web_upcoming_calendar.py` does):
  - `test_requires_login`: `client.get('/sources/').status_code == 401`.
  - `test_the_page_carries_the_tmdb_notice_verbatim_in_both_locales`: the exact notice (constant in the Global Constraints) is in the HTML for English and for Russian.
  - `test_the_logo_is_a_local_image_with_alt_text`: an `<img` whose `src` starts with `/static/` and contains `tmdb-logo`, `alt="TMDB"`; no `<img` on the page has an `src` starting with `http`.
  - `test_every_source_is_linked`: the five hrefs from the Global Constraints are present; the TVmaze section names `CC BY-SA`.
  - `test_the_page_is_translated_to_russian`: for a Russian user the `<h1>` is `Источники данных` and one of the descriptions is in Russian.
  - `test_the_logo_file_is_the_official_one_unchanged`: the SHA-256 of `sources/web/static/web/tmdb-logo.svg` equals the checksum in the Global Constraints.
  - `test_settings_links_to_the_page`: the settings page contains `href="/sources/"`.
  - `test_post_is_not_allowed`: a POST answers 405.
  In `tests/test_static_manifest.py` add `'/sources/'` to `PAGES`.

- [ ] **Step 2: Run to see them fail**

Run: `.venv/bin/python -m pytest tests/test_web_sources.py -q -p no:cacheprovider`
Expected: FAIL (404 for `/sources/`, missing file).

- [ ] **Step 3: Implement.** `sources_page` in `web/views/sources.py` with `@require_GET` rendering `web/sources.html`; route `path('sources/', sources.sources_page, name='sources')` in `web/urls.py`. The template extends `web/base.html`, reuses the `mt-settings` / `mt-set-section` layout classes of `export.html`, has `<h1 class="mt-page-title">` "Data sources", a "Back to settings" link, and one section per source: TMDB (logo `<img>` from `{% static 'web/tmdb-logo.svg' %}` at a fixed small height via a CSS class, the notice, a link, what it supplies), AniList, TVmaze (CC BY-SA with the licence link), Fribb anime-lists. Download the logo from the official URL with `curl` into `web/static/web/tmdb-logo.svg` and verify the checksum. Add a third item to the Data list in `settings.html`. Add Russian `msgid`/`msgstr` pairs for every new string (the notice itself is not translated). Add a sentence to the README provider paragraph naming the page.

- [ ] **Step 4: Run to see them pass, then the whole suite and the static manifest test**

Run: `.venv/bin/python -m pytest tests/test_web_sources.py -q -p no:cacheprovider`, then `.venv/bin/python -m pytest -q -p no:cacheprovider`
Expected: PASS; full suite green (the manifest test is marked `manifest`; run `.venv/bin/python -m pytest -m manifest -q -p no:cacheprovider` too).

- [ ] **Step 5: Commit**

```bash
git add sources/web tests sources/locale README.md
git commit -m "feat: add a Data sources page with the TMDB logo and notice (#64)" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

### Task 2: The footer line

**Files:**
- Modify: `sources/web/templates/web/base.html`, `sources/web/static/web/app.css`, `sources/locale/ru/LC_MESSAGES/django.po`, `tests/test_web_sources.py`

**Interfaces:**
- Consumes: URL name `sources` (Task 1).
- Produces: a `<footer class="mt-footer">` on every page that extends `web/base.html`, placed so the fixed bottom navigation never covers it.

- [ ] **Step 1: Write the failing tests** (append to `tests/test_web_sources.py`):
  - `test_every_page_has_the_credit_footer`: for `/library/`, `/settings/` and `/sources/` the HTML contains `<footer class="mt-footer"`, links to the TMDB, AniList and TVmaze URLs and `href="/sources/"`.
  - `test_the_footer_is_translated`: for a Russian user the footer contains `Данные` and `Источники данных`.
  - `test_the_footer_clears_the_phone_bottom_navigation`: the phone rules in `app.css` (the `@media` block that styles `.mt-bottom-nav`) set bottom padding or margin on `.mt-footer` of at least the height the page padding reserves (`88px`).

- [ ] **Step 2: Run to see them fail**

Run: `.venv/bin/python -m pytest tests/test_web_sources.py -q -p no:cacheprovider`
Expected: FAIL (no footer).

- [ ] **Step 3: Implement.** In `base.html`, a `{% block footer %}` after `</main>` and before the bottom navigation, holding `<footer class="mt-footer">` with the sentence "Data from TMDB, AniList and TVmaze." (each name a link, via `{% blocktrans %}`) and a "Data sources" link; muted text, small size, same page width as `.mt-page`. Phone: reserve the bottom-navigation height under the footer the way `.mt-page` does today, and reduce the page's own bottom padding accordingly so the space is not doubled. Russian entries in `django.po`.

- [ ] **Step 4: Check the look.** Dump `/library/` and `/sources/` for an English and a Russian user, light and dark, and screenshot them with headless Chromium at 1100 px and 360 px wide (`/usr/bin/chromium-browser --headless --disable-gpu --no-sandbox --window-size=W,H --screenshot=...`); the footer is readable, clear of the bottom navigation, does not overflow at 360 px, and the logo is visible in the dark theme. Remove any throwaway files afterwards.

- [ ] **Step 5: Run the whole suite and pre-commit**

Run: `.venv/bin/python -m pytest -q -p no:cacheprovider`, `.venv/bin/python -m pytest -m manifest -q -p no:cacheprovider`, `.venv/bin/pre-commit run --all-files`
Expected: all green.

- [ ] **Step 6: Commit**

```bash
git add sources/web sources/locale tests
git commit -m "feat: add a data source credit line to every page (#64)" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```
