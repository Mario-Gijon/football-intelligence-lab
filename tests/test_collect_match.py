import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from acquisition.collect_match import Collector, valid_match_url, visit_tabs


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.c = Collector('123')
        self.add('lineups', 200, {'home': {'players': [{'player': {'id': 1, 'name': 'A'}, 'position': 'F', 'statistics': {'minutesPlayed': 1}}, {'player': {'id': 2, 'name': 'B'}, 'position': 'G', 'statistics': {'minutesPlayed': 20}}]}})

    def add(self, route, status, payload=None):
        self.c.add('https://www.sofascore.com/api/v1/event/123/' + route, status, json.dumps(payload) if payload is not None else None)

    def test_partial_resources_and_no_shots(self):
        self.add('player/1/statistics', 200, {'statistics': {}})
        self.add('player/1/heatmap', 404)
        self.add('shotmap/player/1', 200, {'shotmap': []})
        self.c.visited.extend(['1', '2'])
        self.c.processed.append('1')
        self.c.incidents.append({'player': '2', 'cause': 'timeout'})
        coverage = self.c.coverage()
        p = coverage['players'][0]
        self.assertEqual(p['resources']['heatmap'], 'unavailable')
        self.assertEqual(p['resources']['shotmap'], 'obtained')
        self.assertEqual(p['resources']['rating-breakdown'], 'not_observed')
        self.assertEqual(p['resources']['goalkeeper-shotmap'], 'not_applicable')
        self.assertEqual(coverage['quality'], 'partial')
        self.assertEqual(coverage['resource_counts']['heatmap']['unavailable'], 1)
        self.assertEqual(self.c.observations[-2]['status'], 404)

    def test_denial_and_metadata(self):
        self.add('player/1/heatmap', 403)
        self.assertIn('403', self.c.stop)
        self.add('', 200, {'event': {'id': 999}})
        self.assertIn('metadata', self.c.stop)

    def test_preserve_partial_and_no_overwrite(self):
        self.add('player/1/statistics', 200, {'statistics': {}})
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'capture.zip'
            self.c.save(path)
            with zipfile.ZipFile(path) as z:
                self.assertIn('coverage.json', z.namelist())
                self.assertTrue(any(x.startswith('raw/') for x in z.namelist()))
            before = path.read_bytes()
            with self.assertRaises(FileExistsError):
                self.c.save(path)
            self.assertEqual(path.read_bytes(), before)

    def test_urls(self):
        base = 'https://www.sofascore.com/es-la/football/match/'
        self.assertTrue(valid_match_url(base + 'liverpool-fc-tottenham-hotspur/abc#id:123', '123'))
        self.assertFalse(valid_match_url(base + 'other/abc#id:124', '123'))
        self.assertFalse(valid_match_url('https://www.sofascore.com/player/a/123#id:123', '123'))
        self.assertFalse(valid_match_url('https://evil.com/es-la/football/match/a/b#id:123', '123'))

    def test_fragment_structure(self):
        base = 'https://www.sofascore.com/es-la/football/match/a/b#'
        for fragment in ('id:123', 'id:123,tab:statistics', 'tab:statistics,id:123'):
            with self.subTest(fragment=fragment):
                self.assertTrue(valid_match_url(base + fragment, '123'))
        for fragment in ('id:124', 'id:124,tab:statistics', 'id:123,id:123',
                         'id:123,id:124', 'id:123,tab:statistics,id:124',
                         'id:123,tab:statistics,tab:lineups', 'id:123,tab:',
                         'id:123,tab:statistics:extra', 'id:123,other:123',
                         'id:123,,tab:statistics', 'id:123%2Cid:124'):
            with self.subTest(fragment=fragment):
                self.assertFalse(valid_match_url(base + fragment, '123'))

    def test_navigation_between_tabs_after_canonical_redirect(self):
        class Page:
            url = 'https://www.sofascore.com/football/match/old/slug#id:123'

            def wait_for_timeout(self, _):
                pass

        class Tab:
            def __init__(self, page, name):
                self.page, self.name = page, name

            def filter(self, **_):
                return self

            def count(self):
                return 1

            def click(self, **_):
                self.page.url = self.page.url.split('#')[0] + '#id:123,tab:' + self.name

        class Scope:
            def get_by_role(self, role, name):
                self_test.assertEqual(role, 'tab')
                return Tab(page, 'statistics' if name.fullmatch('Estadísticas') else 'lineups')

        self_test = self
        page = Page()
        checked = []

        def guard():
            checked.append(page.url)
            self.assertTrue(valid_match_url(page.url, '123'))

        guard()
        page.url = 'https://www.sofascore.com/es-la/football/match/canonical/slug#id:123'
        guard()
        self.assertEqual(visit_tabs(Scope(), page, guard, ['Estadísticas', 'Alineaciones']),
                         ['Estadísticas', 'Alineaciones'])
        self.assertTrue(any(url.endswith('#id:123,tab:statistics') for url in checked))
        self.assertTrue(any(url.endswith('#id:123,tab:lineups') for url in checked))

if __name__ == '__main__':
    unittest.main()
