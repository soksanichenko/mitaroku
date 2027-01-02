import hashlib
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.django_db

PAGE = '/sources/'
NOTICE = (
    'This application uses TMDB and the TMDB APIs but is not endorsed, '
    'certified, or otherwise approved by TMDB.'
)
LOGO = Path(__file__).parents[1] / 'sources/web/static/web/tmdb-logo.svg'
# The SHA-256 is also part of the official file name.
LOGO_SHA256 = '8e7b30f73a4020692ccca9c88bafe5dcb6f8a62a4c6bc55cd9ba82bb2cd95f6c'
LINKS = (
    'https://www.themoviedb.org',
    'https://anilist.co',
    'https://www.tvmaze.com',
    'https://github.com/Fribb/anime-lists',
    'https://creativecommons.org/licenses/by-sa/4.0/',
)


def get_page(client, headers, path=PAGE):
    return client.get(path, **headers).content.decode()


def russian(user):
    user.profile.interface_language = 'ru'
    user.profile.save()


def test_requires_login(client):
    assert client.get(PAGE).status_code == 401


def test_the_page_carries_the_tmdb_notice_verbatim_in_both_locales(
    client, portal_headers, alice
):
    assert NOTICE in get_page(client, portal_headers)
    russian(alice)
    assert NOTICE in get_page(client, portal_headers)


def test_the_logo_is_a_local_image_with_alt_text(client, portal_headers, alice):
    # Only the page body: the account menu shows the member's Discord avatar.
    html = get_page(client, portal_headers)
    body = re.search(r'<main.*?</main>', html, re.S).group(0)
    sources = re.findall(r'<img[^>]*\ssrc="([^"]+)"', body)
    assert any(s.startswith('/static/') and 'tmdb-logo' in s for s in sources)
    assert 'alt="TMDB"' in body
    assert not [s for s in sources if s.startswith('http')]


def test_every_source_is_linked(client, portal_headers, alice):
    html = get_page(client, portal_headers)
    for link in LINKS:
        assert f'href="{link}' in html, link
    assert 'CC BY-SA' in html


def test_the_page_is_translated_to_russian(client, portal_headers, alice):
    russian(alice)
    html = get_page(client, portal_headers)
    assert re.search(r'<h1[^>]*>\s*Источники данных\s*</h1>', html)
    assert 'Назад к настройкам' in html


def test_the_logo_file_is_the_official_one_unchanged():
    assert hashlib.sha256(LOGO.read_bytes()).hexdigest() == LOGO_SHA256


def test_settings_links_to_the_page(client, portal_headers, alice):
    assert 'href="/sources/"' in get_page(client, portal_headers, '/settings/')


def test_post_is_not_allowed(client, portal_headers, alice):
    assert client.post(PAGE, **portal_headers).status_code == 405


APP_CSS = Path(__file__).parents[1] / 'sources/web/static/web/app.css'
FOOTER_PAGES = ('/library/', '/settings/', '/sources/')


@pytest.mark.parametrize('path', FOOTER_PAGES)
def test_every_page_has_the_credit_footer(client, portal_headers, alice, path):
    html = get_page(client, portal_headers, path)
    footer = re.search(r'<footer class="mt-footer".*?</footer>', html, re.S)
    assert footer, path
    for link in (
        'https://www.themoviedb.org',
        'https://anilist.co',
        'https://www.tvmaze.com',
        'href="/sources/"',
    ):
        assert link in footer.group(0), (path, link)


def test_the_footer_is_translated(client, portal_headers, alice):
    russian(alice)
    html = get_page(client, portal_headers, '/library/')
    footer = re.search(r'<footer class="mt-footer".*?</footer>', html, re.S).group(0)
    assert 'Данные' in footer
    assert 'Источники данных' in footer


def test_the_footer_clears_the_phone_bottom_navigation():
    css = APP_CSS.read_text()
    phone = css[css.index('@media (max-width: 719.98px)') :]
    phone = phone[: phone.index('\n}\n')]
    rule = re.search(r'\.mt-footer\s*\{([^}]*)\}', phone)
    assert rule, 'the phone rules must pad the footer'
    assert '88px' in rule.group(1) and 'padding-bottom' in rule.group(1)
    # The page itself no longer reserves that room, or it would be counted twice.
    page = re.search(r'\.mt-page\s*\{([^}]*)\}', phone)
    assert not page or '88px' not in page.group(1)


@pytest.mark.parametrize(
    'template', ['email_confirm', 'email_invalid', 'email_unsubscribe']
)
def test_the_public_email_pages_have_no_footer(template):
    # They are opened from a mail without signing in, and /sources/ needs a login.
    from django.template.loader import render_to_string

    html = render_to_string(f'web/{template}.html', {})
    assert 'mt-footer' not in html


def test_the_tmdb_logo_is_smaller_than_the_app_mark(client, portal_headers, alice):
    # TMDB's terms ask for a logo less prominent than the app's own mark. The mark
    # (見た録, 18 px type) is about 53 px wide on a phone, and the logo is 273:35.5,
    # so at 10 px high it is 77 px wide and covers less area than the mark.
    html = get_page(client, portal_headers)
    attribute = int(re.search(r'<img[^>]*tmdb-logo[^>]*height="(\d+)"', html).group(1))
    css = APP_CSS.read_text()
    rule = re.search(r'\.mt-src-logo\s*\{([^}]*)\}', css).group(1)
    assert f'height: {attribute}px' in rule
    assert attribute <= 10


def footer_of(html):
    return re.search(r'<footer class="mt-footer".*?</footer>', html, re.S).group(0)


def test_a_signed_out_page_keeps_the_credits_but_not_the_dead_link():
    # /sources/ needs a login, so the login page and a signed-out 404 must not
    # offer a link that only bounces back to the login form.
    from django.template.loader import render_to_string

    footer = footer_of(render_to_string('web/base.html', {}))
    # A regex on the attribute: a bare URL literal in an `in` test trips CodeQL.
    assert re.search(r'href="https://www\.themoviedb\.org"', footer)
    assert 'href="/sources/"' not in footer


def test_the_sources_link_sits_in_its_own_paragraph(client, portal_headers, alice):
    # In Russian the link is long; inside the credits sentence it broke mid-link.
    footer = footer_of(get_page(client, portal_headers, '/library/'))
    paragraph = re.search(r'<p class="mt-footer-more">(.*?)</p>', footer, re.S)
    assert paragraph and 'href="/sources/"' in paragraph.group(1)
    assert footer.count('href="/sources/"') == 1
    rule = re.search(r'\.mt-footer-more a\s*\{([^}]*)\}', APP_CSS.read_text())
    assert rule and 'inline-block' in rule.group(1)


def test_the_logo_paragraph_has_no_extra_margin(client, portal_headers, alice):
    html = get_page(client, portal_headers)
    assert re.search(r'<p class="mt-src-mark">\s*<a[^>]*><img[^>]*tmdb-logo', html)
    rule = re.search(r'\.mt-src-mark\s*\{([^}]*)\}', APP_CSS.read_text())
    assert rule and 'margin: 0' in rule.group(1)


def test_a_template_without_the_footer_has_no_bottom_navigation_either():
    # The room for the fixed bottom navigation is reserved by the footer, so a
    # page that drops the footer must drop the navigation too.
    templates = Path(__file__).parents[1] / 'sources/web/templates/web'
    empties = {'footer': '{% block footer %}{% endblock %}'}
    for path in templates.glob('*.html'):
        text = path.read_text()
        if empties['footer'] in text:
            assert '{% block bottom %}{% endblock %}' in text, path.name
