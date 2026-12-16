"""Refresh the private map and dashboard from iNaturalist."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from contextlib import closing
from fractions import Fraction
from functools import lru_cache
import json
import re
from pathlib import Path
import sqlite3
import sys
import time
from urllib.parse import urlparse

import requests
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
FISH = [47178, 196614, 797045, 49232, 49101, 85511, 90204, 91368, 342477]
GROUPS = {
    "Fish": FISH, "Plants": [47126], "Bugs": [47158], "Arachnids": [47119],
    "Birds": [3], "Mammals": [40151], "Reptiles": [26036],
    "Amphibians": [20978], "Fungi": [47170], "Molluscs": [47115],
}
DEFAULTS = {
    "Radius (miles)": 25, "Lookback (years)": 5, "Minimum nearby reports": 50,
    "Group": "All", "Dashboard rows": 200,
}
MAP_HEADER = [
    "observation_id", "taxon_id", "scientific_name", "common_name", "taxon_group",
    "observed_on", "place", "latitude", "longitude", "observation_url", "photo_url",
    "location_quality",
]
DASH_HEADER = [
    "Rank", "Photo", "Common name", "Scientific name", "Group", "Date", "Place",
    "Local share", "Species nearby", "Group nearby", "Worldwide reports",
    "Local score status", "Wikipedia", "Ranked observation", "Photo observation",
]


class INat:
    def __init__(self, cache, username):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "PersonalRarityTracker/1.0"
        self.session.mount("https://", HTTPAdapter(max_retries=Retry(
            total=3, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504],
            respect_retry_after_header=True,
        )))
        self.cache = cache
        self.next_request = 0
        cache.execute("CREATE TABLE IF NOT EXISTS counts (key TEXT PRIMARY KEY, value INT, time REAL)")

        self.user_id = self.resolve_user(username)

    def get(self, endpoint, **params):
        time.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + 1.05
        response = self.session.get(
            f"https://api.inaturalist.org/v1/{endpoint}", params=params, timeout=30,
        )
        response.raise_for_status()
        return response.json()

    def resolve_user(self, username):
        response = self.get("users/autocomplete", q=username)
        for user in response["results"]:
            if user["login"].casefold() == username.casefold():
                return user["id"]
        raise ValueError(f"No exact iNaturalist username match for {username!r}")

    def count(self, **params):
        key = json.dumps(params, sort_keys=True)
        cached = self.cache.execute(
            "SELECT value FROM counts WHERE key=? AND time>?", (key, time.time() - 86400),
        ).fetchone()
        if cached:
            return cached[0]
        result = self.get("observations", per_page=1, **params)["total_results"]
        self.cache.execute("INSERT OR REPLACE INTO counts VALUES (?, ?, ?)", (key, result, time.time()))
        self.cache.commit()
        return result

    def observations(self, updated_since=None):
        filters = {"updated_since": updated_since} if updated_since else {}
        cursor = 0
        while True:
            page = self.get(
                "observations", user_id=self.user_id, per_page=200,
                order_by="id", order="asc", id_above=cursor, **filters,
            )["results"]
            if not page:
                return
            next_cursor = page[-1]["id"]
            if next_cursor <= cursor:
                raise RuntimeError("iNaturalist observation pagination did not advance")
            yield from page
            cursor = next_cursor
            if len(page) < 200:
                return


def google_credentials(folder):
    token = folder / "token.json"
    credentials = Credentials.from_authorized_user_file(str(token), SCOPES) if token.exists() else None
    if credentials and credentials.expired and credentials.refresh_token:
        try:
            credentials.refresh(Request())
        except RefreshError as error:
            if "invalid_grant" not in str(error):
                raise
            credentials = None
    if not credentials or not credentials.valid:
        credentials = InstalledAppFlow.from_client_secrets_file(
            str(folder / "Credentials" / "credentials.json"), SCOPES,
        ).run_local_server(port=0)
    temporary = token.with_suffix(".tmp")
    temporary.write_text(credentials.to_json(), encoding="utf-8")
    temporary.replace(token)
    return credentials


def read_settings(api, sheet_id, tabs):
    settings = DEFAULTS.copy()
    if "Settings" in tabs:
        response = api.values().get(spreadsheetId=sheet_id, range="Settings!A2:B").execute()
        for row in response.get("values", []):
            if len(row) >= 2 and row[0] in settings:
                settings[row[0]] = row[1]
    for key, maximum in {
        "Radius (miles)": 300, "Lookback (years)": 30,
        "Minimum nearby reports": 100000, "Dashboard rows": 5000,
    }.items():
        value = str(settings[key]).strip()
        if not value.isdecimal() or not 1 <= int(value) <= maximum:
            raise ValueError(f"Settings: {key} must be a whole number from 1 to {maximum}")
        settings[key] = int(value)
    groups = {name.lower(): name for name in ["All", *GROUPS, "Other"]}
    choice = str(settings["Group"]).strip().lower()
    if choice not in groups:
        raise ValueError(f"Settings: Group must be one of {', '.join(groups.values())}")
    settings["Group"] = groups[choice]
    return settings


def taxon_group(taxon):
    ancestors = set(taxon.get("ancestor_ids") or [])
    ancestors.update(int(value) for value in (taxon.get("ancestry") or "").split("/") if value.isdecimal())
    ancestors.add(taxon.get("id"))
    if taxon.get("iconic_taxon_name") == "Actinopterygii":
        return "Fish"
    return next((name for name, ids in GROUPS.items() if ancestors.intersection(ids)), "Other")


def safe_url(value, domain=None):
    if value and value.startswith("http://"):
        value = "https://" + value[7:]
    parsed = urlparse(value or "")
    host = parsed.hostname or ""
    if parsed.scheme == "https" and host and (domain is None or host == domain or host.endswith("." + domain)):
        return value
    return ""


def normalize(item):
    taxon = item.get("taxon") or {}
    lat = lon = None
    quality = "No public location"
    privacy = {item.get("geoprivacy"), item.get("taxon_geoprivacy")}
    if "private" not in privacy and item.get("location"):
        try:
            latitude, longitude = map(float, item["location"].split(","))
            if -90 <= latitude <= 90 and -180 <= longitude <= 180:
                lat, lon = latitude, longitude
                quality = "Approximate" if item.get("obscured") or "obscured" in privacy else "Public"
        except ValueError:
            pass
    photos = item.get("photos") or []
    photo = safe_url(photos[0].get("url")) if photos else ""
    return {
        "id": item["id"], "taxon": taxon.get("id"), "rank": taxon.get("rank"),
        "name": taxon.get("name") or "", "common": taxon.get("preferred_common_name") or "",
        "group": taxon_group(taxon), "date": item.get("observed_on") or "",
        "place": (item.get("place_guess") or "") if quality == "Public" else "",
        "lat": lat, "lon": lon, "quality": quality,
        "url": f"https://www.inaturalist.org/observations/{item['id']}",
        "photo": photo.replace("/square.", "/medium."),
    }


def local_scorer(inat, settings, today):
    years = settings["Lookback (years)"]
    try:
        start = today.replace(year=today.year - years)
    except ValueError:
        start = today.replace(year=today.year - years, day=28)

    @lru_cache(maxsize=None)
    def community_count(lat, lon, group, taxon=None):
        params = {
            "lat": lat, "lng": lon, "radius": round(settings["Radius (miles)"] * 1.609344, 6),
            "d1": start.isoformat(), "d2": today.isoformat(), "hrank": "species",
            "lrank": "species", "geoprivacy": "open", "taxon_geoprivacy": "open",
        }
        if taxon is not None:
            params["taxon_id"] = taxon
        elif group in GROUPS:
            params["taxon_id"] = ",".join(map(str, GROUPS[group]))
        else:
            params["without_taxon_id"] = ",".join(str(taxon_id) for ids in GROUPS.values() for taxon_id in ids)
        result = inat.count(**params) - inat.count(**params, user_id=inat.user_id)
        if result < 0:
            raise RuntimeError("iNaturalist returned inconsistent nearby counts")
        return result

    def score(row):
        if row["quality"] != "Public":
            return None, None, None, "No precise public location"
        lat, lon, group = row["lat"], row["lon"], row["group"]
        total = community_count(lat, lon, group)
        if total < settings["Minimum nearby reports"]:
            return None, None, total, "Insufficient data"
        count = community_count(lat, lon, group, row["taxon"])
        if count > total:
            raise RuntimeError(f"Nearby species count exceeds group total for observation {row['id']}")
        return Fraction(count, total), count, total, "Scored"

    return score


def ranked_species(rows, metadata, score):
    grouped = defaultdict(list)
    for row in rows:
        if row["rank"] == "species" and row["taxon"]:
            grouped[row["taxon"]].append(row)

    results = []
    for taxon_id, sightings in grouped.items():
        newest = sorted(sightings, key=lambda row: (row["date"], row["id"]), reverse=True)
        best, best_score = newest[0], None
        for sighting in newest:
            candidate = score(sighting)
            if best_score is None or (
                candidate[0] is not None and (best_score[0] is None or candidate[0] < best_score[0])
            ):
                best, best_score = sighting, candidate
            elif best_score[0] is None and best_score[2] is None and candidate[2] is not None:
                best, best_score = sighting, candidate
        photo = best if best["photo"] else next((row for row in newest if row["photo"]), None)
        taxon = metadata.get(taxon_id, {})
        results.append((best, best_score, photo, taxon.get("observations_count"),
                        safe_url(taxon.get("wikipedia_url"), "wikipedia.org")))
    return sorted(results, key=lambda result: (
        result[1][0] is None, result[1][0] or 0,
        result[3] if result[3] is not None else float("inf"), result[0]["name"], result[0]["taxon"],
    ))


def text_or_formula(value):
    if isinstance(value, tuple):
        return {"userEnteredValue": {"formulaValue": value[0]}}
    if isinstance(value, (float, int)):
        return {"userEnteredValue": {"numberValue": value}}
    if value is None or value == "":
        return {}
    return {"userEnteredValue": {"stringValue": str(value)}}


def formula(function, *arguments):
    return (f'={function}(' + ",".join('"' + arg.replace('"', '""') + '"' for arg in arguments) + ")",)


def dashboard_rows(results, settings, observation_count):
    filtered = [entry for entry in results if settings["Group"] in ("All", entry[0]["group"])]
    rows = [
        ["iNaturalist Rarity Tracker"],
        ["Last refresh (UTC)", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
         "Locally scored species", sum(item[1][0] is not None for item in filtered),
         "Observations", observation_count],
        [f'{settings["Radius (miles)"]} miles · {settings["Lookback (years)"]} years · '
         f'{settings["Minimum nearby reports"]} minimum nearby reports · {settings["Group"]}'],
        DASH_HEADER,
    ]
    for index, (row, (share, count, total, status), photo, worldwide, wiki) in enumerate(
        filtered[:settings["Dashboard rows"]], 1,
    ):
        rows.append([
            index if share is not None else "", formula("IMAGE", photo["photo"]) if photo else "",
            row["common"], row["name"], row["group"], row["date"], row["place"],
            float(share) if share is not None else "", count, total, worldwide, status,
            formula("HYPERLINK", wiki, "Wikipedia") if wiki else "",
            formula("HYPERLINK", row["url"], "iNaturalist"),
            formula("HYPERLINK", photo["url"], "Photo source") if photo else "",
        ])
    return rows


def publish(session, spreadsheet_id, tabs, outputs):
    requests_body = []
    used_ids = {sheet["sheetId"] for sheet in tabs.values()}
    for title, rows in outputs.items():
        existing = tabs.get(title)
        width = max(map(len, rows))
        if existing:
            sheet_id = existing["sheetId"]
            grid = existing["gridProperties"]
            height = max(grid["rowCount"], len(rows))
            grid_width = max(grid["columnCount"], width)
            if height != grid["rowCount"] or grid_width != grid["columnCount"]:
                requests_body.append({"updateSheetProperties": {
                    "properties": {"sheetId": sheet_id, "gridProperties": {
                        "rowCount": height, "columnCount": grid_width,
                    }},
                    "fields": "gridProperties.rowCount,gridProperties.columnCount",
                }})
        else:
            sheet_id = next(value for value in range(1000, 10000) if value not in used_ids)
            used_ids.add(sheet_id)
            height = max(100, len(rows))
            requests_body.append({"addSheet": {"properties": {
                "sheetId": sheet_id, "title": title,
                "gridProperties": {"rowCount": height, "columnCount": max(width, 8)},
            }}})
        area = {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": height,
                "startColumnIndex": 0, "endColumnIndex": width}
        requests_body.append({"updateCells": {
            "range": area, "rows": [{"values": [text_or_formula(item) for item in row]} for row in rows],
            "fields": "userEnteredValue",
        }})
        if title == "Dashboard":
            requests_body.extend(dashboard_format(sheet_id, height, width, len(rows)))
    response = session.post(
        f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}:batchUpdate",
        data=json.dumps({"requests": requests_body}, separators=(",", ":")).encode("utf-8"),
        headers={"Content-Type": "application/json"}, timeout=(15, 190),
    )
    if not response.ok:
        raise RuntimeError(f"Google Sheets returned HTTP {response.status_code}: {response.text[:800]}")


def dashboard_format(sheet_id, height, width, length):
    def area(start, end, col=0, end_col=width):
        return {"sheetId": sheet_id, "startRowIndex": start, "endRowIndex": end,
                "startColumnIndex": col, "endColumnIndex": end_col}

    def style(bounds, cell_format):
        return {"repeatCell": {"range": bounds, "cell": {"userEnteredFormat": cell_format},
                               "fields": "userEnteredFormat"}}

    def dimension(kind, start, end, pixels):
        return {"updateDimensionProperties": {"range": {
            "sheetId": sheet_id, "dimension": kind, "startIndex": start, "endIndex": end,
        }, "properties": {"pixelSize": pixels}, "fields": "pixelSize"}}

    dark = {"red": 0.08, "green": 0.23, "blue": 0.24}
    light = {"red": 1, "green": 1, "blue": 1}
    header = {"backgroundColor": dark, "textFormat": {"foregroundColor": light, "bold": True},
              "verticalAlignment": "MIDDLE", "wrapStrategy": "WRAP"}
    result = [
        {"updateSheetProperties": {"properties": {
            "sheetId": sheet_id, "gridProperties": {"frozenRowCount": 4, "hideGridlines": True},
        }, "fields": "gridProperties.frozenRowCount,gridProperties.hideGridlines"}},
        style(area(0, 1), {**header, "textFormat": {**header["textFormat"], "fontSize": 17}}),
        style(area(1, 3), {"backgroundColor": {"red": 0.86, "green": 0.94, "blue": 0.91}}),
        style(area(3, 4), header), dimension("ROWS", 0, 1, 38), dimension("ROWS", 3, 4, 42),
    ]
    for col, pixels in enumerate([56, 85, 172, 172, 100, 120, 226, 92, 95, 95, 103, 170, 95, 132, 110]):
        result.append(dimension("COLUMNS", col, col + 1, pixels))
    result.append({"clearBasicFilter": {"sheetId": sheet_id}})
    if length > 4:
        result.extend([
            style(area(4, height), {"verticalAlignment": "MIDDLE", "wrapStrategy": "WRAP"}),
            style(area(4, height, 7, 8), {
                "verticalAlignment": "MIDDLE", "numberFormat": {"type": "PERCENT", "pattern": "0.00%"},
            }),
            dimension("ROWS", 4, length, 66),
            {"setBasicFilter": {"filter": {"range": area(3, length)}}},
        ])
    return result


def sheet_tabs(api, spreadsheet_id):
    details = api.get(spreadsheetId=spreadsheet_id, fields="sheets(properties)").execute(num_retries=2)
    return {sheet["properties"]["title"]: sheet["properties"] for sheet in details["sheets"]}


def publish_with_retry(api, credentials, spreadsheet_id, tabs, outputs):
    for attempt in range(3):
        pending = {
            name: rows for name, rows in outputs.items()
            if name not in ("Settings", "Tracker Notes") or name not in tabs
        }
        try:
            with AuthorizedSession(credentials) as session:
                publish(session, spreadsheet_id, tabs, pending)
            return
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as error:
            if attempt == 2:
                raise RuntimeError(f"Google Sheets connection failed after three attempts: {error}") from error
            print("Google Sheets connection interrupted. Checking tabs before retrying publish.", flush=True)
            time.sleep(2 ** attempt)
            tabs = sheet_tabs(api, spreadsheet_id)


def load_config(folder):
    path = folder / "tracker_config.json"
    if not path.is_file():
        raise ValueError(f"Create {path} using tracker_config.example.json as a template")
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(config, dict):
        raise ValueError("tracker_config.json must contain a JSON object")

    username = config.get("inaturalist_username")
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", username.strip()):
        raise ValueError("Set inaturalist_username to your iNaturalist login in tracker_config.json")
    sheet_id = config.get("spreadsheet_id", "")
    if not isinstance(sheet_id, str):
        raise ValueError("spreadsheet_id must be a string")
    sheet_id = sheet_id.strip()
    legacy_path = folder / "sheet_id.txt"
    if not sheet_id and legacy_path.is_file():
        sheet_id = legacy_path.read_text(encoding="utf-8-sig").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", sheet_id):
        raise ValueError("Set spreadsheet_id to the ID between /d/ and the next slash in your Google Sheets URL")
    return username.strip(), sheet_id


def refresh_snapshot(inat, previous, settings, started, full):
    old_rows = {} if full else {row["id"]: row for row in previous["observations"]}
    rows = old_rows.copy()
    changed = set()
    since = None if full else previous["since"]
    for item in inat.observations(since):
        row = normalize(item)
        if old_rows.get(row["id"]) != row:
            changed.add(row["id"])
            rows[row["id"]] = row
    print(f"{len(changed - old_rows.keys())} new observations, "
          f"{len(changed & old_rows.keys())} edited observations.", flush=True)

    taxon_ids = {row["taxon"] for row in rows.values() if row["rank"] == "species" and row["taxon"]}
    metadata = {} if full else {
        int(key): value for key, value in previous["metadata"].items() if int(key) in taxon_ids
    }
    affected = {rows[key]["taxon"] for key in changed}
    affected.update(old_rows[key]["taxon"] for key in changed if key in old_rows)
    fetch_ids = sorted((taxon_ids - metadata.keys()) | (affected & taxon_ids))
    for start in range(0, len(fetch_ids), 30):
        batch = fetch_ids[start:start + 30]
        response = inat.get("taxa/" + ",".join(map(str, batch)), locale="en")
        for taxon in response["results"]:
            metadata[taxon["id"]] = {field: taxon.get(field) for field in
                                     ("observations_count", "wikipedia_url")}
    if taxon_ids - metadata.keys():
        raise RuntimeError("iNaturalist omitted species metadata")

    score_settings = [settings[key] for key in
                      ("Radius (miles)", "Lookback (years)", "Minimum nearby reports")]
    reset_scores = full or score_settings != previous["score_settings"]
    saved_scores = {} if reset_scores else previous["scores"]
    current_scores = {}
    score_live = local_scorer(inat, settings, started.date())
    checked = 0

    def score(row):
        nonlocal checked
        key = str(row["id"])
        inputs = ("taxon", "group", "quality", "lat", "lon")
        prior = old_rows.get(row["id"], {})
        if key in saved_scores and all(prior.get(field) == row[field] for field in inputs):
            current_scores[key] = saved_scores[key]
        else:
            share, count, total, status = score_live(row)
            current_scores[key] = [share is not None, count, total, status]
            checked += 1
            if checked % 10 == 0:
                print(f"  Checked nearby counts for {checked} observations", flush=True)
        has_share, count, total, status = current_scores[key]
        return Fraction(count, total) if has_share else None, count, total, status

    print("Checking rarity scores", flush=True)
    ranked = ranked_species(rows.values(), metadata, score)
    print(f"Checked {checked} observation scores and reused {len(current_scores) - checked}.", flush=True)
    state = {
        "since": (started - timedelta(minutes=5)).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "observations": list(rows.values()), "metadata": metadata, "scores": current_scores,
        "score_settings": score_settings, "settings": settings,
    }
    return state, ranked, bool(changed) or reset_scores or settings != previous["settings"]


def main(folder, full=False):
    print("Connecting to your existing Google spreadsheet", flush=True)
    username, spreadsheet_id = load_config(folder)
    with closing(sqlite3.connect(folder / "tracker_sync.sqlite3", timeout=5)) as sync:
        sync.execute("CREATE TABLE IF NOT EXISTS snapshot (sheet TEXT PRIMARY KEY, data TEXT NOT NULL)")
        sync.execute("BEGIN IMMEDIATE")
        started = datetime.now(timezone.utc)
        saved = sync.execute("SELECT data FROM snapshot WHERE sheet=?", (spreadsheet_id,)).fetchone()
        previous = json.loads(saved[0]) if saved else {}
        credentials = google_credentials(folder)
        sheets = build("sheets", "v4", credentials=credentials).spreadsheets()
        tabs = sheet_tabs(sheets, spreadsheet_id)
        settings = read_settings(sheets, spreadsheet_id, tabs)

        with closing(sqlite3.connect(folder / "tracker_counts.sqlite3")) as cache:
            inat = INat(cache, username)
            full = full or previous.get("user_id") != inat.user_id
            print("Loading full observation history" if full else "Fetching new and edited observations", flush=True)
            state, ranked, changed = refresh_snapshot(inat, previous, settings, started, full)
            state["user_id"] = inat.user_id
        required_tabs = {"Dashboard", "Tracker Map Data", "Observations", "Species", "Settings", "Tracker Notes"}
        if changed or required_tabs - tabs.keys():
            publish_snapshot(sheets, credentials, spreadsheet_id, tabs, settings, state["observations"], ranked)
        else:
            print("No changes to publish.", flush=True)
        sync.execute("INSERT OR REPLACE INTO snapshot VALUES (?, ?)", (spreadsheet_id, json.dumps(state)))
        sync.commit()
    print(f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}")


def publish_snapshot(sheets, credentials, spreadsheet_id, tabs, settings, observations, ranked):
    observations = sorted(observations, key=lambda row: (row["date"], row["id"]), reverse=True)
    map_rows = [MAP_HEADER] + [[
        row["id"], row["taxon"], row["name"], row["common"], row["group"], row["date"],
        row["place"], row["lat"], row["lon"], row["url"], row["photo"], row["quality"],
    ] for row in observations]
    mine = Counter(row["taxon"] for row in observations if row["rank"] == "species")
    species_rows = [[
        "taxon_id", "scientific_name", "common_name", "my_observation_count", "global_observation_count",
    ]] + [[row["taxon"], row["name"], row["common"], mine[row["taxon"]], worldwide]
          for row, _, _, worldwide, _ in sorted(ranked, key=lambda item: (
              item[3] is None, item[3] or 0, item[0]["name"],
          ))]
    outputs = {
        "Dashboard": dashboard_rows(ranked, settings, len(observations)),
        "Tracker Map Data": map_rows,
        "Observations": map_rows,
        "Species": species_rows,
    }
    if "Settings" not in tabs:
        outputs["Settings"] = [["Setting", "Value"], *[list(pair) for pair in DEFAULTS.items()]]
    if "Tracker Notes" not in tabs:
        outputs["Tracker Notes"] = [["observation_id", "note", "updated_at"]]
    print("Publishing the dashboard and map data", flush=True)
    publish_with_retry(sheets, credentials, spreadsheet_id, tabs, outputs)
    print(f"Updated {len(observations)} observations and {len(ranked)} species.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tracker-folder", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--full", action="store_true", help="Reload all observations and recheck rarity scores")
    args = parser.parse_args()
    try:
        main(args.tracker_folder.resolve(), args.full)
    except Exception as error:
        print(f"Refresh stopped: {error}", file=sys.stderr)
        raise SystemExit(1)


