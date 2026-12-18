#!/usr/bin/env python3
"""Collect football match JSON via permitted UI navigation, or import an offline HAR.
No API replay, challenge solving, fingerprint alteration or access-denial retries.
"""
import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT = "https://www.sofascore.com/es-la/football/match/real-jaen-real-zaragoza/pgbsQgb#id:16599709"
DENIED = {401, 403, 429}
KINDS = ("statistics", "heatmap", "rating-breakdown", "shotmap", "goalkeeper-shotmap")


class Collector:
    def __init__(self, match):
        self.match = str(match)
        self.prefix = f"/api/v1/event/{self.match}"
        self.observations = []
        self.raw = {}
        self.latest = {}
        self.stop = None
        self.visited = []
        self.processed = []
        self.incidents = []

    def add(self, url, status, body, method="GET"):
        u = urlsplit(url)
        if not (u.hostname == "sofascore.com" or
                (u.hostname or "").endswith(".sofascore.com")):
            return
        if not (u.path == self.prefix or u.path.startswith(self.prefix + "/")):
            return
        if method != "GET":
            return
        route = u.path[len(self.prefix):].strip("/")
        row = {"resource": route or "event", "status": status}
        if status in DENIED:
            self.stop = f"HTTP {status}: {u.path}"
        if body is not None:
            try:
                payload = json.loads(body)
                if isinstance(payload, (dict, list)):
                    raw = body.encode() if isinstance(body, str) else body
                    sha = hashlib.sha256(raw).hexdigest()
                    name = re.sub(r"[^a-zA-Z0-9_-]", "_", route or "event")
                    file = f"raw/{name}_{sha[:16]}.json"
                    self.raw[file] = raw
                    row["file"] = file
                    if status == 200 and not (isinstance(payload, dict) and "error" in payload):
                        self.latest[route] = payload
                        if not route and (not isinstance(payload, dict) or str(payload.get("event", {}).get("id")) != self.match):
                            self.stop = "Event metadata does not match requested match"
            except (ValueError, UnicodeError):
                pass
        self.observations.append(row)

    def roster(self):
        lineups = self.latest.get("lineups", {})
        result = {}
        for team in ("home", "away"):
            for p in lineups.get(team, {}).get("players", []):
                if (p.get("statistics") or {}).get("minutesPlayed", 0) > 0:
                    i = str(p["player"]["id"])
                    result[i] = {"id": i, "name": p["player"]["name"],
                                 "team": team, "position": p.get("position"),
                                 "substitute": p.get("substitute"),
                                 "minutes": p["statistics"]["minutesPlayed"]}
        return result

    def coverage(self):
        players = self.roster()
        for i, p in players.items():
            p["resources"] = {}
            for kind in KINDS:
                route = (f"{kind}/player/{i}" if kind.endswith("shotmap")
                         else f"player/{i}/{kind}")
                attempts = [x for x in self.observations if x["resource"] == route]
                if route in self.latest:
                    state = "obtained"
                elif any(x["status"] in DENIED for x in attempts):
                    state = "denied"
                elif any(x["status"] == 404 for x in attempts):
                    state = "unavailable"
                elif attempts and any(x["status"] is None or x["status"] >= 500 or x["status"] in (408, 425) for x in attempts):
                    state = "technical_error"
                elif attempts:
                    state = "invalid"
                elif kind == "goalkeeper-shotmap" and p.get("position") not in (None, "G"):
                    state = "not_applicable"
                else:
                    state = "not_observed"
                p["resources"][kind] = state
            p["visited"] = i in self.visited
            p["processed"] = i in self.processed
        totals = {k: sum(p["resources"][k] == "obtained" for p in players.values())
                  for k in KINDS}
        counts = {k: {state: sum(p["resources"][k] == state for p in players.values())
                      for state in ("obtained", "unavailable", "not_applicable", "not_observed", "invalid", "technical_error", "denied")} for k in KINDS}
        quality = "failed" if not self.latest else ("complete" if players and not self.stop and not self.incidents and all(p["processed"] and all(v in ("obtained", "not_applicable") for v in p["resources"].values()) for p in players.values()) else "partial")
        return {"match_id": self.match, "participants": len(players), "totals": totals,
                "quality": quality, "resource_counts": counts, "processed": self.processed, "incidents": self.incidents,
                "players": list(players.values()), "stop": self.stop,
                "visited": self.visited, "responses": len(self.observations),
                "unique_response_files": len(self.raw)}

    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        coverage = self.coverage()
        with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as z:
            for name, body in self.raw.items():
                z.writestr(name, body)
            z.writestr("coverage.json", json.dumps(coverage, ensure_ascii=False, indent=2))
            z.writestr("observations.json", json.dumps(self.observations, ensure_ascii=False, indent=2))
        print(json.dumps({k: v for k, v in coverage.items() if k != "players"},
                         ensure_ascii=False, indent=2))
        print("ZIP:", path.resolve())


def import_har(c, path):
    import base64
    for e in json.loads(Path(path).read_bytes())["log"]["entries"]:
        r = e["response"]
        content = r.get("content", {})
        body = content.get("text")
        if body is not None and content.get("encoding") == "base64":
            body = base64.b64decode(body)
        c.add(e["request"]["url"], r["status"], body, e["request"]["method"])



def visit_tabs(scope, page, guard, names):
    visited_tabs = []

    for name in names:
        guard()

        pattern = re.compile(
            "^" + re.escape(name) + "$", re.I
        )

        tab = scope.get_by_role(
            "tab", name=pattern
        ).filter(visible=True)

        if tab.count() == 0:
            tab = scope.get_by_role(
                "button", name=pattern
            ).filter(visible=True)

        if tab.count() != 1:
            continue

        print("    Pestaña:", name, flush=True)
        tab.click(timeout=5000)
        page.wait_for_timeout(1800)
        guard()

        visited_tabs.append(name)

    return visited_tabs



def explore_player(page, card, guard, inspect_ui=False):

    guard()

    visited = []

    for test_id in [
        "tab-default",
        "tab-extended",
        "tab-shot",
        "tab-pass",
        "tab-dribble",
        "tab-defensive"
    ]:

        guard()

        tab = card.get_by_test_id(test_id).filter(visible=True)

        if tab.count() != 1:
            continue

        if not tab.is_enabled():
            continue

        print("    Explorando:", test_id, flush=True)

        tab.click(timeout=5000)
        page.wait_for_timeout(1200)
        guard()

        visited.append(test_id)

    print("    Pestañas visitadas:", visited, flush=True)

    return card


def valid_match_url(url, match):
    u = urlsplit(url)
    fields = u.fragment.split(",")
    fragment = {}
    for field in fields:
        parts = field.split(":")
        if (len(parts) != 2 or parts[0] not in ("id", "tab")
                or parts[0] in fragment or not parts[1]):
            return False
        fragment[parts[0]] = parts[1]
    return (u.scheme == "https" and u.hostname in ("sofascore.com", "www.sofascore.com")
            and u.port in (None, 443) and u.username is None and u.password is None
            and bool(re.fullmatch(r"/(?:[a-z]{2}(?:-[a-z]{2})?/)?football/match/[^/]+/[^/]+/?", u.path, re.I))
            and fragment.get("id") == str(match)
            and ("tab" not in fragment or bool(re.fullmatch(r"[a-zA-Z0-9_-]+", fragment["tab"]))))


def live(c, url, limit, setup_profile=False, player_id=None, inspect_ui=False):
    from playwright.sync_api import sync_playwright
    import time

    with sync_playwright() as pw:
        profile = Path(__file__).resolve().parents[1] / "browser-profile"
        profile.mkdir(parents=True, exist_ok=True)

        print("Perfil:", profile.resolve(), flush=True)

        context = pw.chromium.launch_persistent_context(
            user_data_dir=str(profile),
            headless=False,
            locale="es-ES",
            timezone_id="Europe/Madrid",
            viewport={"width": 1366, "height": 768},
        )

        try:
            page = context.pages[0] if context.pages else context.new_page()

            def observed(request):
                response = request.response()
                if response is None:
                    return
                u = urlsplit(request.url)
                if not (u.hostname == "sofascore.com" or
                        (u.hostname or "").endswith(".sofascore.com")):
                    return
                if request.resource_type == "document" and response.status in DENIED:
                    c.stop = f"Navigation HTTP {response.status}"
                    return
                if not (u.path == c.prefix or u.path.startswith(c.prefix + "/")):
                    return
                try:
                    body = response.body()
                except Exception:
                    body = None
                c.add(request.url, response.status, body, request.method)

            def request_failed(request):
                u = urlsplit(request.url)
                if (request.method == "GET" and u.hostname in ("sofascore.com", "www.sofascore.com")
                        and (u.path == c.prefix or u.path.startswith(c.prefix + "/"))):
                    c.observations.append({"resource": u.path[len(c.prefix):].strip("/") or "event",
                                           "status": None, "error": str(request.failure)})

            page.on("requestfinished", observed)
            page.on("requestfailed", request_failed)

            def guard():
                if c.stop:
                    raise RuntimeError(c.stop)
                if page.locator('iframe[src*="recaptcha"][src*="bframe"]:visible').count():
                    raise RuntimeError("Visible reCAPTCHA; stopped")
                body = page.locator("body").inner_text(timeout=3000)
                if re.search(r"verify you are human|access denied|just a moment|verifica que eres humano|acceso denegado",
                             body, re.I):
                    raise RuntimeError("Access challenge; stopped")
                if not valid_match_url(page.url, c.match):
                    raise RuntimeError(
                        f"Unexpected navigation: {page.url}; stopped"
                    )

            def wait_for(predicate, seconds):
                end = time.monotonic() + seconds
                while time.monotonic() < end:
                    guard()
                    if predicate():
                        return True
                    page.wait_for_timeout(500)
                guard()
                return bool(predicate())

            page.goto(url, wait_until="domcontentloaded", timeout=25000)

            guard()

            if setup_profile:
                print("\nConfigura la edad, privacidad e idioma.")
                print("Espera a que termine cualquier recarga.")
                input("Pulsa ENTER cuando esté todo configurado...")

            page.wait_for_timeout(1000)
            guard()

            guard()
            pitch = page.locator('[data-testid="lineups_pitch_player"]')
            if not wait_for(lambda: pitch.count() > 0, 10):
                tab = page.get_by_role("tab", name=re.compile(r"^(Lineups|Alineaciones)$", re.I))
                if tab.count() == 0:
                    raise RuntimeError("Lineups unavailable or consent required")
                tab.first.click(timeout=5000)
            if not wait_for(lambda: pitch.count() > 0 and bool(c.roster()), 15):
                raise RuntimeError("Lineups or roster unavailable")

            overlay = page.locator(".fc-dialog-overlay:visible")

            if overlay.count() > 0:
                print(
                    "Configura tus preferencias de cookies en el navegador.",
                    flush=True
                )

                if not wait_for(lambda: overlay.count() == 0, 120):
                    raise RuntimeError("Cookie consent timeout")

                print("Continuando recopilación...", flush=True)

            if "" not in c.latest or str(c.latest[""].get("event", {}).get("id")) != c.match:
                raise RuntimeError("Matching event metadata unavailable")
            roster = c.roster()

            if player_id is not None:
                roster = {
                    i: p for i, p in roster.items()
                    if str(i) == str(player_id)
                }

                if not roster:
                    raise RuntimeError("Jugador no encontrado")


            panel = pitch.first.locator("xpath=ancestor::*[@role='tabpanel'][1]")
            print("Participants:", len(roster), flush=True)

            for idx, (i, player) in enumerate(roster.items()):
                if limit is not None and idx >= limit:
                    break
                guard()
                print(f"{idx+1}/{len(roster)} {player['name']}", flush=True)
                card = None
                try:
                    if player["substitute"]:
                        target = panel.locator(f'a[href$="/{i}"]')
                    else:
                        target = pitch.filter(has=page.locator(f'img[src*="/player/{i}/image"]'))
                    if target.count() != 1:
                        raise RuntimeError(f"Unambiguous player control unavailable: {i}")
                    target.click(timeout=5000)
                    c.visited.append(i)
                    prefix = f"player/{i}/"
                    # Wait for the required response; never replay individual requests.
                    if not wait_for(lambda: prefix + "statistics" in c.latest or
                                    any(x["resource"] == prefix + "statistics" and x["status"] == 404 for x in c.observations), 15):
                        raise RuntimeError(f"Player statistics timeout: {i}")
                    card = page.locator('[class~="elevation_3"]').filter(
                        has=page.locator(f'a[href$="/{i}"]'))
                    explore_player(page, card, guard, inspect_ui)
                    if prefix + "statistics" in c.latest:
                        c.processed.append(i)
                    else:
                        c.incidents.append({"player": i, "cause": "statistics unavailable"})
                except Exception as exc:
                    guard()  # Access denials and unexpected navigation always stop acquisition.
                    c.incidents.append({"player": i, "cause": f"{type(exc).__name__}: {exc}"})
                finally:
                    guard()
                    if card is None:
                        card = page.locator('[class~="elevation_3"]').filter(
                            has=page.locator(f'a[href$="/{i}"]'))
                    if card.count():
                        close = card.get_by_role("button", name=re.compile("^(close|cerrar)$", re.I))
                        if close.count() != 1:
                            raise RuntimeError(f"Player card close not found: {i}")
                        close.click(timeout=5000)
                    guard()
                    page.wait_for_timeout(1000)
            print("Explorando secciones del partido...")

            visit_tabs(
                page, page, guard,
                [
                    "Estadísticas",
                    "Clasificaciones",
                    "Clasificación",
                    "H2H",
                    "Enfrentamientos directos",
                    "Alineaciones"
                ]
            )

        finally:
            context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--har", type=Path, help="Offline HAR; no network")
    mode.add_argument("--url", help="Authorized match URL including #id:NUMBER")
    parser.add_argument("--match-id", default="16599709")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--player-id")
    parser.add_argument("--inspect-ui", action="store_true")
    parser.add_argument("--setup-profile", action="store_true")
    args = parser.parse_args()
    if not args.match_id.isdigit():
        parser.error("match-id must be numeric")
    if args.url:
        u = urlsplit(args.url)
        if not valid_match_url(args.url, args.match_id):
            parser.error("Use a Sofascore football match URL with matching #id:NUMBER")
    if args.limit is not None and args.limit < 1:
        parser.error("limit must be positive")
    c = Collector(args.match_id)
    try:
        if args.har:
            import_har(c, args.har)
        else:
            live(c, args.url, args.limit, args.setup_profile, args.player_id, args.inspect_ui)
    except Exception as e:
        c.stop = c.stop or f"{type(e).__name__}: {e}"
    finally:
        c.save(args.out or Path(f"sofascore_{args.match_id}_capture.zip"))
    return 2 if c.stop else 0


if __name__ == "__main__":
    sys.exit(main())
