import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import database
import inbox_admin_routes  # registers Find Us
from app import app, _SERVICE_CHOICES, _forward_message_email
from store import store_bp


class ServicesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if 'store' not in app.blueprints:
            app.register_blueprint(store_bp)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = patch.multiple(database, DATABASE=os.path.join(tmp.name, 'test.db'), DATABASE_URL='')
        db.start()
        self.addCleanup(db.stop)
        database.init_db()
        cfg = patch.dict(os.environ, TURNSTILE_SITE_KEY='fixture-site-key', TURNSTILE_SECRET_KEY='fixture-secret')
        cfg.start()
        self.addCleanup(cfg.stop)
        self.client = app.test_client()
        self.data = dict(name='Example Person', email='sender@example.test', service=_SERVICE_CHOICES[0],
                         message='Example brief', **{'cf-turnstile-response': 'test-token'})

    def rows(self):
        with database.get_db() as conn:
            return conn.execute('SELECT * FROM inbox_messages').fetchall()

    def test_services_preview(self):
        page = self.client.get('/services').get_data(as_text=True)
        for value in ('Letters from Santa', '$5', '$15', 'PayPal', 'Copywriting', 'Content Creation', 'Technical Writing', 'data-action="service"'):
            self.assertIn(value, page)
        self.assertNotIn('fixture-secret', page)

    @patch('push_notifications.send_push')
    @patch('app._forward_message_email')
    def test_accept_and_notify(self, forward, push):
        check = MagicMock()
        check.json.return_value = {'success': True, 'hostname': 'www.snyderscriptorium.com', 'action': 'service'}
        with patch('requests.post', return_value=check):
            response = self.client.post('/services', data=self.data)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows()[0]['message_type'], 'service')
        self.assertFalse(self.rows()[0]['is_read'])
        forward.assert_called_once()
        push.assert_called_once()

    @patch('urllib.request.urlopen')
    def test_forward_uses_only_services_recipient(self, send):
        with patch.dict(os.environ, RESEND_API_KEY='fixture-key',
                        NOTIFY_EMAIL_TO='orders@example.test',
                        SERVICES_NOTIFY_EMAIL_TO='services@example.test'):
            self.assertTrue(_forward_message_email('Test', 'sender@example.test',
                                                  'Service request', 'Example', 'service'))
        payload = json.loads(send.call_args.args[0].data)
        self.assertEqual(payload['to'], ['services@example.test'])
        with patch.dict(os.environ, RESEND_API_KEY='fixture-key',
                        NOTIFY_EMAIL_TO='orders@example.test', SERVICES_NOTIFY_EMAIL_TO=''):
            self.assertFalse(_forward_message_email('Test', 'sender@example.test',
                                                   'Service request', 'Example', 'service'))
        send.assert_called_once()

    def test_rejects_spam_without_sending(self):
        for extra in ({'website': 'not blank'}, {'cf-turnstile-response': ''}, {'service': 'unlisted'}, {'email': 'x@y.test?bcc=z'}):
            with self.subTest(extra=extra), patch('requests.post') as verify:
                self.assertEqual(self.client.post('/services', data=self.data | extra).status_code, 400)
                verify.assert_not_called()
        self.assertEqual(self.rows(), [])

    def test_require_widget_configuration_hostname_and_action(self):
        with patch.dict(os.environ, TURNSTILE_SECRET_KEY=''):
            self.assertEqual(self.client.post('/services', data=self.data).status_code, 503)
            self.assertEqual(self.client.post('/contact', data=self.data).status_code, 503)
        for data in ({'success': False}, {'success': True, 'hostname': 'expected.example.test', 'action': 'service'},
                     {'success': True, 'hostname': 'www.snyderscriptorium.com', 'action': 'contact'}):
            check = MagicMock()
            check.json.return_value = data
            with patch('requests.post', return_value=check):
                self.assertEqual(self.client.post('/services', data=self.data).status_code, 400)
        self.assertEqual(self.rows(), [])


if __name__ == '__main__':
    unittest.main()
