from unittest.mock import patch
import unittest
from test_membership_pause import app, database


class LibraryUnpublishTests(unittest.TestCase):
    def setUp(self):
        conn = database.get_db()
        # Emulate a legacy public fiction row that predates the current DB trigger.
        conn.execute("DROP TRIGGER IF EXISTS trg_force_kw_members_access_insert")
        self.ids = []
        for title, category in [('LanternFable', 'kw_short_stories'), ('LanternReport', 'journalism')]:
            new_id = conn.execute('INSERT INTO published_posts (title,category,category_name,content,date_published,access_level) VALUES (?,?,?,?,?,?)', (title, category, category, 'Lantern shared phrase', '2026-12-11','public')).lastrowid
            self.ids.append(new_id)
        conn.commit()
        conn.close()

    def test_hide_only_writing_and_reopen_without_destroying_originals(self):
        fiction, journal = self.ids
        with app.test_client() as client:
            for origin in ('https://www.snyderscriptorium.com', 'https://www.kwsnyderwriting.com'):
                with patch.dict('os.environ', WRITING_LIBRARY_PUBLICATION='unpublished', WRITING_MEMBERSHIP_SIGNUPS='open'):
                    if 'kwsnyderwriting.com' in origin:
                        self.assertEqual(client.get('/', base_url=origin).status_code, 410)
                    for path in ('/kwsnyderwriting', '/kwsnyderwriting/post/1', '/kwsnyderwriting/poems', '/kwsnyderwriting/novel/1', '/kwsnyderwriting/novel/1/chapter/1', f'/blog/post/{fiction}'):
                        resp = client.get(path, base_url=origin)
                        self.assertEqual(resp.status_code, 410, path)
                        self.assertIn('no-store', resp.headers['Cache-Control'])
                        self.assertEqual(resp.headers['X-Robots-Tag'], 'noindex')
                    search = client.get('/search?q=Lantern', base_url=origin)
                    self.assertNotIn(b'LanternFable', search.data)
                    self.assertIn(b'LanternReport', search.data)
                    self.assertEqual(client.get(f'/blog/post/{journal}', base_url=origin).status_code, 200)
                    self.assertNotIn(f'/blog/post/{fiction}<'.encode(), client.get('/sitemap-blog.xml', base_url=origin).data)
                    self.assertNotIn(b'/kwsnyderwriting', client.get('/sitemap-pages.xml', base_url=origin).data)
                    for path in ('/kwsnyderwriting/membership', '/membership-terms', '/kwsnyderwriting/login'):
                        closed = client.get(path, base_url=origin)
                        self.assertEqual(closed.status_code, 410, path)
                        self.assertNotIn(b'front-signin-email', closed.data)
                        self.assertNotIn(b'href="/kwsnyderwriting/membership', closed.data)
                    self.assertEqual(client.post('/kwsnyderwriting/novel/1/chapter/1/feedback', base_url=origin).status_code, 410)
                with patch.dict('os.environ', WRITING_LIBRARY_PUBLICATION='published'):
                    self.assertIn(b'LanternFable', client.get(f'/blog/post/{fiction}', base_url=origin).data)
