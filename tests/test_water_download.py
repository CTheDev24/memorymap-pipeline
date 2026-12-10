import json
from types import SimpleNamespace

import geopandas as gpd
import osmnx as ox
import pytest
import requests
from osmnx._errors import ResponseStatusCodeError

from memorymap_pipeline import water_download as download
from memorymap_pipeline.water import WATER_TAGS, download_water_polygons

ERROR_PAGE = ('<!DOCTYPE html><html><body><p>Error: runtime error: open64: 2 '
              'No such file or directory /opt/osm/db//osm3s_osm_base Unix_Socket</p></body></html>')
SERVERS = ["https://bad.test/api/interpreter", "https://good.test/api/interpreter"]


def response(url, payload=None, status=200, text=None, method="POST"):
    result = requests.Response()
    result.status_code = status
    result.reason = "test response"
    result.url = url
    result.request = requests.Request(method, url).prepare()
    result._content = (text if text is not None else json.dumps(payload)).encode()
    return result


@pytest.mark.parametrize("bad", [
    {"text": ERROR_PAGE},
    {"payload": {"elements": [], "remark": "runtime error: Query timed out"}},
    {"payload": {"elements": []}, "status": 429},
    {"payload": {"elements": []}, "status": 403},
    {"payload": {"elements": []}, "status": 406},
    {"payload": {"elements": []}, "status": 504},
    {"payload": {"unexpected": []}},
    {"payload": {"elements": "not a list"}},
])
def test_native_osmnx_fails_over_rejects_partial_and_reuses_valid_cache(monkeypatch, tmp_path, bad):
    """Exercise requests hooks and OSMnx's real geometry/cache path, not a fake GDF."""
    monkeypatch.setattr(download, "OVERPASS_ENDPOINTS", SERVERS)
    monkeypatch.setattr(ox.settings, "cache_folder", tmp_path)
    monkeypatch.setattr(ox.settings, "use_cache", True)
    monkeypatch.setattr(ox._http, "_config_dns", lambda *args: None)
    original_options = ox.settings.requests_kwargs
    original_server = ox.settings.overpass_url
    original_timeout = ox.settings.requests_timeout
    original_rate_limit = ox.settings.overpass_rate_limit
    calls = []
    points = [(-80.843, 35.227), (-80.842, 35.227), (-80.842, 35.228), (-80.843, 35.228)]
    good = {"elements": [
        *[{"type": "node", "id": i, "lon": lon, "lat": lat}
          for i, (lon, lat) in enumerate(points, 1)],
        {"type": "way", "id": 42, "nodes": [1, 2, 3, 4, 1], "tags": {"natural": "water"}},
    ]}

    def send(adapter, request, **kwargs):
        assert request.method == "POST"  # no status polling or unbounded internal retries
        calls.append(request.url)
        return response(request.url, **bad) if request.url == SERVERS[0] else response(request.url, good)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)

    def query():
        return ox.features_from_bbox((-80.844, 35.226, -80.841, 35.229), tags=WATER_TAGS)

    features = download.query_water_with_fallback(ox, query)
    assert calls == SERVERS
    assert list(features.index) == [("way", 42)]
    assert features.geometry.iloc[0].is_valid
    assert features.geometry.iloc[0].area == pytest.approx(0.000001)
    assert len(list(tmp_path.glob("*.json"))) == 1  # no HTML/partial/error response cached
    monkeypatch.setattr(download, "OVERPASS_ENDPOINTS", [SERVERS[1]])
    cached = download.query_water_with_fallback(ox, query)
    assert calls == SERVERS
    assert cached.geometry.iloc[0].equals(features.geometry.iloc[0])
    assert ox.settings.requests_kwargs is original_options
    assert ox.settings.overpass_url == original_server
    assert ox.settings.requests_timeout == original_timeout
    assert ox.settings.overpass_rate_limit == original_rate_limit


@pytest.mark.parametrize("setting", ["overpass_url", "overpass_endpoint"])
def test_legacy_and_modern_server_settings_are_scoped_and_normalized(monkeypatch, setting):
    monkeypatch.setattr(download, "OVERPASS_ENDPOINTS", SERVERS)
    callbacks = []
    options = {"hooks": {"response": lambda reply, **kwargs: callbacks.append(reply)}}
    settings = SimpleNamespace(**{setting: "https://original.test/api"}, requests_timeout=99,
                               requests_kwargs=options, overpass_rate_limit=True)
    original = vars(settings).copy()
    seen = []

    def query():
        seen.append(getattr(settings, setting))
        assert settings.requests_timeout == download.OVERPASS_TIMEOUT
        assert not settings.overpass_rate_limit
        assert len(settings.requests_kwargs["hooks"]["response"]) == 2
        if len(seen) == 1:
            raise requests.Timeout("temporarily unavailable")
        return "complete"

    assert download.query_water_with_fallback(SimpleNamespace(settings=settings), query) == "complete"
    assert seen == [server.removesuffix("/interpreter") for server in SERVERS]
    assert vars(settings) == original
    assert settings.requests_kwargs is options
    assert callable(options["hooks"]["response"])


@pytest.mark.parametrize("radius", [None, 1500.0])
def test_strict_water_failure_keeps_full_barrier_query_and_reports_no_html(monkeypatch, radius):
    calls = []
    original_options = ox.settings.requests_kwargs
    original_server = ox.settings.overpass_url

    def fetch(*args, **kwargs):
        calls.append((args, kwargs))
        raise ResponseStatusCodeError("'overpass.kumi.systems' responded: 200 OK " + ERROR_PAGE)

    monkeypatch.setattr(ox, "features_from_point", fetch)
    monkeypatch.setattr(ox, "features_from_bbox", fetch)
    with pytest.raises(ValueError, match="barriers could not be verified") as caught:
        download_water_polygons((35.2, 35.3, -80.9, -80.8), 35.25, -80.85,
                                {}, 100, 100, radius_m=radius, strict=True)
    assert len(calls) == len(download.OVERPASS_ENDPOINTS)
    assert all(kwargs["tags"] == WATER_TAGS for _, kwargs in calls)
    assert "Retry generation" in str(caught.value)
    assert "HTML error page (HTTP 200)" in str(caught.value)
    assert "<!DOCTYPE" not in str(caught.value) and "Unix_Socket" not in str(caught.value)
    assert ox.settings.requests_kwargs is original_options
    assert ox.settings.overpass_url == original_server


@pytest.mark.parametrize("radius", [None, 1500.0])
def test_water_loader_recovers_and_preserves_geographic_arguments(monkeypatch, radius):
    calls = []

    def fetch(*args, **kwargs):
        calls.append((args, kwargs))
        if len(calls) == 1:
            raise requests.ConnectionError("offline")
        return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")

    monkeypatch.setattr(ox, "features_from_point", fetch)
    monkeypatch.setattr(ox, "features_from_bbox", fetch)
    assert download_water_polygons((35.2, 35.3, -80.9, -80.8), 35.25, -80.85,
                                   {}, 100, 100, radius_m=radius, strict=True) == []
    assert len(calls) == 2 and calls[0] == calls[1]
    assert calls[0][1]["tags"] == WATER_TAGS
    if radius is not None:
        assert calls[0][0] == ((35.25, -80.85),) and calls[0][1]["dist"] == radius
    else:
        assert calls[0][0] == ((-80.9, 35.2, -80.8, 35.3),)


@pytest.mark.parametrize("error", [ValueError("invalid geometry"), TypeError("invalid API arguments"),
                                   requests.HTTPError(response=response(SERVERS[0], status=400))])
def test_invalid_configuration_does_not_retry_other_servers(monkeypatch, error):
    calls = []
    original = ox.settings.requests_kwargs

    def query():
        calls.append(True)
        raise error

    with pytest.raises(type(error)):
        download.query_water_with_fallback(ox, query)
    assert len(calls) == 1 and ox.settings.requests_kwargs is original


def test_status_requests_are_not_mistaken_for_overpass_json():
    reply = response("https://example.test/api/status", text="Connected as: test", method="GET")
    assert download._validate_water_response(reply) is reply
