"""Temporary storefront removal checks using the shared throwaway test DB.

Run: python3 tests/test_store_temporary_hide.py
"""
import os
import sys
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_membership as shared
import store

client = shared.app.test_client()
FIXTURE_SLUG = 'store-hidden-fixture-20261226'


def check(label, condition, detail=''):
    if not condition:
        raise AssertionError(label + (': ' + str(detail) if detail else ''))
    print('PASS:', label)


def count_rows(table):
    c = shared.conn()
    try:
        return int(dict(c.execute('SELECT COUNT(*) AS n FROM ' + table).fetchone())['n'])
    finally:
        c.close()


def main():
    original = store.STORE_VISIBLE
    product_id = None
    order_id = None
    try:
        c = shared.conn()
        try:
            row = c.execute(
                'INSERT INTO store_products (title, slug, status, date_created, date_updated) '
                'VALUES (?, ?, ?, ?, ?) RETURNING id',
                ('Hidden fixture book', FIXTURE_SLUG, 'active', '12/26/2026', '12/26/2026'),
            ).fetchone()
            product_id = row['id']
            row = c.execute(
                'INSERT INTO store_orders (date_created, date_updated, total_cents) '
                'VALUES (?, ?, ?) RETURNING id',
                ('12/26/2026', '12/26/2026', 1234),
            ).fetchone()
            order_id = row['id']
            c.commit()
        finally:
            c.close()

        products_before = count_rows('store_products')
        orders_before = count_rows('store_orders')
        store.STORE_VISIBLE = False

        home = client.get('/')
        html = home.get_data(as_text=True).lower()
        check('homepage still loads', home.status_code == 200, home.status_code)
        for phrase in ('bookstore', 'browse books', 'on the shelf', 'new books', 'cart'):
            check('homepage hides ' + phrase, phrase not in html)
        check('homepage keeps book reviews', 'book reviews' in html)
        check('homepage keeps writing services', 'writing services' in html)

        for path in ('/store', '/store/cart', '/store/book/' + FIXTURE_SLUG):
            response = client.get(path, follow_redirects=False)
            check(path + ' does not serve storefront content', response.status_code in (302, 303))
            check(path + ' redirects to home', response.location is not None and urlparse(response.location).path == '/')

        for path in ('/api/store/products', '/api/store/cart'):
            response = client.get(path)
            check(path + ' is unavailable', response.status_code == 404)
        for path in ('/api/store/paypal/start-checkout', '/api/store/cart/checkout'):
            response = client.post(path, json={'product_id': product_id})
            check(path + ' cannot start a new order', response.status_code == 404)

        return_page = client.get('/store/checkout/return?token=missing-fixture')
        cancel_page = client.get('/store/checkout/cancel?token=missing-fixture')
        check('existing PayPal return route remains available', return_page.status_code == 200)
        check('existing PayPal cancel route remains available', cancel_page.status_code == 200)
        check('checkout result sends the visitor home', 'Back to Home' in return_page.get_data(as_text=True))

        service_page = client.get('/services')
        check('Writing Services still loads', service_page.status_code == 200)

        search = client.get('/search?q=' + FIXTURE_SLUG)
        check('site search no longer lists store products', 'Hidden fixture book' not in search.get_data(as_text=True))
        sitemap = client.get('/sitemap.xml')
        sitemap_text = sitemap.get_data(as_text=True)
        check('sitemap no longer lists store URLs', '/store' not in sitemap_text and FIXTURE_SLUG not in sitemap_text)

        robots = client.get('/robots.txt')
        robots_text = robots.get_data(as_text=True)
        check('robots.txt lists all three current sitemaps',
              robots.status_code == 200 and all(path in robots_text for path in (
                  '/sitemap.xml', '/sitemap-blog.xml', '/sitemap-pages.xml')))
        key_response = client.get('/indexnow-key.txt')
        key_text = key_response.get_data(as_text=True).strip()
        check('IndexNow host key is served from the site root',
              key_response.status_code == 200 and len(key_text) == 32 and key_text.isalnum())

        check('books and orders remain in the database',
              count_rows('store_products') == products_before and count_rows('store_orders') == orders_before)
        shared.admin_session(client)
        admin_store = client.get('/admin/store')
        check('admin inventory manager remains available', admin_store.status_code == 200)
        admin_panel = client.get('/admin')
        check('admin Analytics template renders with the Regulars section',
              admin_panel.status_code == 200 and b'id="analyticsRegulars"' in admin_panel.data)
    finally:
        store.STORE_VISIBLE = original
        c = shared.conn()
        try:
            if order_id is not None:
                c.execute('DELETE FROM store_orders WHERE id = ?', (order_id,))
            if product_id is not None:
                c.execute('DELETE FROM store_products WHERE id = ?', (product_id,))
            c.commit()
        finally:
            c.close()


if __name__ == '__main__':
    main()
