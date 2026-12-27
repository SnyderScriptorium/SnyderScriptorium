"""Anonymous regular-visitor location and monthly-streak logic checks.

Run: python3 tests/test_analytics_regulars.py
"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import test_membership as shared
import analytics_dashboard_v3 as dash
from database import get_db
from analytics_dashboard_v3 import _build_regular_visitors


def main():
    recent = [
        {'visitor_key': 'private-key-a', 'viewed_at': '2026-12-20T00:00:00+00:00'},
        {'visitor_key': 'private-key-a', 'viewed_at': '2026-12-20T07:00:00+00:00'},
        {'visitor_key': 'private-key-a', 'viewed_at': '2026-12-21T00:00:00+00:00'},
        {'visitor_key': 'private-key-a', 'viewed_at': '2026-12-21T07:00:00+00:00'},
        {'visitor_key': 'private-key-b', 'viewed_at': '2026-12-20T00:00:00+00:00'},
        {'visitor_key': 'private-key-b', 'viewed_at': '2026-12-20T01:00:00+00:00'},
        {'visitor_key': 'private-key-b', 'viewed_at': '2026-12-20T02:00:00+00:00'},
        {'visitor_key': 'private-key-b', 'viewed_at': '2026-12-20T03:00:00+00:00'},
        {'visitor_key': 'private-key-c', 'viewed_at': '2026-12-20T00:00:00+00:00'},
        {'visitor_key': 'private-key-c', 'viewed_at': '2026-12-20T07:00:00+00:00'},
        {'visitor_key': 'private-key-c', 'viewed_at': '2026-12-21T00:00:00+00:00'},
        {'visitor_key': 'private-key-c', 'viewed_at': '2026-12-21T07:00:00+00:00'},
    ]
    history = []
    for month in range(8, 13):
        history.append({
            'visitor_key': 'private-key-a',
            'viewed_at': f'2026-{month:02d}-12T12:00:00+00:00',
            'country': 'US' if month == 12 else '',
            'region': 'PA' if month == 12 else '',
        })
    history.append({
        'visitor_key': 'private-key-c',
        'viewed_at': '2026-12-21T07:00:00+00:00',
        'country': '',
        'region': '',
    })

    result = _build_regular_visitors(recent, history)
    assert len(result) == 2, result
    located = next(row for row in result if row['country'] == 'US')
    unknown = next(row for row in result if not row['country'])
    assert located['region'] == 'PA', located
    assert located['longest_month_streak'] == 5, located
    assert located['streak_range'] == 'Aug-Dec 2026', located
    assert unknown['longest_month_streak'] == 1, unknown
    assert all('visitor_key' not in row for row in result), result
    assert 'private-key-a' not in repr(result) and 'private-key-c' not in repr(result), result
    test_report_returns_aggregate_regular_details()
    print('all anonymous regular-visitor checks passed')


def test_report_returns_aggregate_regular_details():
    key = 'regular-integration-private-key'
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    current_month = now.year * 12 + now.month - 1
    month_visits = []
    for index in range(current_month - 4, current_month + 1):
        year, month_zero = divmod(index, 12)
        month_visits.append(datetime(year, month_zero + 1, 1, 12, tzinfo=timezone.utc))
    recent_visits = [now - timedelta(days=4), now - timedelta(days=3), now - timedelta(days=2), now - timedelta(days=1)]
    c = get_db()
    try:
        for dt in month_visits:
            c.execute(
                'INSERT INTO page_views(path, viewed_at, visitor_key, country, region, is_bot) VALUES (?, ?, ?, ?, ?, 0)',
                ('/regular-test', dt.isoformat(), key, '', ''),
            )
        for dt in recent_visits:
            place = ('US', 'PA') if dt == recent_visits[-1] else ('', '')
            c.execute(
                'INSERT INTO page_views(path, viewed_at, visitor_key, country, region, is_bot) VALUES (?, ?, ?, ?, ?, 0)',
                ('/regular-test', dt.isoformat(), key, place[0], place[1]),
            )
        c.commit()
    finally:
        c.close()
    try:
        data = dash._report_uncached('all', 1, 1, None)
        visitor = next(row for row in data['regular_visitors'] if row['country'] == 'US' and row['region'] == 'PA')
        assert visitor['longest_month_streak'] == 5, visitor
        assert visitor['streak_range'].endswith(str(now.year)), visitor
        assert 'visitor_key' not in visitor and key not in repr(visitor), visitor
    finally:
        c = get_db()
        try:
            c.execute('DELETE FROM page_views WHERE visitor_key = ?', (key,))
            c.commit()
        finally:
            c.close()


if __name__ == '__main__':
    main()
