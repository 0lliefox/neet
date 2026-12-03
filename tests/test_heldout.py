"""Held-out export: every stage on a synthetic capture store, with LaSSI's own checker (copied unchanged) on the
result, plus the CURB template check. No real captures are used."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from scraper.heldout import render
from scraper.heldout.cli import main as heldout
from scraper.heldout.docs import template_checks
from scraper.heldout.draw import MIX, allocate, apply_replacements, claim_sheet, draw_reserve, draw_sample

FX = Path(__file__).parent / "fixtures" / "heldout"
CHECKER_SHA256 = "7dc47309b4319630fdd1aea4b5e02cfc7c5fec9f127743d873323c4f4e5b4adc"   # LaSSI's heldout_check.py, 3 Nov
START, END = "2026-10-15T00:00:00Z", "2026-11-02T16:00:00Z"


def _put(root: Path, source: str, at: str, tag: str, body, ext: str = "json") -> str:
    day, hms = at[:10], at[11:19].replace(":", "")
    d = root / "capture" / source / day
    d.mkdir(parents=True, exist_ok=True)
    name = f"{hms}_{tag}.{ext}"
    data = body if isinstance(body, bytes) else (body.encode() if isinstance(body, str) else json.dumps(body).encode())
    (d / name).write_bytes(data)
    (d / f"{name}.meta.json").write_text(json.dumps({"fetched_at": at.replace("Z", "+00:00"), "tag": tag, "source": source, "status": 200, "file": name}))
    return f"capture/{source}/{day}/{name}"


def _works(id_, ref, pub="Newcastle City Council", tile="10/507/324", desc="Excavate to repair a leaking water main.", road="Grey Street"):
    return {"id": id_, "works_ref": ref, "pub_name": pub, "_tile": tile, "works_desc": desc, "road_name": road,
            "traffman": "Some carriageway incursion", "delay": "delays unlikely",
            "start_date": "2026-10-20T00:00:00+01:00", "end_date": "2026-10-30T23:59:00+00:00"}


NOTICE = """<div class="update-post wysiwyg p-4" data-transport="metro" data-types="{type}">
 <h2 class="mb-2 text-lg font-bold">{title}</h2>
 <div class="text-dark-teal flex items-center gap-2 font-bold"><span>Effective from: {frm}</span></div>
 <div class="mt-4"><p>{body1}<br/>{body2}</p><p><a href="https://example.org/x.pdf">View the timetable</a></p>
 <p><a href="https://travelnortheast.uk/">For more details</a></p></div>
 <span class="text-dark-teal mb-4 mt-8 block font-bold">Last updated: {upd}</span></div>"""


def _travel(root: Path, at: str, notices: list[dict]) -> None:
    from scraper.capture.sources.travel_updates import parse_updates
    html = "<html><body>" + "".join(NOTICE.format(**{"upd": n["frm"], **n}) for n in notices) + "</body></html>"
    _put(root, "travel_updates", at, "page", html, "html")
    ups = [{k: v for k, v in u.items() if k != "html"} for u in parse_updates(html)]
    _put(root, "travel_updates", at, "updates", {"url": "x", "updates": ups})


def _forecast(run: str, name: str) -> dict:
    steps = [{"time": f"2026-10-2{d}T{h:02d}:00Z", "screenTemperature": 10.5, "windSpeed10m": 3.2, "probOfPrecipitation": 20,
              "significantWeatherCode": 7} for d in (0, 1) for h in (9, 12)]
    return {"features": [{"geometry": {"coordinates": [-1.6, 54.9, 50]},
                          "properties": {"location": {"name": name}, "modelRunDate": run, "timeSeries": steps}}]}


def _crimes(city: str, month: str, n: int) -> list[dict]:
    return [{"category": "burglary", "month": month, "id": i, "persistent_id": f"{city}-{month}-{i}",
             "location": {"latitude": "54.97", "longitude": "-1.61", "street": {"id": i, "name": f"On or near Street {i}"}},
             "outcome_status": {"category": "Under investigation", "date": month}} for i in range(n)]


@pytest.fixture()
def store(tmp_path: Path) -> Path:
    root = tmp_path / "drive"
    # roadworks: before the window (a, rescheduled b), new in the window (c, d), a dev item (e), Street Manager prior (f),
    # a new tile's baseline (g), unrenderable (h), Durham (i), outside every slice (j)
    _put(root, "onenetwork", "2026-10-01T10:00:00Z", "tiles", {"features": [_works(1, "NE1"), _works(2, "NE2"), _works(7, "DU7", "Durham", "10/507/324")]})
    _put(root, "onenetwork", "2026-10-20T10:00:00Z", "tiles", {"features": [
        _works(1, "NE1"), {**_works(2, "NE2"), "start_date": "2026-10-25T00:00:00+01:00"}, _works(3, "NE3", road="Pilgrim Street"),
        _works(4, "NE4"), _works(5, "NE5"), _works(6, "NE6"), _works(7, "DU7", "Durham"), _works(8, "DU8", "Durham", "10/507/325"),
        _works(9, "NE9", desc="short"), _works(10, "DU10", "Durham", road="Claypath"), _works(11, "SU11", "Sunderland")]})
    sm = io.BytesIO()
    with zipfile.ZipFile(sm, "w") as z:
        z.writestr("NE6-01_permit_granted_event_2026-10-02_09-00-00-0000.json", "{}")
        z.writestr("NE3-01_permit_granted_event_2026-10-19_09-00-00-0000.json", "{}")   # after the window start: still new
    _put(root, "streetmanager_archive", "2026-11-01T04:00:00Z", "permit_2026_10", sm.getvalue(), "zip")
    # transport: an old notice edited in the window (same title), a new notice, a generic title reused days later
    old = {"type": "live-update", "title": "Lift out of service at Haymarket", "frm": "10 Oct 2026, 08:00",
           "body1": "The lift at Haymarket is out of service", "body2": "Use the help point"}
    _travel(root, "2026-10-10T08:05:00Z", [old])
    _travel(root, "2026-10-20T08:05:00Z", [{**old, "body2": "Engineers are on site"},
                                           {"type": "planned-work", "title": "Line closure Pelaw to South Shields", "frm": "24 Oct 2026, 05:00",
                                            "body1": "No trains will run between Pelaw and South Shields", "body2": "Replacement buses will run",
                                            "upd": "19 Oct 2026, 16:40"}])
    # weather: two runs per city in the window, one before
    for at, run in (("2026-10-10T09:00:00Z", "2026-10-10T08:00Z"), ("2026-10-20T09:00:00Z", "2026-10-20T08:00Z"), ("2026-10-20T10:00:00Z", "2026-10-20T09:00Z")):
        _put(root, "metoffice_hourly", at, "hourly_newcastle", _forecast(run, "Newcastle Upon Tyne"))
        _put(root, "metoffice_hourly", at, "hourly_durham", _forecast(run, "Durham"))
    # crime: Newcastle August (captured before the window) and September (in it); Durham August (before the window)
    _put(root, "police", "2026-10-01T10:00:00Z", "newcastle_centre_2026-08", _crimes("ncl", "2026-08", 3))
    _put(root, "police", "2026-10-21T10:00:00Z", "newcastle_centre_2026-09", _crimes("ncl", "2026-09", 4))
    _put(root, "police", "2026-10-01T10:00:00Z", "durham_2026-08", _crimes("dur", "2026-08", 5))
    return root


@pytest.fixture()
def dev(tmp_path: Path, store: Path) -> Path:
    from scraper.feeds.build import build_records
    rid = next(r.record_id for r in build_records(store, {"onenetwork"}) if r.structured["id"] == 4)
    p = tmp_path / "official_sample.json"
    p.write_text(json.dumps([{"source": "onenetwork", "record_id": rid}]))
    return p


def _pool(tmp_path, store, dev, *extra):
    out = tmp_path / "build"
    assert heldout(["records", "--root", str(store), "--out-dir", str(out), "--before", END]) == 0
    assert heldout(["pool", "--root", str(store), "--out-dir", str(out), "--window-start", START, "--window-end", END,
                    "--curb", str(FX / "curb_sample.csv"), "--dev", str(dev), *extra]) == 0
    rows = list(csv.DictReader((out / "01_pool/pool.csv").open(encoding="utf-8")))
    meta = json.loads((out / "01_pool/pool.csv.meta.json").read_text())
    return out, rows, meta


def test_checker_copy_is_lassis_unchanged():
    assert hashlib.sha256((FX / "heldout_check.py").read_bytes()).hexdigest() == CHECKER_SHA256


def test_pool_eligibility_and_every_exclusion(tmp_path, store, dev):
    out, rows, meta = _pool(tmp_path, store, dev)
    c = meta["counts"]["counts"]
    keys = {(r["domain"], r["city"]): [] for r in rows}
    for r in rows:
        keys[(r["domain"], r["city"])].append(r)
    # NE1 and NE2 (rescheduled) existed before the window; NE3 and NE5 are new (same text, distinct works)
    assert {r["works_ref"] for r in keys[("roadworks", "newcastle")]} == {"NE3", "NE5"}
    assert c["dev"] == {"roadworks/newcastle": 1}
    assert c["street_manager"] == {"roadworks/newcastle": 1}           # NE6: permit event before the window start
    assert c["baseline"] == {"roadworks/durham": 1}                    # DU8: first seen in the new tile's first capture
    assert c["not_renderable"] == {"roadworks/newcastle": 1}           # NE9: description too short
    assert {r["works_ref"] for r in keys[("roadworks", "durham")]} == {"DU10"}
    assert c["curb"] == {}
    assert c["eligible"]["roadworks/newcastle"] == 5 and c["pool"]["roadworks/newcastle"] == 2
    assert c["in_scope"] == {"crime/durham": 5, "crime/newcastle": 7, "roadworks/durham": 3, "roadworks/newcastle": 7,
                             "transport/newcastle": 2, "weather/durham": 12, "weather/newcastle": 12}
    ne3 = next(r for r in rows if r["works_ref"] == "NE3")
    assert ne3["evidence_text"] == ("Roadworks on Pilgrim Street: Excavate to repair a leaking water main.. Traffic management: "
                                    "Some carriageway incursion. Delays unlikely. Work expected to end 2026-10-30.")
    assert (ne3["date_time"], ne3["location"], ne3["source_page"]) == ("2026-10-20T00:00:00+01:00", "Pilgrim Street", "Roadworks in Newcastle Map (One.Network)")
    # transport: the edited old notice is not new; the planned closure is
    tr = keys[("transport", "newcastle")]
    assert len(tr) == 1 and tr[0]["evidence_text"] == ("Line closure Pelaw to South Shields. Effective from: 24 Oct 2026, 05:00. "
                                                       "No trains will run between Pelaw and South Shields. Replacement buses will run.")
    assert tr[0]["date_time"] == "2026-10-19T16:40:00+01:00" and tr[0]["location"] == "South Shields" and tr[0]["source_name"] == "Nexus Metro Updates"
    # crime: Newcastle September only; Durham's August counts (captured before the window, durham_crime_all_captured)
    assert {r["month"] for r in keys[("crime", "newcastle")]} == {"2026-09"} and len(keys[("crime", "newcastle")]) == 4
    assert len(keys[("crime", "durham")]) == 5
    cr = keys[("crime", "durham")][0]
    assert cr["evidence_text"].startswith("Burglary recorded on On Or Near Street ") and ", Durham, in August 2026. Outcome: Under investigation." in cr["evidence_text"]
    assert cr["location"].startswith("On or near Street ") and cr["date_time"] == "2026-08-01T00:00:00+00:00"
    # weather: two in-window runs x 4 steps per city, canonical place names
    w = keys[("weather", "newcastle")]
    assert len(w) == 8 and {r["model_run"] for r in w} == {"2026-10-20T08:00Z", "2026-10-20T09:00Z"}
    assert w[0]["evidence_text"].startswith("Met Office forecast for Newcastle upon Tyne: Cloudy, 10.5°C, wind 7.16 mph, 20% chance")
    assert keys[("weather", "durham")][0]["source_page"] == "Durham Hourly Forecast"
    assert all(r["item_key"] and r["first_seen"] >= START or r["domain"] == "crime" for r in rows)


def test_pool_settings_switch_rules(tmp_path, store, dev):
    _, rows, meta = _pool(tmp_path, store, dev, "--no-durham-crime-all-captured", "--no-street-manager", "--max-evidence-chars", "120")
    assert rows and all(len(r["evidence_text"]) <= 120 for r in rows)
    assert meta["counts"]["counts"]["too_long"]["transport/newcastle"] == 1          # dropped, not cut
    assert meta["counts"]["counts"]["date_time_fallback"] == {}
    assert meta["settings"]["max_evidence_chars"] == 120
    assert not [r for r in rows if (r["domain"], r["city"]) == ("crime", "durham")]   # August was not served in the window
    assert meta["counts"]["counts"]["street_manager"] == {}
    assert meta["settings"]["durham_crime_all_captured"] is False


def test_length_cap_defaults_to_400_and_can_be_turned_off(tmp_path, store, dev):
    _, _, meta = _pool(tmp_path, store, dev)
    assert meta["settings"]["max_evidence_chars"] == 400
    _, _, meta = _pool(tmp_path, store, dev, "--max-evidence-chars", "0")
    assert meta["settings"]["max_evidence_chars"] is None


def test_export_roadworks_text_is_not_cut_at_v1s_350():
    long = "Excavate in footway to repair a leaking joint on the water main. " * 8
    row = render.roadworks({"structured": {"road_name": "Grey Street", "end_date": "2026-11-30"}, "text": long.strip()}, "newcastle", "")
    assert long.strip() in row["evidence_text"] and len(row["evidence_text"]) > 350


def test_sample_and_claims_are_seeded_and_mirror_curb(tmp_path, store, dev):
    out, rows, _ = _pool(tmp_path, store, dev)
    a, rep = draw_sample(rows, seed=7)
    b, _ = draw_sample(rows, seed=7)
    assert [r["item_key"] for r in a] == [r["item_key"] for r in b]
    w = [r for r in a if r["domain"] == "weather" and r["city"] == "newcastle"]
    assert len({r["model_run"] for r in w}) == len(w) == 2                     # one step per model run
    assert rep["crime/newcastle"] == {"target": 17, "available": 4, "drawn": 4}
    assert all(r["item_id"].startswith(f"test_{r['city']}_{r['domain']}_") for r in a)
    sheet, srep = claim_sheet(a, seed=7)
    assert all(r["S_label"] == "Supported" and r["R_label"] == "Refuted" and r["N_label"] == "Not Enough Evidence" and r["S_claim"] == "" for r in sheet)
    assert sum(srep["crime"]["R"].values()) == len([r for r in a if r["domain"] == "crime"])
    assert allocate(MIX["transport"]["N"], 8) == (["cause_mismatch"] * 3 + ["location_mismatch"] * 3 + ["time_mismatch"]
                                                  + ["unsupported_extra_detail"])
    assert sorted(allocate(MIX["crime"]["R"], 17)) == sorted(["negation"] * 7 + ["outcome_mismatch"] * 10)
    # the registered mix (protocol Table 1): location mismatch only ever in the N slot
    assert all("location_mismatch" not in MIX[d]["R"] for d in MIX)
    assert {d: [sum(MIX[d][s].values()) for s in "SRN"] for d in MIX} == {
        "crime": [7, 7, 7], "roadworks": [7, 7, 7], "transport": [8, 8, 8], "weather": [8, 8, 8]}


def test_heldout_csv_passes_lassis_checker(tmp_path, store, dev):
    out, _, _ = _pool(tmp_path, store, dev)
    assert heldout(["sample", "--out-dir", str(out), "--seed", "11"]) == 0
    assert heldout(["claims", "--out-dir", str(out), "--seed", "11"]) == 0
    assert heldout(["heldout", "--out-dir", str(out)]) == 1                       # claims not written yet: refused
    sheet = list(csv.DictReader((out / "03_claims/claim_sheet.csv").open(encoding="utf-8")))
    for r in sheet:
        for slot in "SRN":
            r[f"{slot}_claim"] = f"test claim {slot}"
    filled = tmp_path / "filled.csv"
    with filled.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(sheet[0])); w.writeheader(); w.writerows(sheet)
    assert heldout(["heldout", "--out-dir", str(out), "--sheet", str(filled), "--check", str(FX / "heldout_check.py")]) == 0
    res = subprocess.run([sys.executable, str(FX / "heldout_check.py"), str(out / "03_claims/heldout.csv")], capture_output=True, text=True)
    assert res.returncode == 0 and f"{len(sheet)} items, {3 * len(sheet)} pairs" in res.stdout
    hdr = next(csv.reader((out / "03_claims/heldout.csv").open(encoding="utf-8")))
    assert hdr[:13] == ["item_id", "domain", "evidence_text", "source_name", "source_page", "source_url", "date_time", "location",
                        "claim_text", "label", "claim_type", "city", "record_id"]
    meta = json.loads((out / "03_claims/heldout.csv.meta.json").read_text())
    assert meta["counts"]["check"]["exit"] == 0
    assert heldout(["docs", "--out-dir", str(out), "--curb", str(FX / "curb_sample.csv")]) == 0
    assert "seed" in (out / "README.md").read_text() and "| crime | crime_001 | identical |" in (out / "DATA_DICTIONARY.md").read_text()


def test_checker_rejects_a_broken_file(tmp_path):
    bad = tmp_path / "bad.csv"
    rows = list(csv.DictReader((FX / "curb_sample.csv").open(encoding="utf-8")))
    rows = [r for r in rows if not r["item_id"].endswith("_N")]
    with bad.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    res = subprocess.run([sys.executable, str(FX / "heldout_check.py"), str(bad)], capture_output=True, text=True)
    assert res.returncode == 1 and "needs S, R and N" in res.stderr


def test_template_check_reproduces_curb():
    res = template_checks(FX / "curb_sample.csv")
    for domain in ("crime", "roadworks"):
        assert [r["result"] for r in res[domain]] == ["identical"] * 5, res[domain]
    assert [r["result"] for r in res["weather"]] == ["identical apart from the wind value, converted to mph"] * 5, res["weather"]
    assert all(r["result"] == "differs by design" for r in res["transport"])


def test_transport_rendering_keeps_line_breaks():
    parts = render.notice_lines(NOTICE.format(type="live-update", title="Delays at Monument", frm="2 Nov 2026, 07:00", upd="2 Nov 2026, 07:05",
                                              body1="Trains are delayed", body2="Please allow extra time!"))
    assert parts["lines"] == ["Trains are delayed", "Please allow extra time!"]
    assert render.transport_text(parts) == "Delays at Monument. Effective from: 2 Nov 2026, 07:00. Trains are delayed. Please allow extra time!"
    assert render.page_time("2 Nov 2026, 07:00", 2026) == "2026-11-02T07:00:00+00:00"


def test_out_dir_inside_google_drive_is_refused(tmp_path):
    with pytest.raises(SystemExit):
        heldout(["sample", "--out-dir", str(tmp_path / "Library" / "CloudStorage" / "x"), "--seed", "1"])


def test_transport_date_time_is_last_updated_else_first_seen():
    parts = {"title": "Lift out of service", "from": None, "until": None, "lines": ["Use the help point"]}
    rec = {"structured": {"last_updated": "8 Oct 2026, 12:12"}, "first_seen": "2026-10-08T10:00:00Z", "fetched_at": "2026-10-08T10:00:00Z"}
    row = render.transport(rec, parts)
    assert (row["date_time"], row["date_time_fallback"]) == ("2026-10-08T12:12:00+01:00", False)
    row = render.transport({**rec, "structured": {}}, parts)
    assert (row["date_time"], row["date_time_fallback"]) == ("2026-10-08T11:00:00+01:00", True)    # first_seen, in UK time


def test_v1_weather_sentence_is_unchanged():
    from scraper.scrapers.metoffice import format_forecast_evidence
    step = {"time": "2026-04-13T11:00Z", "screenTemperature": 10.42, "windSpeed10m": 2.8, "probOfPrecipitation": 1, "significantWeatherCode": 1}
    assert format_forecast_evidence(step) == ("Met Office forecast for Newcastle upon Tyne: Sunny day, 10.42°C, wind 2.8 mph, "
                                              "1% chance of precipitation at 2026-04-13T11:00Z.")       # CURB weather_001


# (CURB v1 step: time, condition code, temp, wind m/s, pop) -> corrected CURB release's wind
# (CURB/Revision/corrected_release_weather/CHANGES.md, 24 Nov)
_CORRECTED_RELEASE = [("2026-04-13T11:00Z", 1, 10.42, 2.8, 1, "6.26"), ("2026-04-14T14:00Z", 12, 12.76, 3.09, 57, "6.91"),
                      ("2026-04-14T15:00Z", 7, 13.35, 3.64, 16, "8.14"), ("2026-04-14T16:00Z", 7, 13.08, 4.78, 10, "10.69"),
                      ("2026-04-14T17:00Z", 7, 12.17, 5.5, 9, "12.3"), ("2026-04-13T14:00Z", 10, 11.28, 3.21, 27, "7.18"),
                      ("2026-04-13T16:00Z", 10, 10.13, 4.3, 34, "9.62")]


def test_heldout_weather_matches_the_corrected_curb_release():
    rec = {"structured": {"time": "2026-04-13T11:00Z", "screenTemperature": 10.42, "windSpeed10m": 2.8,
                          "probOfPrecipitation": 1, "significantWeatherCode": 1}}
    assert render.weather(rec, "newcastle")["evidence_text"] == (      # corrected release, weather_001.yaml
        "Met Office forecast for Newcastle upon Tyne: Sunny day, 10.42°C, wind 6.26 mph, 1% chance of precipitation at 2026-04-13T11:00Z.")
    for t, code, temp, wind, pop, mph in _CORRECTED_RELEASE:
        rec = {"structured": {"time": t, "screenTemperature": temp, "windSpeed10m": wind, "probOfPrecipitation": pop,
                              "significantWeatherCode": code}}
        assert f", wind {mph} mph, {pop}% chance" in render.weather(rec, "newcastle")["evidence_text"], (wind, mph)


def test_street_manager_names_from_a_truncated_archive(tmp_path):
    from scraper.heldout.pool import street_manager_first_events
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i in range(3):
            z.writestr(f"NE{i}-01_permit_granted_event_2026-06-0{i + 1}_09-00-00-0000.json", "{}" * 50)
    cut = buf.getvalue()[: len(buf.getvalue()) - 120]        # the central directory is lost, as in June 2026's archive
    root = tmp_path / "drive"
    _put(root, "streetmanager_archive", "2026-09-23T00:42:38Z", "permit_2026_06", cut, "zip")
    rep: dict = {}
    first = street_manager_first_events(root, {"NE0", "NE1", "NE2"}, rep)
    assert first == {"NE0": "2026-06-01T09:00:00Z", "NE1": "2026-06-02T09:00:00Z", "NE2": "2026-06-03T09:00:00Z"}
    assert rep["from_local_headers"] == ["000000_permit_2026_06.zip: 3 names"] or rep["from_local_headers"][0].endswith(": 3 names")


def test_a_description_cut_at_the_500_character_source_limit_is_dropped(tmp_path, store, dev):
    cut = ("Excavate in carriageway to locate and repair a leak on the water main " * 8)[:500]
    whole = ("Excavate in carriageway to locate and repair a leak on the water main " * 8)[:499] + "."
    assert cut[-1] != "." and len(cut) == len(whole) == 500
    _put(store, "onenetwork", "2026-10-25T10:00:00Z", "tiles", {"features": [_works(21, "NE21", desc=cut), _works(22, "NE22", desc=whole)]})
    _, rows, meta = _pool(tmp_path, store, dev, "--max-evidence-chars", "0")
    assert meta["counts"]["counts"]["source_truncated"] == {"roadworks/newcastle": 1}
    assert "NE22" in {r["works_ref"] for r in rows} and "NE21" not in {r["works_ref"] for r in rows}


def test_items_in_an_exclusion_file_are_excluded(tmp_path, store, dev):
    out, rows, _ = _pool(tmp_path, store, dev)
    assert heldout(["sample", "--out-dir", str(out), "--seed", "3"]) == 0
    excl = tmp_path / "excluded_items.csv"
    excl.write_bytes((out / "02_sample/sample.csv").read_bytes())
    drawn = {r["item_key"] for r in csv.DictReader(excl.open(encoding="utf-8"))}
    out2, rows2, meta2 = _pool(tmp_path / "again", store, dev, "--exclude-items", str(excl))
    assert not drawn & {r["item_key"] for r in rows2}
    assert sum(meta2["counts"]["counts"]["excluded"].values()) == len(drawn) == len(rows) - len(rows2)
    assert meta2["settings"]["exclude_items"] == [str(excl)] and "exclude_items_0" in meta2["inputs"]


def test_reserve_is_seeded_disjoint_and_leaves_the_draw_alone(tmp_path, store, dev):
    out, rows, _ = _pool(tmp_path, store, dev)
    a, _ = draw_sample(rows, seed=5)
    res, rep = draw_reserve(rows, a, seed=5, n=3)
    assert [r["item_key"] for r in res] == [r["item_key"] for r in draw_reserve(rows, a, seed=5, n=3)[0]]
    assert not {r["item_key"] for r in res} & {r["item_key"] for r in a}
    assert all(v <= 3 for v in rep.values())
    sampled_runs = {(r["city"], r["model_run"]) for r in a if r["domain"] == "weather"}
    assert not sampled_runs & {(r["city"], r["model_run"]) for r in res if r["domain"] == "weather"}
    assert heldout(["sample", "--out-dir", str(out), "--seed", "5", "--reserve", "3"]) == 0
    assert [r["item_key"] for r in csv.DictReader((out / "02_sample/sample.csv").open(encoding="utf-8"))] == [r["item_key"] for r in a]
    assert (out / "02_sample/reserve.csv.meta.json").exists()


def test_replacements_take_the_reserve_in_order_and_keep_the_item_id(tmp_path, store, dev):
    out, rows, _ = _pool(tmp_path, store, dev)
    small = {("crime", "durham"): 2}
    a, _ = draw_sample(rows, seed=5, targets=small)
    res, _ = draw_reserve(rows, a, seed=5, n=3, targets=small)
    item = a[0]
    stratum = [r for r in res if (r["domain"], r["city"]) == (item["domain"], item["city"])]
    assert len(stratum) >= 2
    new, problems = apply_replacements(a, res, [{"item_id": item["item_id"], "reserve_id": stratum[0]["item_id"], "reason": "no place to move"}])
    swapped = next(r for r in new if r["item_id"] == item["item_id"])
    assert not problems and swapped["item_key"] == stratum[0]["item_key"] and swapped["replaced_item_key"] == item["item_key"]
    _, problems = apply_replacements(a, res, [{"item_id": item["item_id"], "reserve_id": stratum[1]["item_id"], "reason": ""}])
    assert any("out of reserve order" in p for p in problems) and any("no reason" in p for p in problems)
    # the first reserve item cannot carry the strategy either: it is replaced in turn by the next one
    new, problems = apply_replacements(a, res, [{"item_id": item["item_id"], "reserve_id": stratum[0]["item_id"], "reason": "no outcome"},
                                                {"item_id": item["item_id"], "reserve_id": stratum[1]["item_id"], "reason": "reserve: no outcome"}])
    swapped = next(r for r in new if r["item_id"] == item["item_id"])
    assert not problems and swapped["item_key"] == stratum[1]["item_key"] and swapped["reserve_id"] == stratum[1]["item_id"]
    assert swapped["replaced_item_key"] == item["item_key"]



def test_annotator_sheet_is_blind_one_pair_per_item_and_balanced(tmp_path, store, dev):
    out, _, _ = _pool(tmp_path, store, dev)
    assert heldout(["sample", "--out-dir", str(out), "--seed", "11"]) == 0
    assert heldout(["claims", "--out-dir", str(out), "--seed", "11"]) == 0
    sheet = list(csv.DictReader((out / "03_claims/claim_sheet.csv").open(encoding="utf-8")))
    for r in sheet:
        for slot in "SRN":
            r[f"{slot}_claim"] = f"claim {r['item_id']} {slot}"
    filled = tmp_path / "filled.csv"
    with filled.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(sheet[0])); w.writeheader(); w.writerows(sheet)
    assert heldout(["heldout", "--out-dir", str(out), "--sheet", str(filled)]) == 0
    hrows = {r["item_id"]: r for r in csv.DictReader((out / "03_claims/heldout.csv").open(encoding="utf-8"))}
    assert heldout(["annotator", "--out-dir", str(out), "--seed", "3"]) == 0
    a_sheet = list(csv.DictReader((out / "04_annotator/annotator_sheet.csv").open(encoding="utf-8")))
    key = list(csv.DictReader((out / "04_annotator/annotator_key.csv").open(encoding="utf-8")))
    # blind: no label, strategy or item id on the sheet; neutral IDs in order
    assert list(a_sheet[0]) == ["pair_id", "domain", "city", "evidence_text", "claim_text", "label", "note"]
    assert all(r["label"] == r["note"] == "" for r in a_sheet)
    assert [r["pair_id"] for r in a_sheet] == [f"P{k:03d}" for k in range(1, len(sheet) + 1)]
    # one pair per test item, and the key maps each pair back to its heldout row
    assert sorted(k["item_id"].rsplit("_", 1)[0] for k in key) == sorted(r["item_id"] for r in sheet)
    for s, k in zip(a_sheet, key):
        h = hrows[k["item_id"]]
        assert s["pair_id"] == k["pair_id"] and s["claim_text"] == h["claim_text"] and s["evidence_text"] == h["evidence_text"]
        assert k["label"] == h["label"] and k["claim_type"] == h["claim_type"]
    # slots balanced within each stratum: counts differ by at most one
    by = {}
    for k in key:
        h = hrows[k["item_id"]]
        by.setdefault((h["domain"], h["city"]), []).append(k["item_id"][-1])
    for slots in by.values():
        c = [slots.count(x) for x in "SRN"]
        assert max(c) - min(c) <= 1 and len(slots) == sum(c)
    # seeded: the same seed gives the same sheet, another seed a different order
    first = (out / "04_annotator/annotator_sheet.csv").read_bytes()
    assert heldout(["annotator", "--out-dir", str(out), "--seed", "3"]) == 0
    assert (out / "04_annotator/annotator_sheet.csv").read_bytes() == first
    # the page embeds every pair and nothing that gives a label away
    page = (out / "04_annotator/annotator_review.html").read_text(encoding="utf-8")
    assert "/*__PAIRS__*/" not in page and "__SHEET_SHA__" not in page
    data = json.loads(page.split("const PAIRS = ", 1)[1].split(";\nconst SHEET", 1)[0])
    assert [d["pair_id"] for d in data] == [r["pair_id"] for r in a_sheet]
    assert all(set(d) == {"pair_id", "domain", "city", "evidence_text", "claim_text"} for d in data)
    for k in key:
        assert k["item_id"] not in page and k["claim_type"] not in page
    meta = json.loads((out / "04_annotator/annotator_sheet.csv.meta.json").read_text())
    assert meta["settings"] == {"seed": 3} and meta["counts"]["pairs"] == len(sheet)
