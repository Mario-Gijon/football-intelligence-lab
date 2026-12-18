import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from acquisition.collect_catalog import Capture, match_url, relevant, round_options, select_option
from acquisition.discover_matches import har_fetch


class CatalogCaptureTests(unittest.TestCase):
    def test_allowlist_and_sensitive_urls(self):
        base = 'https://www.sofascore.com/api/v1/unique-tournament/17073'
        self.assertTrue(relevant(base + '/seasons'))
        self.assertTrue(relevant(base + '/season/53271/events/round/1/slug/group-1'))
        for url in (base + '/seasons?token=secret', base + '/season/999/rounds',
                    base + '/season/53271/events/round/1/players',
                    'https://evil.example/api/v1/unique-tournament/17073/seasons'):
            self.assertFalse(relevant(url))

    def test_capture_is_sanitized_and_discoverable(self):
        c = Capture()
        url = 'https://www.sofascore.com/api/v1/unique-tournament/17073/seasons'
        c.add(url, 200, b'{"seasons":[{"id":53271}]}')
        c.add(url + '?secret=1', 200, b'{"private":true}')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'capture.har'
            c.save(path)
            self.assertEqual(har_fetch(path)('/unique-tournament/17073/seasons')['seasons'][0]['id'], 53271)
            self.assertNotIn('secret', path.read_text())
            self.assertNotIn('headers', path.read_text())

    def test_denial_and_conflict_stop(self):
        url = 'https://www.sofascore.com/api/v1/unique-tournament/17073/seasons'
        c = Capture(); c.add(url, 403, None)
        self.assertIn('403', c.stop)
        c = Capture(); c.add(url, 200, '{}'); c.add(url, 200, '{"x":1}')
        self.assertIn('Conflicting', c.stop)

    def test_match_links(self):
        self.assertEqual(match_url('/es-la/football/match/a-b/abc#id:123'),
                         'https://www.sofascore.com/es-la/football/match/a-b/abc#id:123')
        self.assertIsNone(match_url('https://evil.example/es-la/football/match/a-b/abc#id:123'))
        self.assertIsNone(match_url('/es-la/football/match/a-b/abc#id:invalid'))

    def test_existing_capture_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'capture.har'
            path.write_text('original')
            result = subprocess.run([sys.executable, 'acquisition/collect_catalog.py', '--out', str(path)], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_text(), 'original')


class SelectorRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ModuleNotFoundError as exc:
            if exc.name != 'playwright':
                raise
            raise unittest.SkipTest('Run with the catalog collector Playwright environment') from exc
        playwright = cls.enterClassContext(sync_playwright())
        cls.browser = playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_content("""
            <section role="tabpanel">
              <button role="combobox" aria-controls="_r_i_" aria-labelledby="_r_j_"
                      aria-haspopup="listbox" aria-expanded="false">Final</button>
            </section>
            <div id="portals">
              <ul id="other-list"><li role="option">Jornada 36</li></ul>
            </div>
            <script>
              const button = document.querySelector('button');
              button.onclick = () => {
                const list = document.createElement('ul');
                list.id = button.getAttribute('aria-controls');
                list.setAttribute('aria-labelledby', '_r_j_');
                list.innerHTML = `
                  <li role="option" aria-selected="true">Final</li>
                  <li role="option" aria-selected="false">Jornada 360</li>
                  <li role="option" aria-selected="false" hidden>Jornada 36</li>
                  <li role="option" aria-selected="false">Jornada 36</li>
                `;
                list.onclick = event => {
                  button.textContent = event.target.textContent;
                  button.setAttribute('aria-expanded', 'false');
                  list.remove();
                };
                document.querySelector('#portals').append(list);
                button.setAttribute('aria-expanded', 'true');
              };
            </script>
        """)
        self.combo = self.page.get_by_role('tabpanel').get_by_role('combobox')

    def test_selects_exact_visible_option_in_controlled_portal(self):
        self.combo.click()
        self.assertEqual(round_options(self.page, self.combo).all_inner_texts(),
                         ['Final', 'Jornada 360', 'Jornada 36'])
        select_option(self.page, self.combo, 'Jornada 36')
        self.assertEqual(self.combo.inner_text(), 'Jornada 36')
        self.assertEqual(self.combo.get_attribute('aria-expanded'), 'false')
        self.assertEqual(self.page.locator('ul[id="_r_i_"]').count(), 0)

    def test_rejects_missing_or_duplicate_exact_options(self):
        self.combo.click()
        with self.assertRaisesRegex(RuntimeError, '0 exact matches'):
            select_option(self.page, self.combo, 'Jornada 3')
        self.page.locator('ul[id="_r_i_"]').evaluate(
            """list => list.insertAdjacentHTML('beforeend', '<li role="option">Jornada 36</li>')""")
        with self.assertRaisesRegex(RuntimeError, '2 exact matches'):
            select_option(self.page, self.combo, 'Jornada 36')
        self.assertEqual(self.combo.inner_text(), 'Final')

    def test_rejects_missing_or_ambiguous_controlled_list(self):
        with self.assertRaisesRegex(RuntimeError, 'Round list unavailable or ambiguous'):
            round_options(self.page, self.combo)
        self.combo.click()
        self.page.locator('ul[id="_r_i_"]').evaluate('list => list.after(list.cloneNode(true))')
        with self.assertRaisesRegex(RuntimeError, 'Round list unavailable or ambiguous'):
            round_options(self.page, self.combo)


if __name__ == '__main__':
    unittest.main()
