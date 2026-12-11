"""Single switch for new K.W. Snyder Writing paid memberships."""
import os


def membership_signup_open():
    return os.environ.get('WRITING_MEMBERSHIP_SIGNUPS', 'closed') == 'open'
