# Credit the data sources in the interface (issue #64)

## Intent

The app shows data from TMDB, AniList and TVmaze, and ids from the Fribb
anime-lists mapping, but the interface names none of them. Two of the providers
require it (TMDB: logo and a notice; TVmaze: CC BY-SA credit with a link), and
crediting the sources is the right thing to do for all of them.

## Goals

- Every page carries a short credit line that links to a page with the full
  credits.
- A "Data sources" page holds the TMDB logo, the TMDB notice, and one entry per
  source with a link and what it supplies.
- Works in both locales, both themes and on a phone.

## Non-goals

- The AniList rule against competing tracker services (issue comment): an owner
  decision, tracked apart from the credits.
- Attribution for images inside the titles (posters are TMDB images; the credit
  covers them).
- Any external request for the credit: links only, and the logo is a static file.

## Approaches

(A) A footer line on every page plus a "Data sources" page. (B) Only a block at
the bottom of Settings. **Chosen by the owner: A.** B is simpler but TMDB asks for
the notice to be prominent in the application.

## Requirements taken from the providers

- TMDB (API terms, section 3): use the TMDB logo, less prominent than the app's
  own mark and without implying endorsement; place the notice "This application
  uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise
  approved by TMDB." The wording is fixed by the terms, so it stays in English in
  both locales, with Russian text around it.
- TVmaze: CC BY-SA; a visible credit with a link to https://www.tvmaze.com.
- AniList: no attribution clause; credited with a link as a courtesy.
- Fribb/anime-lists: courtesy credit with a link.

## Design

- Footer: a `<footer class="mt-footer">` in `web/base.html`, after the page
  content, with the line "Data from TMDB, AniList and TVmaze" (each name a link
  to the provider) and a link "Data sources" to the new page. It must not end up
  behind the fixed bottom navigation on a phone.
- Page: `web/views/sources.py: sources_page` at `/sources/` (name `sources`),
  GET only, login required like the other pages, template `web/sources.html`. One
  section per source: TMDB (logo, the notice, link, "movies, TV series, posters
  and episodes"), AniList ("anime franchises, schedule and ratings"), TVmaze
  ("the earlier streaming release date of TV episodes", CC BY-SA), Fribb
  anime-lists ("the id mapping between anime databases"). A link back to Settings.
- The Settings page gets a link to "Data sources" next to its other links.
- Logo: the official TMDB "alt short" SVG, stored unchanged as a static file
  (`web/static/web/tmdb-logo.svg`), shown with `alt="TMDB"` and a fixed height so it
  stays small.
- Copy is in English with Russian entries in `locale/ru`.
- README names the page.

## Tests

The footer is on an ordinary page and links to the three providers and to
`/sources/`; the page contains the exact TMDB notice, the logo with its alt text,
a link for each source, in both English and Russian; the Russian page is
translated around the fixed English notice; the page requires login; the
template-level CSS keeps the footer clear of the phone bottom navigation; the
static logo file is served and unchanged.

## Left to the builder

Exact class names, spacing and the wording of the short descriptions beyond what
is listed above.
