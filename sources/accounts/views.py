"""Login, logout and language views."""

import logging
from typing import Any
from urllib.parse import urlsplit

from catalog.tasks import enqueue_fill_language
from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.views import LoginView
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import redirect
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)


@method_decorator(login_not_required, name='dispatch')
class MitarokuLoginView(LoginView):
    """Local login form; in portal mode there is nothing to log in to."""

    template_name = 'accounts/login.html'
    redirect_authenticated_user = True

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Send portal-mode visitors to the library."""
        if settings.AUTH_MODE == 'portal':
            return redirect('/')
        return super().dispatch(request, *args, **kwargs)


@login_not_required
@require_POST
def set_language(request: HttpRequest) -> HttpResponseRedirect:
    """Save the chosen language and return to the previous page.

    A signed-in user gets it as both the interface and the metadata language, so
    one switch changes the menus and the titles; Settings can still split them.
    When the metadata language changed, the translations of the library are
    fetched in the background. The language also goes to a cookie for everyone,
    so the login page honours it too.
    """
    requested = request.POST.get('language', '')
    # The cookie and the profile get the value from our own list, never the input.
    code = next((known for known, _ in settings.LANGUAGES if known == requested), None)
    target = request.POST.get('next', '/').replace('\\', '')
    parsed = urlsplit(target)
    if (
        parsed.scheme
        or parsed.netloc
        or not url_has_allowed_host_and_scheme(
            target,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
    ):
        target = '/'
    response = HttpResponseRedirect(target)
    if code is not None:
        if request.user.is_authenticated:
            profile = request.user.profile
            metadata_changed = profile.metadata_language != code
            profile.interface_language = code
            profile.metadata_language = code
            profile.save(update_fields=['interface_language', 'metadata_language'])
            if metadata_changed:
                try:
                    enqueue_fill_language(request.user)
                except Exception:
                    # The switch itself is saved; the titles catch up when opened.
                    logger.exception('Queueing the language fill failed')
        response.set_cookie(
            settings.LANGUAGE_COOKIE_NAME, code, max_age=settings.LANGUAGE_COOKIE_AGE
        )
    return response
