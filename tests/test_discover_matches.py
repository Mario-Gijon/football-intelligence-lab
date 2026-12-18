import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from acquisition.discover_matches import (acquire, deduplicate, endpoint_round_events, endpoint_rounds,
    endpoint_season_page, export, har_fetch, normalize, resolve_season, summarize)


class CatalogTests(unittest.TestCase):
    tournament = {"id": 1, "name": "League"}
    season = {"id": 2, "name": "2023/24"}

    def event(self, i=3, **kwargs):
        return {"id": i, **kwargs}

    def fetch(self, data):
        def get(path):
            if path not in data:
                raise ValueError(f"missing captured response: {path}")
            return data[path]
        return get

    def page_data(self, last, next_):
        return {endpoint_rounds(1, 2): {"rounds": []},
                **{endpoint_season_page(1, 2, "last", i): x for i, x in enumerate(last)},
                **{endpoint_season_page(1, 2, "next", i): x for i, x in enumerate(next_)}}

    def test_season_variants_and_ambiguity(self):
        seasons = [{"id": 11, "year": "2023/24"}]
        self.assertEqual(resolve_season(seasons, "Temporada 2023 - 2024")["id"], 11)
        with self.assertRaises(ValueError):
            resolve_season(seasons + [{"id": 12, "name": "2023/2024"}], "2023/24")
        with self.assertRaises(ValueError):
            resolve_season(seasons, "2024/25")

    def test_round_acquisition_and_coverage(self):
        rounds = [{"round": 1, "name": "Regular season"}, {"round": 2, "slug": "playoffs", "name": "Playoffs"}, {"round": 3}]
        data = {endpoint_rounds(1, 2): {"rounds": rounds}}
        for listing, events in zip(rounds, [[self.event()], [self.event(4)], []]):
            data[endpoint_round_events(1, 2, listing)] = {"events": events}
        report = {}
        rows = acquire(self.fetch(data), 1, self.tournament, self.season, "Group A", report=report)
        self.assertEqual([x["stage_type"] for x in rows], ["regular", "playoffs"])
        self.assertIsNone(rows[0]["group"])
        self.assertEqual(rows[0]["requested_group"], "Group A")
        self.assertEqual(rows[0]["source_metadata"]["round_listing"], rounds[0])
        self.assertEqual(rows[0]["source"], endpoint_round_events(1, 2, rounds[0]))
        self.assertEqual([x["observations"] for x in report["endpoints"]], [1, 1, 0])

    def test_pages_and_empty_season(self):
        data = self.page_data([{"events": [self.event()], "hasNextPage": True},
                               {"events": [self.event(4)], "hasNextPage": False}],
                              [{"events": [], "hasNextPage": False}])
        report = {}
        rows = acquire(self.fetch(data), 1, self.tournament, self.season, report=report)
        self.assertEqual(len(rows), 2)
        self.assertEqual(report["method"], "pages")
        empty = self.page_data([{"events": [], "hasNextPage": False}], [{"events": [], "hasNextPage": False}])
        self.assertEqual(acquire(self.fetch(empty), 1, self.tournament, self.season, report=report), [])
        self.assertEqual(report["acquisition_status"], "empty")
        del empty[endpoint_season_page(1, 2, "next", 0)]
        with self.assertRaisesRegex(ValueError, "missing captured"):
            acquire(self.fetch(empty), 1, self.tournament, self.season)

    def test_repeated_pages_and_limit(self):
        page = {"events": [self.event()], "hasNextPage": True}
        data = self.page_data([page, page], [])
        with self.assertRaisesRegex(ValueError, "repeated page"):
            acquire(self.fetch(data), 1, self.tournament, self.season)
        with self.assertRaisesRegex(ValueError, "limit"):
            acquire(self.fetch(data), 1, self.tournament, self.season, max_pages=1)

    def test_malformed_responses(self):
        for data in ({endpoint_rounds(1, 2): {}},
                     {endpoint_rounds(1, 2): {"rounds": [None]}},
                     self.page_data([{"events": [], "hasNextPage": "yes"}], []),
                     self.page_data([{"events": [None], "hasNextPage": False}], []),
                     self.page_data([{"events": [], "hasNextPage": True}], [])):
            with self.subTest(data=data), self.assertRaises(ValueError):
                acquire(self.fetch(data), 1, self.tournament, self.season)

    def test_competition_and_season_mismatch(self):
        for event in (self.event(tournament={"id": 20, "uniqueTournament": {"id": 9}}),
                      self.event(season={"id": 9})):
            with self.subTest(event=event), self.assertRaisesRegex(ValueError, "mismatch"):
                normalize(event, self.tournament, self.season)
        row = normalize(self.event(tournament={"id": 20, "uniqueTournament": {"id": 1}}, season={"id": 2}), self.tournament, self.season)
        self.assertEqual((row["tournament_id"], row["unique_tournament_id"]), (20, 1))

    def test_classification_group_status_scores_and_url(self):
        event = self.event(tournament={"name": "Group A"}, roundInfo={"round": 4},
                           homeScore={"current": 0}, status={"type": "postponed", "code": 60})
        row = normalize(event, self.tournament, self.season)
        self.assertEqual(row["group"], "Group A")
        self.assertEqual(row["stage_type"], "regular")
        self.assertEqual(row["home_score"], 0)
        self.assertIsNone(row["away_score"])
        self.assertEqual(row["status"]["code"], 60)
        self.assertIsNone(row["url"])
        self.assertEqual(row["url_status"], "pending_resolution")
        self.assertEqual(normalize(self.event(roundInfo={"round": 3}), self.tournament, self.season)["stage_type"], "unknown")
        self.assertEqual(normalize(self.event(roundInfo={"name": "Semi-finals"}), self.tournament, self.season)["stage_type"], "playoffs")

    def test_duplicates_conflicts_and_export(self):
        a = normalize(self.event(homeScore={"current": 0}), self.tournament, self.season, source="first")
        b = normalize(self.event(homeScore={"current": 1}), self.tournament, self.season, source="second")
        summary = summarize([a, a, b])
        self.assertEqual(summary["duplicate_observations"], 2)
        self.assertIn("home_score", summary["conflicts"]["3"])
        rows = deduplicate([a, a, b])
        self.assertEqual(len(rows), 2)
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "catalog"
            export(rows, base, summary)
            self.assertEqual(len(json.loads(base.with_suffix(".json").read_text())), 2)
            self.assertEqual(json.loads(base.with_suffix(".summary.json").read_text())["unique_matches"], 1)
            with base.with_suffix(".csv").open() as f:
                csv_rows = list(csv.DictReader(f))
            self.assertEqual([r["home_score"] for r in csv_rows], ["0", "1"])
            self.assertEqual(json.loads(csv_rows[0]["status"]), {})

    def test_acquire_conflicting_duplicates_and_wrong_identity(self):
        listing = {"round": 1}
        path = endpoint_round_events(1, 2, listing)
        data = {endpoint_rounds(1, 2): {"rounds": [listing]}, path: {"events": [
            self.event(homeScore={"current": 0}), self.event(homeScore={"current": 1})]}}
        rows = acquire(self.fetch(data), 1, self.tournament, self.season)
        self.assertEqual(len(deduplicate(rows)), 2)
        self.assertIn("home_score", summarize(rows)["conflicts"]["3"])
        for extra in ({"season": {"id": 88}}, {"tournament": {"uniqueTournament": {"id": 99}}}):
            data[path] = {"events": [self.event(**extra)]}
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "mismatch"):
                acquire(self.fetch(data), 1, self.tournament, self.season)

    def test_cli_with_offline_har(self):
        listing = {"round": 1, "name": "Regular season"}
        payloads = {"/unique-tournament/1/seasons": {"seasons": [self.season]},
                    endpoint_rounds(1, 2): {"rounds": [listing]},
                    endpoint_round_events(1, 2, listing): {"events": [self.event()]}}
        entries = [{"request": {"url": "https://www.sofascore.com/api/v1" + path, "method": "GET"},
                    "response": {"status": 200, "content": {"text": json.dumps(payload)}}}
                   for path, payload in payloads.items()]
        with tempfile.TemporaryDirectory() as d:
            har, base = Path(d) / "input.har", Path(d) / "catalog"
            har.write_text(json.dumps({"log": {"entries": entries}}))
            script = Path(__file__).resolve().parents[1] / "acquisition" / "discover_matches.py"
            result = subprocess.run([sys.executable, str(script), "--har", str(har), "--tournament-id", "1",
                                     "--season", "2023/2024", "--output", str(base)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(base.with_suffix(".json").read_text())[0]["match_id"], 3)
            self.assertEqual(json.loads(base.with_suffix(".summary.json").read_text())["acquisition"]["method"], "rounds")

    def test_cli_partial_explicit_identity_and_links(self):
        listing = {"round": 1}
        event = self.event(tournament={"id": 20, "name": "Group 1", "uniqueTournament": {"id": 1}},
                           season={"id": 2}, roundInfo={"round": 1})
        payloads = {endpoint_rounds(1, 2): {"rounds": [listing, {"round": 2}]},
                    endpoint_round_events(1, 2, listing): {"events": [event], "hasNextPage": False}}
        def entries():
            return [{"request": {"url": "https://www.sofascore.com/api/v1" + path, "method": "GET"},
                     "response": {"status": 200, "content": {"text": json.dumps(payload)}}}
                    for path, payload in payloads.items()]
        with tempfile.TemporaryDirectory() as d:
            har, base, links = Path(d) / "input.har", Path(d) / "catalog", Path(d) / "links.json"
            har.write_text(json.dumps({"log": {"entries": entries()}}))
            links.write_text(json.dumps(["https://www.sofascore.com/football/match/a/b#id:3"]))
            script = Path(__file__).resolve().parents[1] / "acquisition" / "discover_matches.py"
            cmd = [sys.executable, str(script), "--har", str(har), "--tournament-id", "1",
                   "--season", "2", "--output", str(base), "--links", str(links)]
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            result = subprocess.run(cmd + ["--allow-partial"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            row = json.loads(base.with_suffix(".json").read_text())[0]
            self.assertEqual((row["group"], row["stage_type"], row["url_status"]), ("Group 1", "regular", "observed"))
            report = json.loads(base.with_suffix(".summary.json").read_text())["acquisition"]
            self.assertEqual(report["capture_status"], "partial")
            self.assertEqual(len(report["missing_endpoints"]), 1)
            with base.with_suffix(".csv").open() as f:
                self.assertEqual(next(csv.DictReader(f))["url"], row["url"])
            event["season"]["id"] = 9
            har.write_text(json.dumps({"log": {"entries": entries()}}))
            self.assertNotEqual(subprocess.run(cmd + ["--allow-partial"], capture_output=True).returncode, 0)
            del event["season"]["id"]
            har.write_text(json.dumps({"log": {"entries": entries()}}))
            self.assertNotEqual(subprocess.run(cmd + ["--allow-partial"], capture_output=True).returncode, 0)

    def test_round_incomplete_and_complete_capture(self):
        from acquisition.discover_matches import MissingResponse
        listing = {"round": 1}
        path = endpoint_round_events(1, 2, listing)
        data = {endpoint_rounds(1, 2): {"rounds": [listing]}, path: {"events": [self.event()], "hasNextPage": True}}
        with self.assertRaisesRegex(ValueError, "incomplete round"):
            acquire(self.fetch(data), 1, self.tournament, self.season)
        report = {}
        acquire(self.fetch(data), 1, self.tournament, self.season, report=report, allow_partial=True)
        self.assertEqual(report["capture_status"], "partial")
        data[path]["hasNextPage"] = False
        acquire(self.fetch(data), 1, self.tournament, self.season, report=report)
        self.assertEqual(report["capture_status"], "complete")

    def test_invalid_identifiers(self):
        for value in (True, 0, "3", -1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize(self.event(value), self.tournament, self.season)

    def test_har_fetch(self):
        def entry(body):
            return {"request": {"url": "https://www.sofascore.com/api/v1/example", "method": "GET"},
                    "response": {"status": 200, "content": {"text": json.dumps(body)}}}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "capture.har"
            path.write_text(json.dumps({"log": {"entries": [entry({"events": []})]}}))
            self.assertEqual(har_fetch(path)("/example"), {"events": []})
            with self.assertRaisesRegex(ValueError, "missing captured"):
                har_fetch(path)("/missing")
            path.write_text(json.dumps({"log": {"entries": [entry({}), entry({"events": []})]}}))
            with self.assertRaisesRegex(ValueError, "conflicting"):
                har_fetch(path)


if __name__ == "__main__":
    unittest.main()

class MergeRegressionTests(unittest.TestCase):
    def test_merge_hars_and_conflicts(self):
        from acquisition.discover_matches import har_fetch
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / 'a.har', Path(d) / 'b.har'
            def write(path, entries):
                path.write_text(json.dumps({'log': {'entries': [{'request': {'url': 'https://www.sofascore.com/api/v1/' + k, 'method': 'GET'}, 'response': {'status': 200, 'content': {'text': json.dumps(v)}}} for k, v in entries]}}))
            write(a, [('one', {'x': 1})])
            write(b, [('one', {'x': 1}), ('two', {'x': 2})])
            fetch = har_fetch([a, b])
            self.assertEqual(fetch('/one'), {'x': 1})
            self.assertEqual(fetch('/two'), {'x': 2})
            write(b, [('one', {'x': 3})])
            with self.assertRaisesRegex(ValueError, 'conflicting HAR'):
                har_fetch([a, b])

    def test_merge_links_checks_all_files(self):
        from acquisition.discover_matches import attach_links
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / 'a.json', Path(d) / 'b.json'
            url = 'https://www.sofascore.com/es/football/match/a-b/abc#id:123'
            a.write_text(json.dumps([url])); b.write_text(json.dumps([url]))
            rows = [{'match_id': 123, 'url': None, 'url_status': 'pending_resolution'}]
            attach_links(rows, [a, b])
            self.assertEqual(rows[0]['url'], url)
            b.write_text(json.dumps([url.replace('/a-b/', '/c-d/')]))
            with self.assertRaisesRegex(ValueError, 'conflicting URLs'):
                attach_links(rows, [a, b])
