import concurrent.futures
import hashlib
import io
import os
import sys
import tarfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from mmdb_test_helper import build_synthetic_geolite2_city_mmdb

from ai.groq.tool_orchestrator import execute_tool_safely
from ai.prompts.system_prompt import build_user_context_block
from app import create_app
from core.config import parse_trusted_proxy_count
from services.geoip_updater import update_geolite2_database
from services.location_service import (
    GeoIPDatabaseManager,
    build_location_record,
    hash_ip_cache_key,
    normalize_public_ip,
)
from services.weather_service import detect_and_get_weather_context, format_location_source_note


def _write_test_mmdb(target: Path, entries: list[tuple[str, dict]], *, build_epoch: int | None = None) -> Path:
    raw = build_synthetic_geolite2_city_mmdb(entries, build_epoch=build_epoch)
    target.write_bytes(raw)
    return target


def _standard_indian_entries() -> list[tuple[str, dict]]:
    return [
        (
            "49.36.0.0/16",
            {
                "country": {"iso_code": "IN", "names": {"en": "India"}},
                "subdivisions": [{"iso_code": "GJ", "names": {"en": "Gujarat"}}],
                "city": {"names": {"en": "Ahmedabad"}},
                "location": {
                    "latitude": 23.0258,
                    "longitude": 72.5873,
                    "accuracy_radius": 20,
                    "time_zone": "Asia/Kolkata",
                },
            },
        ),
        (
            "103.21.124.0/22",
            {
                "country": {"iso_code": "IN", "names": {"en": "India"}},
                "subdivisions": [
                    {"iso_code": "DL", "names": {"en": "Delhi"}},
                    {"names": {"en": "New Delhi District"}},
                ],
                "city": {"names": {"en": "New Delhi"}},
                "location": {
                    "latitude": 28.6139,
                    "longitude": 77.2090,
                    "accuracy_radius": 10,
                    "time_zone": "Asia/Kolkata",
                },
            },
        ),
        (
            "106.51.0.0/16",
            {
                "country": {"iso_code": "IN", "names": {"en": "India"}},
                "subdivisions": [{"iso_code": "KA", "names": {"en": "Karnataka"}}],
                "city": {"names": {"en": "Bengaluru"}},
                "location": {
                    "latitude": 12.9716,
                    "longitude": 77.5946,
                    "accuracy_radius": 500,  # Broad VPN / carrier NAT uncertainty
                    "time_zone": "Asia/Kolkata",
                },
            },
        ),
        (
            "117.200.0.0/16",
            {
                # Missing city & coords (country + state only)
                "country": {"iso_code": "IN", "names": {"en": "India"}},
                "subdivisions": [{"iso_code": "GJ", "names": {"en": "Gujarat"}}],
            },
        ),
        (
            "203.110.0.0/16",
            {
                # City present but missing coordinates
                "country": {"iso_code": "IN", "names": {"en": "India"}},
                "subdivisions": [{"iso_code": "MH", "names": {"en": "Maharashtra"}}],
                "city": {"names": {"en": "Pune"}},
                "location": {"accuracy_radius": 25, "time_zone": "Asia/Kolkata"},
            },
        ),
        (
            "2405:201::/32",
            {
                "country": {"iso_code": "IN", "names": {"en": "India"}},
                "subdivisions": [{"iso_code": "MH", "names": {"en": "Maharashtra"}}],
                "city": {"names": {"en": "Mumbai"}},
                "location": {
                    "latitude": 19.0760,
                    "longitude": 72.8777,
                    "accuracy_radius": 15,
                    "time_zone": "Asia/Kolkata",
                },
            },
        ),
    ]


def test_geolite2_ipv4_ipv6_missing_fields_and_invalid_ips(tmp_path):
    db_file = _write_test_mmdb(tmp_path / "GeoLite2-City.mmdb", _standard_indian_entries())
    mgr = GeoIPDatabaseManager(db_file)

    try:
        # 1. Known Ahmedabad IPv4 fixture
        ahm = mgr.lookup_ip("49.36.10.25")
        assert ahm["city"] == "Ahmedabad"
        assert ahm["state_or_region"] == "Gujarat"
        assert ahm["district"] is None  # Never invented when GeoLite2 provides only state subdivision
        assert ahm["country"] == "India"
        assert ahm["country_code"] == "IN"
        assert ahm["timezone"] == "Asia/Kolkata"
        assert ahm["accuracy_radius_km"] == 20.0
        assert ahm["source"] == "ip_geolocation"
        assert ahm["confidence"] == "medium"

        # 2. Other Indian cities: Delhi (with genuine secondary district) & IPv6 Mumbai & IPv4-mapped IPv6
        delhi = mgr.lookup_ip("103.21.124.8")
        assert delhi["city"] == "New Delhi"
        assert delhi["state_or_region"] == "Delhi"
        assert delhi["district"] == "New Delhi District"
        assert delhi["confidence"] == "medium"

        mumbai = mgr.lookup_ip("2405:201:4001::1")
        assert mumbai["city"] == "Mumbai"
        assert mumbai["state_or_region"] == "Maharashtra"
        assert mumbai["accuracy_radius_km"] == 15.0
        assert mumbai["source"] == "ip_geolocation"

        mapped = mgr.lookup_ip("::ffff:49.36.10.25")
        assert mapped["city"] == "Ahmedabad"

        # 3. Broad VPN/NAT range (500 km radius) -> honest very_low confidence
        vpn_blr = mgr.lookup_ip("106.51.12.9")
        assert vpn_blr["city"] == "Bengaluru"
        assert vpn_blr["accuracy_radius_km"] == 500.0
        assert vpn_blr["confidence"] == "very_low"

        # 4. Missing city -> city remains None (never fabricated!)
        no_city = mgr.lookup_ip("117.200.5.5")
        assert no_city["city"] is None
        assert no_city["state_or_region"] == "Gujarat"
        assert no_city["country"] == "India"
        assert no_city["confidence"] == "low"

        # 5. Missing coordinates -> latitude/longitude remain None, confidence low
        no_coords = mgr.lookup_ip("203.110.2.3")
        assert no_coords["city"] == "Pune"
        assert no_coords["latitude"] is None
        assert no_coords["longitude"] is None
        assert no_coords["confidence"] == "low"

        # 6. Private, loopback, CGNAT, reserved, and malformed IPs rejected cleanly
        bad_ips = [
            None,
            "",
            "invalid-ip",
            "127.0.0.1",
            "10.0.0.5",
            "172.16.10.1",
            "192.168.1.100",
            "100.64.1.2",
            "169.254.169.254",
            "::1",
            "::ffff:127.0.0.1",
            "fc00::1",
            "8.8.8.8, 49.36.10.25",
            "fe80::1%eth0",
        ]
        for raw_ip in bad_ips:
            assert normalize_public_ip(raw_ip) is None
            res = mgr.lookup_ip(raw_ip)
            assert res["source"] == "unavailable"
            assert res["city"] is None
    finally:
        mgr.close()


def test_proxy_fix_trusted_chain_spoofing_direct_and_misconfigured(tmp_path):
    db_file = _write_test_mmdb(tmp_path / "GeoLite2-City.mmdb", _standard_indian_entries())
    mgr = GeoIPDatabaseManager(db_file)
    db_sqlite = tmp_path / "proxy_test.db"

    try:
        # Incorrect config bounds checked strictly
        assert parse_trusted_proxy_count("-1") == 0
        assert parse_trusted_proxy_count("99") == 0
        assert parse_trusted_proxy_count("invalid") == 0
        assert parse_trusted_proxy_count("1") == 1

        # 1. Direct server (TRUSTED_PROXY_COUNT=0): ignores spoofed X-Forwarded-For!
        direct_app = create_app(
            {
                "TESTING": True,
                "DATABASE_URL": f"sqlite:///{db_sqlite.as_posix()}",
                "TRUSTED_PROXY_COUNT": 0,
                "GEOIP_MANAGER": mgr,
            }
        )
        direct_client = direct_app.test_client()
        spoofed_direct = direct_client.get(
            "/api/location/resolve",
            headers={"X-Forwarded-For": "49.36.10.25"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        )
        assert spoofed_direct.status_code == 200
        assert spoofed_direct.get_json()["source"] == "unavailable"

        # Direct request coming from real public peer works without proxy headers
        real_direct = direct_client.get(
            "/api/location/resolve",
            environ_base={"REMOTE_ADDR": "49.36.10.25"},
        )
        assert real_direct.get_json()["city"] == "Ahmedabad"

        # 2. Render-style 1-hop trusted proxy (TRUSTED_PROXY_COUNT=1)
        proxied_app = create_app(
            {
                "TESTING": True,
                "DATABASE_URL": f"sqlite:///{db_sqlite.as_posix()}",
                "TRUSTED_PROXY_COUNT": 1,
                "GEOIP_MANAGER": mgr,
            }
        )
        proxied_client = proxied_app.test_client()

        # Attacker sends spoofed leftmost XFF "103.21.124.8" (Delhi); Render proxy appends real client "49.36.10.25"
        spoof_chain = proxied_client.get(
            "/api/health",
            headers={"X-Forwarded-For": "103.21.124.8, 49.36.10.25"},
            environ_base={"REMOTE_ADDR": "10.0.0.10"},
        )
        health_json = spoof_chain.get_json()
        assert health_json["location"]["city"] == "Ahmedabad"
        assert health_json["location"]["source"] == "ip_geolocation"
        assert "49.36.10.25" not in str(health_json)

        # User cannot submit ?ip= query override to manipulate location
        query_override = proxied_client.get(
            "/api/location/resolve?ip=103.21.124.8",
            headers={"X-Forwarded-For": "49.36.10.25"},
            environ_base={"REMOTE_ADDR": "10.0.0.10"},
        )
        assert query_override.get_json()["city"] == "Ahmedabad"

        # Misconfigured/private rightmost proxy IP cannot leak spoofed left header
        bad_xff = proxied_client.get(
            "/api/location/resolve",
            headers={"X-Forwarded-For": "49.36.10.25, 192.168.1.50"},
            environ_base={"REMOTE_ADDR": "10.0.0.10"},
        )
        assert bad_xff.get_json()["source"] == "unavailable"
    finally:
        mgr.close()


@patch("services.groq_service.Groq")
def test_unauthenticated_chat_weather_context_and_query_override(mock_groq_cls, tmp_path):
    db_file = _write_test_mmdb(tmp_path / "GeoLite2-City.mmdb", _standard_indian_entries())
    mgr = GeoIPDatabaseManager(db_file)
    db_sqlite = tmp_path / "chat_ip_loc.db"
    test_app = create_app(
        {
            "TESTING": True,
            "DATABASE_URL": f"sqlite:///{db_sqlite.as_posix()}",
            "TRUSTED_PROXY_COUNT": 1,
            "GEOIP_MANAGER": mgr,
        }
    )
    client = test_app.test_client()

    mock_inst = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = "Approximate weather noted."
    mock_choice.message.tool_calls = None
    mock_comp = MagicMock()
    mock_comp.choices = [mock_choice]
    mock_inst.chat.completions.create.return_value = mock_comp
    mock_groq_cls.return_value = mock_inst

    try:
        # Unauthenticated visitor hits /api/chat while attempting to spoof client_info.location -> ignored!
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_testkey12345"}):
            resp = client.post(
                "/api/chat",
                json={
                    "messages": [{"role": "user", "content": "Suggest places near me"}],
                    "client_info": {"ip": "103.21.124.8", "location": {"city": "SpoofCity"}},
                },
                headers={"X-Forwarded-For": "49.36.10.25"},
                environ_base={"REMOTE_ADDR": "10.0.0.10"},
            )
            assert resp.status_code == 200

        sent_system_prompt = mock_inst.chat.completions.create.call_args.kwargs["messages"][0]["content"]
        assert "User Approximate City: Ahmedabad" in sent_system_prompt
        assert "SpoofCity" not in sent_system_prompt
        assert "49.36.10.25" not in sent_system_prompt
        assert "23.0258" not in sent_system_prompt

        # Weather lookup uses IP coords when radius <= 50 km, prefers city lookup when > 50 km, and user_query overrides!
        ahm_loc = mgr.lookup_ip("49.36.10.25")
        vpn_blr_loc = mgr.lookup_ip("106.51.12.9")  # radius 500 km > 50 km
        no_coords_pune = mgr.lookup_ip("203.110.2.3")  # missing coords

        with (
            patch("services.weather_service.get_weather_by_coords", return_value="COORDS_WEATHER") as mock_coords,
            patch("services.weather_service.get_weather_by_city", return_value="CITY_WEATHER") as mock_city,
        ):
            assert detect_and_get_weather_context("What is the current weather?", {"location": ahm_loc}) == "COORDS_WEATHER"
            assert "approximate ip geolocation" in mock_coords.call_args.kwargs["source_note"].lower()
            assert "gps" not in format_location_source_note(ahm_loc).lower()
            mock_city.assert_not_called()

            # Uncertain 500 km IP radius prefers city-based weather lookup
            assert detect_and_get_weather_context("What is the weather?", {"location": vpn_blr_loc}) == "CITY_WEATHER"
            mock_city.assert_called_once()
            mock_city.reset_mock()

            # Missing IP coords uses city lookup cleanly
            assert detect_and_get_weather_context("Weather today?", {"location": no_coords_pune}) == "CITY_WEATHER"
            mock_city.assert_called_once()
            mock_city.reset_mock()

            # Explicit user query city overrides IP-detected Ahmedabad
            assert detect_and_get_weather_context("Weather in Tokyo right now?", {"location": ahm_loc}) == "CITY_WEATHER"
            assert mock_city.call_args[0][0] == "Tokyo"

        # Unavailable location asks honestly for a city instead of inventing one
        unavail_out = execute_tool_safely("get_weather", {"location": "current"}, {"location": build_location_record(source="unavailable")}, [])
        assert "unavailable" in unavail_out.lower()
    finally:
        mgr.close()


def test_privacy_hmac_cache_keys_and_zero_ip_logs(tmp_path, caplog):
    db_file = _write_test_mmdb(tmp_path / "GeoLite2-City.mmdb", _standard_indian_entries())
    mgr = GeoIPDatabaseManager(db_file, cache_ttl_s=0.15)
    try:
        with caplog.at_level("DEBUG"):
            r1 = mgr.lookup_ip("49.36.10.25")
            r2 = mgr.lookup_ip("49.36.10.25")
            assert r1["city"] == "Ahmedabad"
            assert r2["city"] == "Ahmedabad"
            # Cache key uses ephemeral HMAC-SHA256 digest, never raw IP
            digest = hash_ip_cache_key("49.36.10.25")
            assert all(digest == k[1] and "49.36" not in str(k) for k in mgr._cache)
            assert "49.36.10.25" not in caplog.text

            # Cache expires cleanly after TTL
            time.sleep(0.2)
            r3 = mgr.lookup_ip("49.36.10.25")
            assert r3["city"] == "Ahmedabad"

        assert "User City" not in build_user_context_block({"location": r1})
        block = build_user_context_block({"location": r1})
        assert "User Approximate City: Ahmedabad" in block
        assert "23.0258" not in block
    finally:
        mgr.close()


def test_database_missing_expired_failed_update_and_concurrent_hotswap(tmp_path):
    # 1. Missing database reports unavailable cleanly
    missing_mgr = GeoIPDatabaseManager(tmp_path / "missing.mmdb")
    assert missing_mgr.lookup_ip("49.36.10.25")["source"] == "unavailable"

    # 2. Expired DB warns & degrades confidence to low (and rejects if GEOLITE2_REJECT_EXPIRED=true)
    old_epoch = int((datetime.now(UTC) - timedelta(days=90)).timestamp())
    expired_path = _write_test_mmdb(tmp_path / "expired.mmdb", _standard_indian_entries(), build_epoch=old_epoch)
    exp_mgr = GeoIPDatabaseManager(expired_path, max_age_days=45, reject_expired=False)
    strict_mgr = GeoIPDatabaseManager(expired_path, max_age_days=45, reject_expired=True)
    try:
        degraded = exp_mgr.lookup_ip("49.36.10.25")
        assert degraded["city"] == "Ahmedabad"
        assert degraded["confidence"] == "low"
        assert strict_mgr.lookup_ip("49.36.10.25")["source"] == "unavailable"
    finally:
        exp_mgr.close()
        strict_mgr.close()

    # 3. Failed updater retains existing database untouched
    live_path = _write_test_mmdb(tmp_path / "GeoLite2-City.mmdb", _standard_indian_entries())
    live_mgr = GeoIPDatabaseManager(live_path)
    try:
        assert live_mgr.lookup_ip("49.36.10.25")["city"] == "Ahmedabad"

        bad_cred_res = update_geolite2_database(
            target_path=live_path, account_id="", license_key="", manager=live_mgr
        )
        assert bad_cred_res.ok is False
        assert bad_cred_res.preserved_existing is True
        assert live_mgr.lookup_ip("49.36.10.25")["city"] == "Ahmedabad"

        # Prepare updated MMDB tar.gz where 49.36.0.0/16 now resolves to Gandhinagar
        updated_entries = [
            (
                "49.36.0.0/16",
                {
                    "country": {"iso_code": "IN", "names": {"en": "India"}},
                    "subdivisions": [{"iso_code": "GJ", "names": {"en": "Gujarat"}}],
                    "city": {"names": {"en": "Gandhinagar"}},
                    "location": {"latitude": 23.2156, "longitude": 72.6369, "accuracy_radius": 15},
                },
            )
        ]
        new_mmdb_bytes = build_synthetic_geolite2_city_mmdb(updated_entries)
        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
            info = tarfile.TarInfo("GeoLite2-City_20261207/GeoLite2-City.mmdb")
            info.size = len(new_mmdb_bytes)
            tf.addfile(info, io.BytesIO(new_mmdb_bytes))
        good_tar_bytes = tar_buf.getvalue()
        good_sha256 = hashlib.sha256(good_tar_bytes).hexdigest()

        # Checksum mismatch failure preserves original Ahmedabad DB
        bad_sha_resp = MagicMock(status_code=200, text=f"{'0' * 64}  GeoLite2-City.tar.gz\n")
        bad_tar_cm = MagicMock()
        bad_tar_cm.__enter__.return_value = MagicMock(status_code=200, iter_bytes=lambda chunk_size=65536: [good_tar_bytes])
        bad_tar_cm.__exit__.return_value = False
        mock_http = MagicMock()
        mock_http.get.return_value = bad_sha_resp
        mock_http.stream.return_value = bad_tar_cm
        mock_http.__enter__.return_value = mock_http
        mock_http.__exit__.return_value = False

        with patch("services.geoip_updater.httpx.Client", return_value=mock_http):
            fail_res = update_geolite2_database(
                target_path=live_path, account_id="12345", license_key="valid_lic", manager=live_mgr
            )
        assert fail_res.ok is False
        assert fail_res.preserved_existing is True
        assert live_mgr.lookup_ip("49.36.10.25")["city"] == "Ahmedabad"

        # Valid update swaps DB cleanly during concurrent active lookups and invalidates cache
        good_sha_resp = MagicMock(status_code=200, text=f"{good_sha256}  GeoLite2-City.tar.gz\n")
        good_tar_cm = MagicMock()
        good_tar_cm.__enter__.return_value = MagicMock(status_code=200, iter_bytes=lambda chunk_size=65536: [good_tar_bytes])
        good_tar_cm.__exit__.return_value = False
        mock_http.get.return_value = good_sha_resp
        mock_http.stream.return_value = good_tar_cm

        def _worker(_i: int):
            return live_mgr.lookup_ip("49.36.10.25")["city"]

        with (
            patch("services.geoip_updater.httpx.Client", return_value=mock_http),
            concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool,
        ):
            pre_futures = [pool.submit(_worker, i) for i in range(12)]
            upd_res = update_geolite2_database(
                target_path=live_path, account_id="12345", license_key="valid_lic", manager=live_mgr
            )
            post_futures = [pool.submit(_worker, i) for i in range(12)]
            results = [f.result() for f in pre_futures + post_futures]

        assert upd_res.ok is True
        assert all(city in ("Ahmedabad", "Gandhinagar") for city in results)
        # Immediately post-update, cache invalidation guarantees fresh Gandhinagar result
        assert live_mgr.lookup_ip("49.36.10.25")["city"] == "Gandhinagar"
    finally:
        live_mgr.close()
