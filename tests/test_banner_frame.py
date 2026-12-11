from pathlib import Path
import unittest
from unittest.mock import patch

from app import app


class BannerFrameTests(unittest.TestCase):
    def test_banner_frames_allow_scripts_but_not_popups(self):
        client = app.test_client()
        host = 'https://www.snyderscriptorium.com'
        with patch.dict('os.environ', PUBLIC_BANNER_ADS='1'), patch.dict(app.config, MAIN_DOMAIN='snyderscriptorium.com'):
            for slot in ('desktop', 'mobile', 'rectangle'):
                reply = client.get('/api/banner-frame/' + slot, base_url=host,
                                   headers={'Sec-Fetch-Dest': 'iframe'})
                self.assertEqual(reply.status_code, 200)
                policy = reply.headers['Content-Security-Policy']
                self.assertEqual(policy.split(';', 1)[0], 'sandbox allow-scripts')
                self.assertIn("form-action 'none'", policy)
                self.assertIn("frame-ancestors 'self'", policy)
                self.assertEqual(reply.headers['Referrer-Policy'], 'no-referrer')
            self.assertEqual(client.get('/api/banner-frame/desktop', base_url=host).status_code, 404)
        script = (Path(app.static_folder) / 'public-banners.js').read_text()
        self.assertIn("frame.setAttribute('sandbox', 'allow-scripts');", script)
        self.assertNotIn('allow-popups', script)
