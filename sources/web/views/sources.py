"""The Data sources page: who supplies the data the app shows."""

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET


@require_GET
def sources_page(request: HttpRequest) -> HttpResponse:
    """Credit the providers: the TMDB logo and notice, and a link per source.

    TMDB's and TVmaze's terms require the credit; AniList and the Fribb id
    mapping are named as a courtesy. The page holds no data of the user.

    Args:
        request: The GET request.

    Returns:
        The page.
    """
    return render(request, 'web/sources.html')
