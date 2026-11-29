import io
import json
import urllib.error
from datetime import datetime, timezone

import pytest

from app.ha_client import HAClient, HAError, number, parse_ts, read_token, reported_ts


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_returning(payload, seen):
    def opener(req, timeout):
        seen.append((req.get_method(), req.full_url, req.headers.get("Authorization"),
                     req.data and json.loads(req.data)))
        return Resp(json.dumps(payload).encode())
    return opener


def test_get_state_and_call_service():
    seen = []
    c = HAClient(base="http://supervisor/core/api", token="abc",
                 opener=opener_returning({"entity_id": "valve.x", "state": "closed"}, seen))
    assert c.get_state("valve.x")["state"] == "closed"
    c.call_service("valve", "close_valve", {"entity_id": "valve.x"})
    assert seen[0][:3] == ("GET", "http://supervisor/core/api/states/valve.x", "Bearer abc")
    assert seen[1][0] == "POST" and seen[1][1].endswith("/services/valve/close_valve")
    assert seen[1][3] == {"entity_id": "valve.x"}


def test_404_is_none_and_errors_raise():
    def not_found(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
    assert HAClient(token="t", opener=not_found).get_state("sensor.x") is None

    def broken(req, timeout):
        raise urllib.error.URLError("down")
    with pytest.raises(HAError):
        HAClient(token="t", opener=broken).get_state("sensor.x")
    with pytest.raises(HAError):
        HAClient(token="", opener=broken).get_state("sensor.x")


def test_token_from_s6_file(tmp_path):
    f = tmp_path / "SUPERVISOR_TOKEN"
    f.write_text("geheim\n")
    assert read_token({}, (str(f),)) == "geheim"
    assert read_token({"SUPERVISOR_TOKEN": "env"}, (str(f),)) == "env"


def test_timestamps_and_numbers():
    expected = datetime(2026, 11, 29, 19, 31, 11, 630036, tzinfo=timezone.utc).timestamp()
    assert parse_ts("2026-11-29T20:31:11.630036+01:00") == pytest.approx(expected, abs=1e-6)
    assert parse_ts("2026-11-29T19:31:11.630036Z") == pytest.approx(expected, abs=1e-6)
    assert parse_ts("kaputt") is None
    st = {"state": "5357.2", "last_updated": "2026-11-29T11:07:02+01:00",
          "last_reported": "2026-11-29T20:31:11+01:00"}
    assert reported_ts(st) == parse_ts(st["last_reported"])
    assert reported_ts({"last_updated": st["last_updated"]}) == parse_ts(st["last_updated"])
    assert number(st) == 5357.2
    assert number({"state": "unavailable"}) is None
    assert number({"state": "nan"}) is None
