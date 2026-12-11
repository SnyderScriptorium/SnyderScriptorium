import unittest
from unittest.mock import patch
from test_membership_pause import app


class LiteralFooterTests(unittest.TestCase):
    def test_exact_single_tag_on_requested_footers_only(self):
        host = 'https://www.snyderscriptorium.com'
        allow = ('/', '/blog', '/blog/bookreviews', '/blog/journalism', '/store')
        no_ads = ('/about', '/find-us', '/services', '/store/cart', '/contact', '/admin/login', '/kwsnyderwriting', '/kwsnyderwriting/membership')
        with patch.dict('os.environ', PUBLIC_BANNER_ADS='0'), app.test_client() as c:
            # An obsolete environment setting cannot suppress eligible literal banners.
            for width,size in [('1280', b"'width' : 728"), ('390', b"'width' : 320"), ('320', b"'width' : 320"), ('319', None), ('', None)]:
                for route in allow:
                    r=c.get(route, base_url=host, headers={'Sec-CH-Viewport-Width': width})
                    self.assertEqual(r.data.count(b'https://bauval.org/22/'), int(size is not None), (route,width))
                    self.assertIn('Sec-CH-Viewport-Width', r.headers['Vary'])
                    self.assertNotIn(b'document.write', r.data)
                    if size: self.assertIn(size,r.data)
                for route in no_ads:
                    self.assertNotIn(b'bauval.org', c.get(route,base_url=host,headers={'Sec-CH-Viewport-Width':width}).data)
            self.assertNotIn(b'bauval.org', c.get('/',base_url='https://www.kwsnyderwriting.com',headers={'Sec-CH-Viewport-Width':'1280'}).data)
