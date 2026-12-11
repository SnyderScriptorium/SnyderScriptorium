"""Single switch for new K.W. Snyder Writing paid memberships."""
import os


def membership_signup_open():
    return writing_library_published() and os.environ.get('WRITING_MEMBERSHIP_SIGNUPS', 'closed') == 'open'


WRITING_CATEGORIES = ('kwsnyderwriting', 'kw_short_stories', 'kw_poems', 'kw_vignettes')


def writing_library_published():
    return os.environ.get('WRITING_LIBRARY_PUBLICATION', 'unpublished') == 'published'
