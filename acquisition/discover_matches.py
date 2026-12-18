#!/usr/bin/env python3
"""Discover a season catalog from JSON responses captured in an offline HAR.

The caller supplies fetch(path); this module does not replay provider API requests.
"""
from __future__ import annotations

import argparse
import base64
import csv
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
MAX_PAGES = 100


def endpoint_seasons(tournament_id: int) -> str:
    return f"/unique-tournament/{tournament_id}/seasons"


def endpoint_rounds(tournament_id: int, season_id: int) -> str:
    return f"/unique-tournament/{tournament_id}/season/{season_id}/rounds"


def endpoint_round_events(tournament_id: int, season_id: int, round_info: Mapping[str, Any]) -> str:
    path = f"/unique-tournament/{tournament_id}/season/{season_id}/events/round/{round_info['round']}"
    slug = round_info.get("slug")
    return f"{path}/slug/{slug}" if slug else path


def endpoint_season_page(tournament_id: int, season_id: int, kind: str, page: int) -> str:
    if kind not in {"last", "next"}:
        raise ValueError(f"unsupported event page: {kind}")
    return f"/unique-tournament/{tournament_id}/season/{season_id}/events/{kind}/{page}"


class MissingResponse(ValueError):
    pass


def har_fetch(path: Path | list[Path]):
    """Index successful, unambiguous SofaScore GET responses; never access the network."""
    paths = [path] if isinstance(path, Path) else path
    responses: dict[str, Any] = {}
    entries = (entry for item in paths for entry in json.loads(item.read_text(encoding="utf-8"))["log"]["entries"])
    for entry in entries:
        request, response = entry["request"], entry["response"]
        url = urlsplit(request["url"])
        if (url.hostname not in {"sofascore.com", "www.sofascore.com"} or
                not url.path.startswith("/api/v1/") or request.get("method") != "GET" or
                response.get("status") != 200 or url.query):
            continue
        content = response.get("content", {})
        body = content.get("text")
        if body is None:
            continue
        try:
            if content.get("encoding") == "base64":
                body = base64.b64decode(body, validate=True).decode("utf-8")
            payload = json.loads(body)
        except (ValueError, UnicodeError):
            continue
        key = url.path[len("/api/v1"):]
        if key in responses and responses[key] != payload:
            raise ValueError(f"conflicting HAR responses for {key}")
        responses[key] = payload

    def fetch(route: str) -> Any:
        if route not in responses:
            raise MissingResponse(f"missing captured response: {route}")
        return responses[route]
    return fetch


def _season_key(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value).strip().casefold()).replace("–", "-").replace("—", "-")
    match = re.fullmatch(r"(?:season\s+|temporada\s+)?(\d{4})\s*[/\-]\s*(\d{2}|\d{4})", text)
    if match:
        first, last = int(match[1]), int(match[2])
        if last < 100:
            last += (first // 100) * 100
            if last < first:
                last += 100
        return f"{first}/{last}"
    return text


def resolve_season(seasons: list[Mapping[str, Any]], requested: str) -> Mapping[str, Any]:
    if not isinstance(seasons, list) or any(not isinstance(s, Mapping) for s in seasons):
        raise ValueError("malformed seasons response")
    matches = [s for s in seasons if str(s.get("id")) == requested or
               any(s.get(k) is not None and _season_key(s[k]) == _season_key(requested)
                   for k in ("year", "name"))]
    if len(matches) != 1:
        raise ValueError(f"season {requested!r} resolved to {len(matches)} entries")
    _id(matches[0].get("id"), "season id")
    return matches[0]


def _id(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"invalid {label}: {value!r}")
    return value


def _object(value: Any, label: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"invalid {label}: expected object")
    return value


def _classify_stage(stage: Mapping[str, Any], round_info: Mapping[str, Any]) -> str:
    label = " ".join(str(data[k]) for data in (stage, round_info)
                     for k in ("name", "slug") if data.get(k) is not None).casefold().replace("-", " ")
    if re.search(r"\b(play\s*offs?|knock\s*out|quarter\s*finals?|semi\s*finals?|finals?|round of \d+)\b", label):
        return "playoffs"
    if re.search(r"\b(regular season|league phase|group stage|group [a-z0-9]+|liga regular)\b", label):
        return "regular"
    return "unknown"


def normalize(event: Mapping[str, Any], tournament: Mapping[str, Any], season: Mapping[str, Any],
              group: str | None = None, round_number: Any = None, source: str = "unknown",
              round_listing: Mapping[str, Any] | None = None) -> dict[str, Any]:
    event = _object(event, "event")
    event_tournament = _object(event.get("tournament"), "tournament")
    unique = _object(event_tournament.get("uniqueTournament"), "uniqueTournament")
    event_season = _object(event.get("season"), "season")
    event_round = _object(event.get("roundInfo"), "roundInfo")
    listing = _object(round_listing, "round listing")
    combined_round = {**listing, **event_round}
    requested_id = _id(tournament.get("id"), "requested competition id")
    season_id = _id(season.get("id"), "requested season id")
    match_id = _id(event.get("id"), "match id")
    for obj, key, expected, label in ((unique, "id", requested_id, "competition"),
                                       (event_season, "id", season_id, "season")):
        if key in obj and _id(obj[key], label + " id") != expected:
            raise ValueError(f"{label} mismatch for match {match_id}: {obj[key]} != {expected}")
    if "id" in event_tournament:
        _id(event_tournament["id"], "tournament id")
    def team(side: str) -> Mapping[str, Any]:
        obj = _object(event.get(side), side)
        if "id" in obj:
            _id(obj["id"], side + " id")
        return obj
    home, away = team("homeTeam"), team("awayTeam")
    scores = [_object(event.get(side), side) for side in ("homeScore", "awayScore")]
    for score in scores:
        value = score.get("current")
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise ValueError(f"invalid score: {value!r}")
    timestamp = event.get("startTimestamp")
    date = None
    if timestamp is not None:
        if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
            raise ValueError("invalid startTimestamp")
        try:
            date = datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")
        except (OverflowError, OSError, ValueError) as exc:
            raise ValueError("invalid startTimestamp") from exc
    round_no = combined_round.get("round", round_number)
    if round_no is not None and (isinstance(round_no, bool) or not isinstance(round_no, int) or round_no < 0):
        raise ValueError("invalid round")
    explicit_group = next((obj[k] for obj in (event_tournament, event_round, listing)
                           for k in ("groupName", "group") if obj.get(k) is not None), None)
    if explicit_group is not None and not isinstance(explicit_group, str):
        raise ValueError("invalid group label")
    if explicit_group is None and isinstance(event_tournament.get("name"), str):
        match = re.search(r"\bgroup\s+([a-z0-9]+)\b", event_tournament["name"], re.I)
        explicit_group = match.group(0) if match else None
    stage_type = _classify_stage(event_tournament, combined_round)
    status = _object(event.get("status"), "status")
    return {
        "match_id": match_id, "competition_id": requested_id,
        "competition_name": unique.get("name", tournament.get("name")),
        "competition_slug": unique.get("slug", tournament.get("slug")),
        "tournament_id": event_tournament.get("id"), "unique_tournament_id": unique.get("id"),
        "season_id": season_id, "season_name": event_season.get("name") or season.get("name") or season.get("year"),
        "requested_group": group, "group": explicit_group,
        "group_status": "known" if explicit_group is not None else "unknown",
        "round": round_no, "round_status": "known" if round_no is not None else "unknown",
        "round_name": combined_round.get("name"), "round_slug": combined_round.get("slug"),
        "stage_type": stage_type, "stage_status": "known" if stage_type != "unknown" else "unknown",
        "date_utc": date, "home_team_id": home.get("id"), "home_team_name": home.get("name"),
        "away_team_id": away.get("id"), "away_team_name": away.get("name"),
        "home_score": scores[0].get("current"), "away_score": scores[1].get("current"),
        "status": dict(status), "url": None, "url_status": "pending_resolution", "source": source,
        "source_metadata": {"tournament": dict(event_tournament), "season": dict(event_season),
                            "roundInfo": dict(event_round), "round_listing": dict(listing),
                            "season_listing": dict(season), "event": dict(event)},
    }


def validate(row: Mapping[str, Any]) -> None:
    for key in ("match_id", "competition_id", "season_id"):
        _id(row.get(key), key)
    if row.get("date_utc") is not None:
        datetime.fromisoformat(row["date_utc"].replace("Z", "+00:00"))


def deduplicate(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove only byte-equivalent observations; preserve conflicting records and provenance."""
    seen, result = set(), []
    for row in rows:
        validate(row)
        key = json.dumps(row, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            result.append(row)
    return sorted(result, key=lambda r: (r.get("date_utc") or "", r["match_id"], r["source"]))


def acquire(fetch: Any, tournament_id: int, tournament: Mapping[str, Any], season: Mapping[str, Any],
            group: str | None = None, max_pages: int = MAX_PAGES,
            report: dict[str, Any] | None = None, allow_partial: bool = False) -> list[dict[str, Any]]:
    _id(tournament_id, "tournament id")
    if _id(tournament.get("id"), "requested competition id") != tournament_id:
        raise ValueError("requested competition mismatch")
    sid = _id(season.get("id"), "season id")
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
        raise ValueError("max_pages must be positive")
    rounds_path = endpoint_rounds(tournament_id, sid)
    data = fetch(rounds_path)
    if not isinstance(data, Mapping) or not isinstance(data.get("rounds"), list):
        raise ValueError(f"malformed rounds response: {rounds_path}")
    rounds = data["rounds"]
    found = []
    coverage = []
    missing = []
    incomplete = []
    def add_events(data: Any, path: str, listing: Mapping[str, Any] | None = None) -> list:
        if not isinstance(data, Mapping) or not isinstance(data.get("events"), list):
            raise ValueError(f"malformed events response: {path}")
        for event in data["events"]:
            if not isinstance(event, Mapping):
                raise ValueError(f"malformed event: {path}")
            found.append(normalize(event, tournament, season, group, source=path, round_listing=listing))
        return data["events"]
    if rounds:
        paths = set()
        for listing in rounds:
            if not isinstance(listing, Mapping) or isinstance(listing.get("round"), bool) or not isinstance(listing.get("round"), int) or listing["round"] < 0:
                raise ValueError("malformed round listing")
            slug = listing.get("slug")
            if slug is not None and (not isinstance(slug, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", slug)):
                raise ValueError("malformed round slug")
            path = endpoint_round_events(tournament_id, sid, listing)
            if path in paths:
                raise ValueError(f"repeated round endpoint: {path}")
            paths.add(path)
            try:
                payload = fetch(path)
            except MissingResponse:
                if not allow_partial:
                    raise
                missing.append(path)
                continue
            events = add_events(payload, path, listing)
            if payload.get("hasNextPage") is True:
                if not allow_partial:
                    raise ValueError(f"incomplete round response: {path}")
                incomplete.append(path)
            elif "hasNextPage" in payload and not isinstance(payload["hasNextPage"], bool):
                raise ValueError(f"malformed pagination response: {path}")
            coverage.append({"path": path, "round": dict(listing), "observations": len(events)})
    else:
        for kind in ("last", "next"):
            seen = set()
            for page in range(max_pages):
                path = endpoint_season_page(tournament_id, sid, kind, page)
                try:
                    data = fetch(path)
                except MissingResponse:
                    if not allow_partial:
                        raise
                    missing.append(path)
                    break
                if not isinstance(data, Mapping) or not isinstance(data.get("hasNextPage"), bool):
                    raise ValueError(f"malformed pagination response: {path}")
                events = add_events(data, path)
                coverage.append({"path": path, "observations": len(events)})
                signature = json.dumps(events, sort_keys=True, ensure_ascii=False)
                if signature in seen:
                    raise ValueError(f"repeated page: {path}")
                seen.add(signature)
                if not data["hasNextPage"]:
                    break
                if not events:
                    raise ValueError(f"empty page with continuation: {path}")
            else:
                raise ValueError(f"pagination limit reached: {kind} ({max_pages})")
    if report is not None:
        report.update({"capture_status": "partial" if missing or incomplete else "complete",
                       "missing_endpoints": missing, "incomplete_endpoints": incomplete,
                       "method": "rounds" if rounds else "pages", "endpoints": coverage,
                       "acquisition_status": "completed" if found else "empty",
                       "coverage_note": "Capture completeness covers listed endpoints only; provider and season completeness remain unverified."})
    return found


FIELDS = ["match_id", "competition_id", "competition_name", "competition_slug", "tournament_id", "unique_tournament_id",
          "season_id", "season_name", "requested_group", "group", "group_status", "round", "round_status", "round_name",
          "round_slug", "stage_type", "stage_status", "date_utc", "home_team_id", "home_team_name", "away_team_id",
          "away_team_name", "home_score", "away_score", "status", "url", "url_status", "source", "source_metadata"]


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_id: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        by_id.setdefault(row["match_id"], []).append(row)
    conflicts = {}
    ignored = {"source", "source_metadata"}
    for match_id, observations in by_id.items():
        fields = [key for key in FIELDS if key not in ignored and
                  len({json.dumps(r.get(key), sort_keys=True, ensure_ascii=False) for r in observations}) > 1]
        if len({json.dumps(r["source_metadata"]["event"], sort_keys=True, ensure_ascii=False) for r in observations}) > 1:
            fields.append("source_metadata.event")
        if fields:
            conflicts[str(match_id)] = fields
    unknown = {key: sum(row.get(key) is None for row in rows) for key in
               ("group", "round", "date_utc", "home_team_id", "away_team_id", "home_score", "away_score", "url")}
    unknown["stage_type"] = sum(row["stage_type"] == "unknown" for row in rows)
    return {"observations": len(rows), "unique_matches": len(by_id),
            "duplicate_observations": sum(len(v) - 1 for v in by_id.values()),
            "conflicts": conflicts, "unknown_fields": unknown,
            "group_discrepancies": [r["match_id"] for r in rows if r["requested_group"] is not None
                                    and r["group"] is not None and r["requested_group"].casefold().strip() != r["group"].casefold().strip()],
            "round_coverage": {str(k): v for k, v in sorted(Counter(r["round"] for r in rows if r["round"] is not None).items())},
            "round_unknown_observations": sum(r["round"] is None for r in rows),
            "coverage_note": "Observed rounds only; completeness and expected rounds require independent evidence."}


def export(rows: list[dict[str, Any]], base: Path, summary: Mapping[str, Any] | None = None) -> None:
    base.parent.mkdir(parents=True, exist_ok=True)
    base.with_suffix(".json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    base.with_suffix(".summary.json").write_text(json.dumps(summary if summary is not None else summarize(rows), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with base.with_suffix(".csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows({**row, **{k: json.dumps(row[k], ensure_ascii=False) for k in ("status", "source_metadata")}} for row in rows)


def attach_links(rows: list[dict[str, Any]], path: Path | list[Path]) -> None:
    from urllib.parse import urlsplit
    paths = [path] if isinstance(path, Path) else path
    all_links = [json.loads(item.read_text(encoding="utf-8")) for item in paths]
    if any(not isinstance(links, list) for links in all_links):
        raise ValueError("invalid links file")
    by_id: dict[int, str] = {}
    for link in (link for links in all_links for link in links):
        if not isinstance(link, str):
            raise ValueError("invalid match URL")
        url = urlsplit(link)
        match = re.fullmatch(r"id:([1-9][0-9]*)", url.fragment)
        if (url.scheme != "https" or url.hostname not in {"sofascore.com", "www.sofascore.com"}
                or url.query or not re.fullmatch(r"/(?:[\w-]+/)*football/match/[^/]+/[^/]+", url.path) or not match):
            raise ValueError(f"invalid match URL: {link}")
        match_id = int(match[1])
        if match_id in by_id and by_id[match_id] != link:
            raise ValueError(f"conflicting URLs for match {match_id}")
        by_id[match_id] = link
    for row in rows:
        if row["match_id"] in by_id:
            row["url"] = by_id[row["match_id"]]
            row["url_status"] = "observed"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tournament-id", type=int, required=True)
    parser.add_argument("--season", required=True, help="season id, year or name")
    parser.add_argument("--allow-partial", action="store_true", help="export captured endpoints even if listed endpoints are missing")
    parser.add_argument("--links", type=Path, action="append", help="observed match URLs from collect_catalog")
    parser.add_argument("--group", help="requested group label (not evidence of membership)")
    parser.add_argument("--har", type=Path, action="append", required=True, help="offline HAR with captured listing responses")
    parser.add_argument("--max-pages", type=int, default=MAX_PAGES)
    parser.add_argument("--output", type=Path, default=ROOT / "data/catalogs/matches")
    args = parser.parse_args(argv)
    try:
        fetch = har_fetch(args.har)
        try:
            seasons_data = fetch(endpoint_seasons(args.tournament_id))
        except MissingResponse:
            if not re.fullmatch(r"[1-9][0-9]*", args.season):
                raise ValueError("season listing missing; provide an explicit numeric season id")
            season = {"id": int(args.season)}
            explicit_identity = True
        else:
            if not isinstance(seasons_data, Mapping):
                raise ValueError("malformed seasons response")
            season = resolve_season(seasons_data.get("seasons"), args.season)
            explicit_identity = False
        acquisition_report: dict[str, Any] = {}
        observations = acquire(fetch, args.tournament_id, {"id": args.tournament_id}, season, args.group, args.max_pages, acquisition_report, args.allow_partial)
        if explicit_identity:
            evidence = [r for r in observations if r["source_metadata"]["tournament"].get("uniqueTournament", {}).get("id") == args.tournament_id
                        and r["source_metadata"]["season"].get("id") == season["id"]]
            if not evidence:
                raise ValueError("explicit season and competition lack matching event metadata")
        if args.links:
            attach_links(observations, args.links)
        rows = deduplicate(observations)
        summary = summarize(observations)
        summary["exact_duplicates_removed"] = len(observations) - len(rows)
        acquisition_report["season_resolution"] = "event_metadata" if explicit_identity else "season_listing"
        summary["acquisition"] = acquisition_report
        export(rows, args.output, summary)
        print(f"Exported {len(rows)} observations ({summary['unique_matches']} matches); coverage: {args.output}.summary.json")
        return 0
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.exit(2, f"discovery failed: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
