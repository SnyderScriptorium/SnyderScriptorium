import unittest
from unittest.mock import patch
import os
import tempfile
from pathlib import Path

os.environ.pop('DATABASE_URL', None)
os.environ.pop('RENDER', None)
import database

_DB = tempfile.TemporaryDirectory()
database.DATABASE = str(Path(_DB.name) / 'membership-pause.db')
from wsgi import app
import store as store_module

# This suite tests the normal storefront behavior; the visibility-specific
# suite flips the public flag off.
store_module.STORE_VISIBLE = True


class MembershipPauseTests(unittest.TestCase):
    def test_signup_checkout_blocked_on_both_domains(self):
        with patch.dict('os.environ', WRITING_LIBRARY_PUBLICATION='published', WRITING_MEMBERSHIP_SIGNUPS='closed'), app.test_client() as client:
            for origin in ('https://www.snyderscriptorium.com', 'https://www.kwsnyderwriting.com'):
                page = client.get('/kwsnyderwriting/membership?tab=signup', base_url=origin)
                self.assertIn(b'New memberships are closed', page.data)
                self.assertNotIn(b'id="panel-signup"', page.data)
                self.assertIn(b'front-signin-email', page.data)
                for url in ('/kwsnyderwriting/signup', '/kwsnyderwriting/signup-subscribe', '/kwsnyderwriting/signup-resume'):
                    self.assertEqual(client.post(url, base_url=origin).status_code, 303)
                self.assertEqual(client.post('/api/paypal/create-subscription', base_url=origin).status_code, 409)
                self.assertEqual(client.post('/api/paypal/cancel-subscription', base_url=origin).status_code, 401)
                self.assertEqual(client.get('/store/cart', base_url=origin).status_code, 200)
                self.assertEqual(client.get('/kwsnyderwriting/membership/return', base_url=origin).status_code, 302)
                with patch('store.paypal_configured', return_value=True):
                    checkout = client.post('/api/store/cart/checkout', base_url=origin)
                    self.assertEqual(checkout.status_code, 400)
                    self.assertEqual(checkout.json['error'], 'Your cart is empty.')

    def test_existing_paid_member_still_sees_library_button(self):
        with patch.dict('os.environ', WRITING_LIBRARY_PUBLICATION='published', WRITING_MEMBERSHIP_SIGNUPS='closed'), app.test_client() as client:
            with client.session_transaction() as state:
                state.update(member_logged_in=True, member_id=1, member_reauth_ok=True)
            with patch('app.get_member_access', return_value={'has_access':True, 'paid_through_at':None}):
                page = client.get('/kwsnyderwriting/membership')
                self.assertIn(b'Enter the Private Library', page.data)
                self.assertEqual(client.get('/kwsnyderwriting').status_code, 200)

    def test_reversible_switch(self):
        with patch.dict('os.environ', WRITING_LIBRARY_PUBLICATION='published', WRITING_MEMBERSHIP_SIGNUPS='open'), app.test_client() as client:
            page = client.get('/kwsnyderwriting/membership')
            self.assertIn(b'id="panel-signup"',page.data)
