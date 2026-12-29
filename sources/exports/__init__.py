"""Export of a user's library: a JSON backup and a Yamtrack CSV."""

from django.utils.translation import gettext_lazy as _

# What each format cannot carry, in the words of the Export page.
LOSSES = {
    'json': [
        _('Nothing from your library is lost.'),
        _('Other trackers cannot read this file.'),
        _('It holds no catalog data (posters, descriptions, episode lists).'),
    ],
    'yamtrack': [
        _('Anime franchises are not grouped: every season is a separate title.'),
        _('Anime keep only the number of watched episodes, not their dates.'),
        _('Anime seasons with no MAL id are not exported.'),
        _('Viewings of episodes that have not aired yet are left out.'),
    ],
}
