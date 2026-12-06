import os
import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from ai.groq.tool_orchestrator import execute_tool_safely
from ai.prompts.system_prompt import build_user_context_block
from services.location_service import (
    _ip_location_cache,
    _reverse_geocode_cache,
    classify_gps_accuracy,
    evaluate_location_quality,
    get_ip_fallback_location,
    resolve_location_from_providers,
    reverse_geocode_coords,
    sanitize_client_location,
)


def test_accuracy_quality_tiers_and_validation():
    assert classify_gps_accuracy(10.0) == "excellent"
    assert classify_gps_accuracy(25.0) == "excellent"
    assert classify_gps_accuracy(65.0) == "good"
    assert classify_gps_accuracy(300.0) == "moderate"
    assert classify_gps_accuracy(1500.0) == "low"
    assert classify_gps_accuracy(5000.0) == "very_low"
    assert classify_gps_accuracy(None) == "unknown"

    # Invalid coordinates rejected
    assert sanitize_client_location({"latitude": 99.0, "longitude": 72.5}) is None
    assert sanitize_client_location({"latitude": 0.0, "longitude": 0.0}) is None
    assert sanitize_client_location({"latitude": float("nan"), "longitude": 72.5}) is None

    # Stale timestamp flagged properly
    old_ts = (datetime.now(UTC) - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    q = evaluate_location_quality(
        latitude=23.01,
        longitude=72.51,
        accuracy_m=20.0,
        source="gps",
        geocoding_confidence="high",
        timestamp=old_ts,
    )
    assert q["is_stale"] is True
    assert q["confidence"] == "low"


def test_geographical_hierarchy_resolution_variants():
    # 1. Inside Ahmedabad city (synthetic coords)
    inside = resolve_location_from_providers(
        {
            "city": "Ahmedabad",
            "locality": "Navrangpura",
            "principalSubdivision": "Gujarat",
            "countryName": "India",
            "countryCode": "IN",
            "localityInfo": {
                "administrative": [
                    {"name": "Gujarat", "adminLevel": 4, "description": "state of India"},
                    {"name": "Ahmedabad district", "adminLevel": 5, "description": "district of Gujarat"},
                ]
            },
        },
        None,
        23.03,
        72.56,
        accuracy_m=22.0,
    )
    assert inside["city"] == "Ahmedabad"
    assert inside["locality"] == "Navrangpura"
    assert inside["district"] == "Ahmedabad"
    assert inside["confidence"] == "high"
    assert inside["status"] == "AUTO_DETECTED"

    # 2. Daskroi locality + Ahmedabad district with LOW-accuracy GPS
    bdc_daskroi = {
        "city": "Daskroi",
        "locality": "Daskroi",
        "principalSubdivision": "Gujarat",
        "countryName": "India",
        "localityInfo": {
            "administrative": [
                {"name": "Ahmedabad district", "adminLevel": 5, "description": "district of Gujarat"},
                {"name": "Daskroi", "adminLevel": 6, "description": "Taluka in Ahmedabad district, Gujarat, India"},
            ]
        },
    }
    coarse_daskroi = resolve_location_from_providers(bdc_daskroi, None, 22.96, 72.67, accuracy_m=15000.0)
    assert coarse_daskroi["locality"] == "Daskroi"
    assert coarse_daskroi["subdistrict"] == "Daskroi"
    assert coarse_daskroi["district"] == "Ahmedabad"
    assert coarse_daskroi["city"] == "Ahmedabad"
    assert coarse_daskroi["accuracy_quality"] == "very_low"
    assert coarse_daskroi["confidence"] == "low"

    # 3. High-accuracy GPS outside Ahmedabad city preserves Daskroi (no blind rewrite!)
    precise_daskroi = resolve_location_from_providers(bdc_daskroi, None, 22.89, 72.60, accuracy_m=30.0)
    assert precise_daskroi["locality"] == "Daskroi"
    assert precise_daskroi["city"] == "Daskroi"
    assert precise_daskroi["district"] == "Ahmedabad"

    # 4. Nearby village with Nominatim confirmation
    village_res = resolve_location_from_providers(
        bdc_daskroi,
        {
            "address": {
                "village": "Jetalpur",
                "county": "Daskroi Taluka",
                "state_district": "Ahmedabad",
                "state": "Gujarat",
                "country": "India",
            }
        },
        22.89,
        72.59,
        accuracy_m=35.0,
    )
    assert village_res["locality"] == "Jetalpur"
    assert village_res["city"] == "Jetalpur"
    assert village_res["subdistrict"] == "Daskroi Taluka"
    assert village_res["district"] == "Ahmedabad"

    # 5. Same locality name in two different districts preserves distinct district
    r1 = resolve_location_from_providers(
        {"city": "Rampur", "locality": "Rampur", "localityInfo": {"administrative": [{"name": "District Alpha district", "adminLevel": 5}]}},
        None,
        21.1,
        72.1,
        accuracy_m=40.0,
    )
    r2 = resolve_location_from_providers(
        {"city": "Rampur", "locality": "Rampur", "localityInfo": {"administrative": [{"name": "District Beta district", "adminLevel": 5}]}},
        None,
        22.2,
        73.2,
        accuracy_m=40.0,
    )
    assert r1["district"] == "District Alpha"
    assert r2["district"] == "District Beta"

    # 6. Missing city and missing district handled gracefully; conflicting city vs Nominatim prefers settlement
    missing_fields = resolve_location_from_providers({"locality": "Riverside Ward"}, None, 24.1, 74.1, accuracy_m=80.0)
    assert missing_fields["city"] == "Riverside Ward"
    assert missing_fields["district"] is None

    conflict = resolve_location_from_providers(
        {
            "city": "NeighborTaluka",
            "locality": "West Sector",
            "localityInfo": {
                "administrative": [
                    {"name": "Ahmedabad district", "adminLevel": 5, "description": "district of Gujarat"},
                    {"name": "NeighborTaluka", "adminLevel": 6, "description": "Taluka"},
                ]
            },
        },
        {"address": {"city": "Ahmedabad", "neighbourhood": "Bopal", "state_district": "Ahmedabad"}},
        23.03,
        72.46,
        accuracy_m=50.0,
    )
    assert conflict["city"] == "Ahmedabad"
    assert conflict["neighbourhood"] == "Bopal"


def test_reverse_geocode_rounded_cache_and_provider_failures():
    _reverse_geocode_cache.clear()
    with patch(
        "services.location_service._safe_get_json",
        side_effect=[
            {"city": "Ahmedabad", "locality": "Vastrapur", "principalSubdivision": "Gujarat", "countryName": "India"},
        ],
    ) as mock_get:
        first = reverse_geocode_coords(23.035111, 72.529111, accuracy_m=40.0, use_nominatim_tiebreaker=False)
        second = reverse_geocode_coords(23.035199, 72.529199, accuracy_m=18.0, use_nominatim_tiebreaker=False)
        assert first is not None and second is not None
        assert first["city"] == "Ahmedabad"
        assert second["accuracy_m"] == 18.0
        assert mock_get.call_count == 1  # Rounded cache hit!

    _reverse_geocode_cache.clear()
    with patch("services.location_service._safe_get_json", side_effect=RuntimeError("outage")):
        assert reverse_geocode_coords(25.123, 75.123) is None


def test_https_only_ip_fallback_and_graceful_failure():
    _ip_location_cache.clear()
    with patch("services.location_service._safe_get_json", return_value=None):
        assert get_ip_fallback_location("8.8.8.8") is None

    _ip_location_cache.clear()
    called_urls: list[str] = []

    def fake_https(url, **_kwargs):
        called_urls.append(url)
        if "ipwho.is" in url:
            return None
        return {
            "latitude": 23.0258,
            "longitude": 72.5873,
            "city": "Ahmedabad",
            "region": "Gujarat",
            "country_name": "India",
            "country_code": "IN",
        }

    with patch("services.location_service._safe_get_json", side_effect=fake_https):
        res = get_ip_fallback_location("8.8.4.4")
        assert res is not None
        assert res["status"] == "IP_ESTIMATED"
        assert res["accuracy_quality"] == "approximate_ip"
        assert res["confidence"] == "low"
        assert all(u.startswith("https://") for u in called_urls)


def test_ai_prompt_privacy_and_tool_coordinate_consistency():
    # LLM system prompt receives city/locality/region/source metadata, NEVER raw lat/lon coordinates
    block = build_user_context_block(
        {
            "location": {
                "latitude": 22.9612,
                "longitude": 72.6745,
                "locality": "Daskroi",
                "city": "Ahmedabad",
                "district": "Ahmedabad",
                "state": "Gujarat",
                "country": "India",
                "source": "gps",
                "status": "AUTO_DETECTED",
                "confidence": "low",
            }
        }
    )
    assert "User City: Ahmedabad" in block
    assert "User Locality: Daskroi" in block
    assert "22.9612" not in block
    assert "72.6745" not in block

    # Weather uses actual coordinates; Web search for local query adds city/state without raw coords
    with patch("ai.groq.tool_orchestrator.web_search", return_value={"results": []}) as mock_search:
        execute_tool_safely(
            "web_search",
            {"query": "best coffee near me"},
            client_info={
                "location": {
                    "latitude": 22.9612,
                    "longitude": 72.6745,
                    "city": "Ahmedabad",
                    "state": "Gujarat",
                }
            },
            collected_sources=[],
        )
        sent_query = mock_search.call_args[0][0]
        assert "Ahmedabad" in sent_query
        assert "22.9612" not in sent_query

    # Weather respects manual selection note cleanly
    with patch("ai.groq.tool_orchestrator.get_weather_by_coords", return_value="OK") as mock_w:
        execute_tool_safely(
            "get_weather",
            {"location": "current"},
            client_info={
                "location": {
                    "latitude": 23.0258,
                    "longitude": 72.5873,
                    "city": "Ahmedabad",
                    "state": "Gujarat",
                    "source": "manual",
                }
            },
            collected_sources=[],
        )
        assert "user-selected city coordinates" in mock_w.call_args.kwargs["source_note"]


def test_privacy_no_raw_coordinates_logged(caplog):
    from services.weather_service import get_weather_by_coords

    _reverse_geocode_cache.clear()
    _ip_location_cache.clear()
    with caplog.at_level("DEBUG"):
        with patch("services.location_service._safe_get_json", side_effect=RuntimeError("boom")):
            reverse_geocode_coords(23.123456, 72.654321)
        with patch("services.weather_service.httpx.Client") as mock_client:
            mock_client.return_value.__enter__.return_value.get.return_value.status_code = 500
            get_weather_by_coords(23.123456, 72.654321, "Ahmedabad, Gujarat")
    assert "23.123456" not in caplog.text
    assert "72.654321" not in caplog.text
