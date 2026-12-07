import concurrent.futures
import hashlib
import io
import os
import sys
import tarfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from mmdb_test_helper import build_synthetic_geolite2_city_mmdb

from ai.groq.tool_orchestrator import execute_tool_safely
from ai.prompts.system_prompt import build_user_context_block
from app import create_app
from core.config import parse_trusted_proxy_count
from services.geoip_updater import (
    ensure_geolite2_database,
    trigger_background_geolite2_ensure,
    update_geolite2_database,
)
from services.geoip_updater import (
    main as geoip_updater_main,
)
from services.location_service import (
    GeoIPDatabaseManager,
    build_location_record,
    classify_client_ip,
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


def _make_tar_and_sha(entries: list[tuple[str, dict]]) -> tuple[bytes, str]:
    raw_mmdb = build_synthetic_geolite2_city_mmdb(entries)
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("GeoLite2-City_test/GeoLite2-City.mmdb")
        info.size = len(raw_mmdb)
        tf.addfile(info, io.BytesIO(raw_mmdb))
    tar_bytes = tar_buf.getvalue()
    return tar_bytes, hashlib.sha256(tar_bytes).hexdigest()


def test_ephemeral_startup_initialization_fresh_skip_cooldown_and_multiworker_lock(tmp_path):
    ephemeral_db = tmp_path / "ephemeral" / "GeoLite2-City.mmdb"
    tar_bytes, sha_hex = _make_tar_and_sha(_standard_indian_entries())

    # 1. Without MaxMind credentials: zero HTTP requests, --ensure exits 0, app boots & degrades gracefully
    with (
        patch("services.geoip_updater.httpx.Client") as mock_http_cls,
        patch.dict(
            os.environ,
            {
                "GEOLITE2_DB_PATH": str(ephemeral_db),
                "MAXMIND_ACCOUNT_ID": "",
                "MAXMIND_LICENSE_KEY": "",
            },
        ),
    ):
        res_no_creds = ensure_geolite2_database()
        assert res_no_creds.ok is False
        assert res_no_creds.skipped is True
        assert res_no_creds.reason == "missing_credentials"
        assert geoip_updater_main(["--ensure"]) == 0
        mock_http_cls.assert_not_called()

        app_no_creds = create_app(
            {
                "TESTING": False,
                "DATABASE_URL": f"sqlite:///{(tmp_path / 'boot_no_creds.db').as_posix()}",
                "GEOIP_MANAGER": GeoIPDatabaseManager(ephemeral_db),
            }
        )
        health_res = app_no_creds.test_client().get("/api/health")
        assert health_res.status_code == 200
        assert health_res.get_json()["location"]["source"] == "unavailable"
        app_no_creds.extensions["geoip_manager"].close()

    # 2. With MaxMind credentials on empty ephemeral filesystem: downloads once, then skips repeated calls
    download_calls = {"n": 0}

    def _build_good_client(*_args, **_kwargs):
        download_calls["n"] += 1
        client = MagicMock()
        client.get.return_value = MagicMock(status_code=200, text=f"{sha_hex}  GeoLite2-City.tar.gz\n")
        stream_cm = MagicMock()
        stream_cm.__enter__.return_value = MagicMock(
            status_code=200, iter_bytes=lambda chunk_size=65536: [tar_bytes]
        )
        stream_cm.__exit__.return_value = False
        client.stream.return_value = stream_cm
        client.__enter__.return_value = client
        client.__exit__.return_value = False
        return client

    mgr = GeoIPDatabaseManager(ephemeral_db)
    try:
        with (
            patch("services.geoip_updater.httpx.Client", side_effect=_build_good_client),
            patch.dict(
                os.environ,
                {
                    "GEOLITE2_DB_PATH": str(ephemeral_db),
                    "MAXMIND_ACCOUNT_ID": "99999",
                    "MAXMIND_LICENSE_KEY": "valid_lic_1",
                },
            ),
        ):
            assert geoip_updater_main(["--ensure"]) == 0
            assert download_calls["n"] == 1
            assert mgr.lookup_ip("49.36.10.25")["city"] == "Ahmedabad"

            # Subsequent startup / worker invocations see valid fresh DB -> ZERO repeated downloads!
            second_res = ensure_geolite2_database(manager=mgr)
            assert second_res.ok is True
            assert second_res.skipped is True
            assert second_res.reason == "fresh"
            assert trigger_background_geolite2_ensure(manager=mgr) is False
            assert download_calls["n"] == 1
    finally:
        mgr.close()

    # 3. Stale DB + failing MaxMind update retains existing DB & activates failure cooldown (no retry storm)
    stale_epoch = int((datetime.now(UTC) - timedelta(days=10)).timestamp())
    _write_test_mmdb(ephemeral_db, _standard_indian_entries(), build_epoch=stale_epoch)
    fail_mgr = GeoIPDatabaseManager(ephemeral_db, max_age_days=45)
    fail_calls = {"n": 0}

    def _build_503_client(*_args, **_kwargs):
        fail_calls["n"] += 1
        client = MagicMock()
        client.get.return_value = MagicMock(status_code=503, text="service unavailable")
        client.__enter__.return_value = client
        client.__exit__.return_value = False
        return client

    try:
        with patch("services.geoip_updater.httpx.Client", side_effect=_build_503_client):
            r_fail = ensure_geolite2_database(
                target_path=ephemeral_db,
                account_id="99999",
                license_key="bad_or_outage_key",
                manager=fail_mgr,
                update_interval_days=7,
                failure_cooldown_s=3600,
            )
            assert r_fail.ok is False
            assert r_fail.preserved_existing is True
            assert fail_calls["n"] == 1
            assert fail_mgr.lookup_ip("49.36.10.25")["city"] == "Ahmedabad"

            # Immediate second call with identical creds respects cooldown -> ZERO extra HTTP calls!
            r_cool = ensure_geolite2_database(
                target_path=ephemeral_db,
                account_id="99999",
                license_key="bad_or_outage_key",
                manager=fail_mgr,
                update_interval_days=7,
                failure_cooldown_s=3600,
            )
            assert r_cool.ok is True
            assert r_cool.skipped is True
            assert r_cool.reason == "cooldown"
            assert fail_calls["n"] == 1

        # Fixed credentials immediately bypass stale cooldown and succeed
        fresh_tar, fresh_sha = _make_tar_and_sha(
            [
                (
                    "49.36.0.0/16",
                    {
                        "country": {"iso_code": "IN", "names": {"en": "India"}},
                        "subdivisions": [{"iso_code": "GJ", "names": {"en": "Gujarat"}}],
                        "city": {"names": {"en": "Surat"}},
                        "location": {"latitude": 21.1702, "longitude": 72.8311, "accuracy_radius": 20},
                    },
                )
            ]
        )

        def _build_recovery_client(*_args, **_kwargs):
            client = MagicMock()
            client.get.return_value = MagicMock(status_code=200, text=f"{fresh_sha}  GeoLite2-City.tar.gz\n")
            stream_cm = MagicMock()
            stream_cm.__enter__.return_value = MagicMock(
                status_code=200, iter_bytes=lambda chunk_size=65536: [fresh_tar]
            )
            stream_cm.__exit__.return_value = False
            client.stream.return_value = stream_cm
            client.__enter__.return_value = client
            client.__exit__.return_value = False
            return client

        with patch("services.geoip_updater.httpx.Client", side_effect=_build_recovery_client):
            r_rec = ensure_geolite2_database(
                target_path=ephemeral_db,
                account_id="99999",
                license_key="fixed_key",
                manager=fail_mgr,
                update_interval_days=7,
                failure_cooldown_s=3600,
            )
        assert r_rec.ok is True
        assert fail_mgr.lookup_ip("49.36.10.25")["city"] == "Surat"
    finally:
        fail_mgr.close()

    # 4. Concurrent multi-worker / multi-thread contention runs ONLY ONE download
    race_db = tmp_path / "race" / "GeoLite2-City.mmdb"
    race_mgr = GeoIPDatabaseManager(race_db)
    race_calls = {"n": 0}
    started_ev = threading.Event()
    release_ev = threading.Event()

    def _slow_download_client(*_args, **_kwargs):
        race_calls["n"] += 1
        started_ev.set()
        release_ev.wait(timeout=2.0)
        return _build_good_client()

    try:
        with (
            patch("services.geoip_updater.httpx.Client", side_effect=_slow_download_client),
            concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool,
        ):
            f1 = pool.submit(
                ensure_geolite2_database,
                target_path=race_db,
                account_id="99999",
                license_key="race_key",
                manager=race_mgr,
            )
            assert started_ev.wait(timeout=2.0)
            f_others = [
                pool.submit(
                    ensure_geolite2_database,
                    target_path=race_db,
                    account_id="99999",
                    license_key="race_key",
                    manager=race_mgr,
                )
                for _ in range(3)
            ]
            # Wait briefly so competing callers hit lock contention before f1 finishes
            other_results = [f.result() for f in f_others]
            release_ev.set()
            r1 = f1.result()

        assert r1.ok is True
        assert race_calls["n"] == 1
        assert all(r.ok and r.skipped and r.reason in ("in_progress", "fresh") for r in other_results)
    finally:
        race_mgr.close()


def test_safe_geoip_diagnostics_readiness_ip_classification_and_privacy(tmp_path, caplog):
    """
    Verify safe GeoIP diagnostics:
    - Readiness booleans for missing DB, present-but-uninitialized/corrupt DB, and loaded DB
    - Client IP classification (`public`, `private_or_reserved`, `invalid`, `missing`)
    - Lookup outcomes (`found`, `not_found`, `skipped_no_reader`, `invalid_client_ip`)
    - `/api/health` geoip readiness block + updater logs without leaking secrets, paths, or IPs
    """
    # 1. Direct IP classification checks
    assert classify_client_ip("49.36.10.25") == ("49.36.10.25", "public")
    assert classify_client_ip("10.28.242.133") == (None, "private_or_reserved")
    assert classify_client_ip("127.0.0.1") == (None, "private_or_reserved")
    assert classify_client_ip("not-an-ip") == (None, "invalid")
    assert classify_client_ip("") == (None, "missing")
    assert classify_client_ip(None) == (None, "missing")

    # 2. Missing database readiness & lookup outcome
    missing_path = tmp_path / "missing" / "GeoLite2-City.mmdb"
    missing_mgr = GeoIPDatabaseManager(missing_path)
    try:
        st_missing = missing_mgr.status()
        assert st_missing["db_present"] is False
        assert st_missing["db_loaded"] is False
        assert st_missing["reader_initialized"] is False
        assert st_missing["database_expired"] is False
        assert st_missing["database_available"] is False

        rec, diag = missing_mgr.lookup_ip_with_diagnostics("49.36.10.25")
        assert rec["source"] == "unavailable"
        assert diag == {
            "client_ip_class": "public",
            "lookup_outcome": "skipped_no_reader",
            "fallback_provider": "none",
            "fallback_status": "disabled",
        }
    finally:
        missing_mgr.close()

    # 3. Database present on disk, reader NOT initialized (before lookup AND when corrupt)
    valid_path = _write_test_mmdb(tmp_path / "GeoLite2-City.mmdb", _standard_indian_entries())
    lazy_mgr = GeoIPDatabaseManager(valid_path)
    try:
        st_uninit = lazy_mgr.status(initialize=False)
        assert st_uninit["db_present"] is True
        assert st_uninit["db_loaded"] is False
        assert st_uninit["reader_initialized"] is False
        assert st_uninit["database_available"] is False

        # Initialize via public IP hit & not-found public IP
        rec_hit, diag_hit = lazy_mgr.lookup_ip_with_diagnostics("49.36.10.25")
        assert rec_hit["city"] == "Ahmedabad"
        assert diag_hit == {
            "client_ip_class": "public",
            "lookup_outcome": "found",
            "fallback_provider": "none",
            "fallback_status": "disabled",
        }

        st_ready = lazy_mgr.status()
        assert st_ready["db_present"] is True
        assert st_ready["db_loaded"] is True
        assert st_ready["reader_initialized"] is True
        assert st_ready["database_expired"] is False
        assert st_ready["database_available"] is True

        rec_miss, diag_miss = lazy_mgr.lookup_ip_with_diagnostics("8.8.8.8")
        assert rec_miss["source"] == "unavailable"
        assert diag_miss == {
            "client_ip_class": "public",
            "lookup_outcome": "not_found",
            "fallback_provider": "none",
            "fallback_status": "disabled",
        }

        rec_priv, diag_priv = lazy_mgr.lookup_ip_with_diagnostics("10.0.0.5")
        assert rec_priv["source"] == "unavailable"
        assert diag_priv == {"client_ip_class": "private_or_reserved", "lookup_outcome": "invalid_client_ip"}
    finally:
        lazy_mgr.close()

    corrupt_path = tmp_path / "corrupt.mmdb"
    corrupt_path.write_bytes(b"not-a-valid-mmdb")
    corrupt_mgr = GeoIPDatabaseManager(corrupt_path)
    try:
        st_corrupt = corrupt_mgr.status()
        assert st_corrupt["db_present"] is True
        assert st_corrupt["db_loaded"] is False
        assert st_corrupt["reader_initialized"] is False
        assert st_corrupt["database_available"] is False
    finally:
        corrupt_mgr.close()

    # 4. /api/health geoip readiness block & zero sensitive info in response/logs
    caplog.clear()
    secret_key = "super_secret_maxmind_key_999"
    public_test_ip = "49.36.10.25"
    private_proxy_ip = "10.28.242.133"
    app = create_app({"TESTING": True, "GEOIP_MANAGER": GeoIPDatabaseManager(valid_path), "TRUSTED_PROXY_COUNT": 1})
    try:
        client = app.test_client()
        with caplog.at_level("INFO"):
            resp_pub = client.get(
                "/api/health",
                headers={"X-Forwarded-For": public_test_ip},
                environ_base={"REMOTE_ADDR": private_proxy_ip},
            )
            assert resp_pub.status_code == 200
            body_pub = resp_pub.get_json()
            assert body_pub["geoip"] == {
                "db_present": True,
                "db_loaded": True,
                "reader_initialized": True,
                "database_expired": False,
                "database_available": True,
                "trusted_proxy_hops": 1,
                "trust_cf_connecting_ip": False,
                "ip_extraction_source": "proxy_fix",
                "client_ip_class": "public",
                "lookup_outcome": "found",
                "fallback_enabled": True,
                "fallback_provider": "none",
                "fallback_status": "disabled",
            }
            # Ensure no paths, raw IPs, or secrets appear anywhere in /api/health JSON
            serialized = str(body_pub)
            assert str(valid_path) not in serialized
            assert public_test_ip not in serialized
            assert private_proxy_ip not in serialized

            resp_priv = client.get(
                "/api/health",
                headers={"X-Forwarded-For": private_proxy_ip},
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            assert resp_priv.status_code == 200
            assert resp_priv.get_json()["geoip"]["client_ip_class"] == "private_or_reserved"
            assert resp_priv.get_json()["geoip"]["lookup_outcome"] == "invalid_client_ip"

            # Verify updater logs distinguish HTTP 401 and timeout cleanly without leaking secrets
            def _auth_fail_client(*_args, **_kwargs):
                c = MagicMock()
                c.get.return_value = MagicMock(status_code=401, text="Unauthorized")
                c.__enter__.return_value = c
                c.__exit__.return_value = False
                return c

            with patch("services.geoip_updater.httpx.Client", side_effect=_auth_fail_client):
                r_401 = update_geolite2_database(
                    target_path=tmp_path / "dl" / "GeoLite2-City.mmdb",
                    account_id="acct-123",
                    license_key=secret_key,
                )
                assert r_401.ok is False
                assert r_401.reason == "http_401"

            def _timeout_client(*_args, **_kwargs):
                c = MagicMock()
                c.get.side_effect = httpx.ReadTimeout("timed out")
                c.__enter__.return_value = c
                c.__exit__.return_value = False
                return c

            with patch("services.geoip_updater.httpx.Client", side_effect=_timeout_client):
                r_to = update_geolite2_database(
                    target_path=tmp_path / "dl" / "GeoLite2-City.mmdb",
                    account_id="acct-123",
                    license_key=secret_key,
                )
                assert r_to.ok is False
                assert r_to.reason == "timeout"

        log_text = caplog.text
        assert secret_key not in log_text
        assert "acct-123" not in log_text
        assert public_test_ip not in log_text
        assert private_proxy_ip not in log_text
        assert "HTTP authentication failure (401)" in log_text
        assert "HTTP request timeout" in log_text
    finally:
        app.extensions["geoip_manager"].close()


def test_cloudflare_connecting_ip_proxy_verification_and_spoofing(tmp_path, caplog):
    """
    Verify defense-in-depth CF-Connecting-IP handling:
    - Ignored on direct requests (TRUSTED_PROXY_COUNT=0) even if TRUST_CF_CONNECTING_IP=True
    - Ignored when immediate TCP peer is public/untrusted (anti-bypass)
    - Ignored when TRUST_CF_CONNECTING_IP=False (default)
    - Rejects forged private/comma-injected CF-Connecting-IP without falling back to XFF
    - Works reliably across variable-length X-Forwarded-For chains behind internal Render peer
    - Falls back cleanly to ProxyFix when CF-Connecting-IP is missing
    - Never logs raw IPs or forwarding headers
    """
    db_file = _write_test_mmdb(tmp_path / "GeoLite2-City.mmdb", _standard_indian_entries())
    mgr = GeoIPDatabaseManager(db_file)
    try:
        # 1. Direct request (TRUSTED_PROXY_COUNT=0) -> forged CF-Connecting-IP ignored
        direct_app = create_app(
            {
                "TESTING": True,
                "TRUSTED_PROXY_COUNT": 0,
                "TRUST_CF_CONNECTING_IP": True,
                "GEOIP_MANAGER": mgr,
            }
        )
        direct_client = direct_app.test_client()
        r_direct = direct_client.get(
            "/api/health",
            headers={"CF-Connecting-IP": "49.36.10.25", "X-Forwarded-For": "103.21.124.8"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        ).get_json()
        assert r_direct["location"]["source"] == "unavailable"
        assert r_direct["geoip"]["ip_extraction_source"] == "direct"
        assert r_direct["geoip"]["client_ip_class"] == "private_or_reserved"

        # 2. Default TRUST_CF_CONNECTING_IP=False behind proxy -> CF-Connecting-IP ignored
        default_app = create_app(
            {
                "TESTING": True,
                "TRUSTED_PROXY_COUNT": 1,
                "TRUST_CF_CONNECTING_IP": False,
                "GEOIP_MANAGER": mgr,
            }
        )
        r_default = (
            default_app.test_client()
            .get(
                "/api/health",
                headers={"CF-Connecting-IP": "49.36.10.25", "X-Forwarded-For": "10.226.90.65"},
                environ_base={"REMOTE_ADDR": "10.28.242.133"},
            )
            .get_json()
        )
        assert r_default["location"]["source"] == "unavailable"
        assert r_default["geoip"]["ip_extraction_source"] == "proxy_fix"
        assert r_default["geoip"]["client_ip_class"] == "private_or_reserved"

        # 3. Trusted proxy + TRUST_CF_CONNECTING_IP=True
        cf_app = create_app(
            {
                "TESTING": True,
                "TRUSTED_PROXY_COUNT": 1,
                "TRUST_CF_CONNECTING_IP": True,
                "GEOIP_MANAGER": mgr,
            }
        )
        cf_client = cf_app.test_client()

        with caplog.at_level("INFO"):
            # 3a. Variable-length XFF chains (2, 3, 4 hops) behind internal Render peer -> picks CF-Connecting-IP
            for xff in (
                "49.36.10.25, 10.226.90.65",
                "49.36.10.25, 172.71.195.123, 10.226.90.65",
                "103.21.124.8, 49.36.10.25, 172.71.195.123, 10.226.90.65",
            ):
                res = cf_client.get(
                    "/api/health",
                    headers={
                        "CF-Connecting-IP": "49.36.10.25",
                        "CF-Ray": "8f1234567890abcd-BOM",
                        "X-Forwarded-For": xff,
                    },
                    environ_base={"REMOTE_ADDR": "10.28.242.133"},
                ).get_json()
                assert res["location"]["city"] == "Ahmedabad"
                assert res["geoip"]["ip_extraction_source"] == "cf_connecting_ip"
                assert res["geoip"]["client_ip_class"] == "public"
                assert res["geoip"]["lookup_outcome"] == "found"

            # 3b. Direct untrusted public peer spoofing CF-Connecting-IP -> ignored!
            r_untrusted = cf_client.get(
                "/api/health",
                headers={"CF-Connecting-IP": "49.36.10.25", "CF-Ray": "8f1234567890abcd-BOM"},
                environ_base={"REMOTE_ADDR": "103.21.124.8"},
            ).get_json()
            assert r_untrusted["location"]["city"] == "New Delhi"
            assert r_untrusted["geoip"]["ip_extraction_source"] == "proxy_fix"

            # 3c. Forged private or comma-injected CF-Connecting-IP -> rejected, never falls back to XFF
            for bad_cf, expected_cls in (
                ("10.0.0.99", "private_or_reserved"),
                ("49.36.10.25, 103.21.124.8", "invalid"),
            ):
                r_bad = cf_client.get(
                    "/api/health",
                    headers={
                        "CF-Connecting-IP": bad_cf,
                        "CF-Ray": "8f1234567890abcd-BOM",
                        "X-Forwarded-For": "103.21.124.8, 10.226.90.65",
                    },
                    environ_base={"REMOTE_ADDR": "10.28.242.133"},
                ).get_json()
                assert r_bad["location"]["source"] == "unavailable"
                assert r_bad["geoip"]["ip_extraction_source"] == "cf_connecting_ip"
                assert r_bad["geoip"]["client_ip_class"] == expected_cls
                assert r_bad["geoip"]["lookup_outcome"] == "invalid_client_ip"

            # 3d. Direct-origin access through private internal peer with forged CF-Connecting-IP (no CF provenance)
            r_direct_priv = cf_client.get(
                "/api/health",
                headers={"CF-Connecting-IP": "49.36.10.25", "X-Forwarded-For": "10.226.90.65"},
                environ_base={"REMOTE_ADDR": "10.28.242.133"},
            ).get_json()
            assert r_direct_priv["location"]["source"] == "unavailable"
            assert r_direct_priv["geoip"]["ip_extraction_source"] == "proxy_fix"
            assert r_direct_priv["geoip"]["client_ip_class"] == "private_or_reserved"

            # 3e. Missing CF-Connecting-IP -> falls back cleanly to ProxyFix
            r_missing_cf = cf_client.get(
                "/api/health",
                headers={"X-Forwarded-For": "10.226.90.65"},
                environ_base={"REMOTE_ADDR": "10.28.242.133"},
            ).get_json()
            assert r_missing_cf["location"]["source"] == "unavailable"
            assert r_missing_cf["geoip"]["ip_extraction_source"] == "proxy_fix"
            assert r_missing_cf["geoip"]["client_ip_class"] == "private_or_reserved"

            # 3f. Forged CF-Ray with private-only or missing X-Forwarded-For -> CF-Connecting-IP rejected
            for bad_xff in ("", "10.226.90.65, 192.168.1.5"):
                r_forged_ray = cf_client.get(
                    "/api/health",
                    headers={
                        "CF-Connecting-IP": "49.36.10.25",
                        "CF-Ray": "forged-ray-id",
                        "X-Forwarded-For": bad_xff,
                    },
                    environ_base={"REMOTE_ADDR": "10.28.242.133"},
                ).get_json()
                assert r_forged_ray["location"]["source"] == "unavailable"
                assert r_forged_ray["geoip"]["ip_extraction_source"] == "proxy_fix"

            # 3g. Malformed CF-Connecting-IP, malformed XFF, and whitespace CF-Ray -> rejected safely
            r_malformed_cf = cf_client.get(
                "/api/health",
                headers={
                    "CF-Connecting-IP": "not-an-ip",
                    "CF-Ray": "8f1234567890abcd-BOM",
                    "X-Forwarded-For": "49.36.10.25, 10.226.90.65",
                },
                environ_base={"REMOTE_ADDR": "10.28.242.133"},
            ).get_json()
            assert r_malformed_cf["location"]["source"] == "unavailable"
            assert r_malformed_cf["geoip"]["client_ip_class"] == "invalid"

            r_ws_ray = cf_client.get(
                "/api/health",
                headers={
                    "CF-Connecting-IP": "49.36.10.25",
                    "CF-Ray": "   ",
                    "X-Forwarded-For": "bad-ip, 10.226.90.65",
                },
                environ_base={"REMOTE_ADDR": "10.28.242.133"},
            ).get_json()
            assert r_ws_ray["location"]["source"] == "unavailable"
            assert r_ws_ray["geoip"]["ip_extraction_source"] == "proxy_fix"

            # 3h. Internal/private network caller with no forwarding headers -> unavailable
            r_internal = cf_client.get(
                "/api/health",
                environ_base={"REMOTE_ADDR": "10.28.242.133"},
            ).get_json()
            assert r_internal["location"]["source"] == "unavailable"
            assert r_internal["geoip"]["client_ip_class"] == "private_or_reserved"

        for sensitive in ("49.36.10.25", "103.21.124.8", "172.71.195.123", "10.226.90.65", "10.28.242.133"):
            assert sensitive not in caplog.text
    finally:
        mgr.close()


def test_multitier_city_fallback_and_caching_for_country_only_geolite2(tmp_path, caplog):
    """
    Verify multi-tier fallback:
    - When primary GeoLite2-City returns country-only (India, city=None, 1000 km),
      free HTTPS fallback (ipwho.is -> ipapi.co) upgrades to city + region.
    - When primary GeoLite2-City already has verified city, zero external calls occur.
    - Result is cached via HMAC digest so subsequent requests make zero HTTP calls.
    - Raw IPs are never logged during fallback.
    """
    db_file = _write_test_mmdb(
        tmp_path / "GeoLite2-City.mmdb",
        [
            *_standard_indian_entries(),
            (
                "106.51.0.0/16",
                {
                    "country": {"iso_code": "IN", "names": {"en": "India"}},
                    "location": {"latitude": 21.9974, "longitude": 79.0011, "accuracy_radius": 1000},
                },
            ),
        ],
    )
    mgr = GeoIPDatabaseManager(db_file, cache_ttl_s=900.0)
    calls = []

    def _fake_fail(_url, **_kwargs):
        calls.append("fail")
        return MagicMock(status_code=429, json=lambda: {})

    def _fake_ipinfo(url, **_kwargs):
        calls.append(url)
        if "ipinfo.io" in url:
            return MagicMock(
                status_code=200,
                json=lambda: {
                    "city": "Bengaluru",
                    "region": "Karnataka",
                    "country": "IN",
                    "loc": "12.9716,77.5946",
                    "timezone": "Asia/Kolkata",
                },
            )
        return MagicMock(status_code=500, json=lambda: {})

    try:
        with caplog.at_level("INFO"):
            # 1. Verified city in GeoLite2 (Jio 49.36.10.25) -> zero external fallback calls
            with patch("services.location_service.httpx.get", side_effect=_fake_ipinfo):
                rec_jio, diag_jio = mgr.lookup_ip_with_diagnostics("49.36.10.25", allow_external_fallback=True)
                assert rec_jio["city"] == "Ahmedabad"
                assert diag_jio["fallback_status"] == "not_needed"
                assert len(calls) == 0

            # 2. Transient 429 on fallback must NOT cache country-only result for 900s!
            with patch("services.location_service.httpx.get", side_effect=_fake_fail):
                rec_err, diag_err = mgr.lookup_ip_with_diagnostics("106.51.10.5", allow_external_fallback=True)
                assert rec_err["country"] == "India"
                assert rec_err["city"] is None
                assert diag_err["fallback_status"] == "no_city_or_error"

            # Reset cooldown as if 60s elapsed -> retry succeeds via ipinfo.io and caches
            mgr._fallback_cooldown_until = 0.0
            calls.clear()
            with patch("services.location_service.httpx.get", side_effect=_fake_ipinfo):
                rec_act, diag_act = mgr.lookup_ip_with_diagnostics("106.51.10.5", allow_external_fallback=True)
                assert rec_act["city"] == "Bengaluru"
                assert rec_act["state_or_region"] == "Karnataka"
                assert rec_act["country"] == "India"
                assert rec_act["source"] == "ip_geolocation"
                assert diag_act["lookup_outcome"] == "found"
                assert diag_act["fallback_provider"] == "ipinfo.io"
                assert diag_act["fallback_status"] == "succeeded"
                assert len(calls) == 1

                # 3. Cached repeat lookup -> zero additional external HTTP calls
                rec_cached, diag_cached = mgr.lookup_ip_with_diagnostics("106.51.10.5", allow_external_fallback=True)
                assert rec_cached["city"] == "Bengaluru"
                assert diag_cached["fallback_status"] == "cached"
                assert len(calls) == 1

        assert "106.51.10.5" not in caplog.text
        assert "49.36.10.25" not in caplog.text
    finally:
        mgr.close()


def test_fallback_timeout_429_invalid_json_outage_and_cooldown(tmp_path):
    """
    Verify all three fallback providers under timeout, HTTP 429, invalid JSON, and total outage:
    - ReadTimeout on ipinfo.io falls through to ipwho.is
    - HTTP 429 on ipinfo.io + invalid JSON on ipwho.is falls through to ipapi.co
    - Total ConnectError outage sets 60s cooldown and never caches stale country-only result
    """
    db_file = _write_test_mmdb(
        tmp_path / "GeoLite2-City.mmdb",
        [
            (
                "106.51.0.0/16",
                {
                    "country": {"iso_code": "IN", "names": {"en": "India"}},
                    "location": {"latitude": 21.9974, "longitude": 79.0011, "accuracy_radius": 1000},
                },
            ),
        ],
    )
    mgr = GeoIPDatabaseManager(db_file, cache_ttl_s=900.0)
    try:
        # 1. Timeout on ipinfo.io -> falls through to ipwho.is
        def _timeout_then_ipwho(url, **_kwargs):
            if "ipinfo.io" in url:
                raise httpx.ReadTimeout("timeout")
            if "ipwho.is" in url:
                return MagicMock(
                    status_code=200,
                    json=lambda: {
                        "success": True,
                        "city": "Chennai",
                        "region": "Tamil Nadu",
                        "country": "India",
                        "country_code": "IN",
                        "latitude": 13.0827,
                        "longitude": 80.2707,
                    },
                )
            return MagicMock(status_code=500, json=lambda: {})

        with patch("services.location_service.httpx.get", side_effect=_timeout_then_ipwho):
            rec1, diag1 = mgr.lookup_ip_with_diagnostics("106.51.10.5", allow_external_fallback=True)
            assert rec1["city"] == "Chennai"
            assert diag1["fallback_provider"] == "ipwho.is"
            assert diag1["fallback_status"] == "succeeded"

        # Clear cache and test HTTP 429 + invalid JSON -> falls through to ipapi.co
        mgr.invalidate_cache()

        def _429_and_bad_json_then_ipapi(url, **_kwargs):
            if "ipinfo.io" in url:
                return MagicMock(status_code=429, json=lambda: {})
            if "ipwho.is" in url:
                bad = MagicMock(status_code=200)
                bad.json.side_effect = ValueError("invalid json")
                return bad
            return MagicMock(
                status_code=200,
                json=lambda: {
                    "city": "Hyderabad",
                    "region": "Telangana",
                    "country_name": "India",
                    "country_code": "IN",
                    "latitude": 17.385,
                    "longitude": 78.4867,
                },
            )

        with patch("services.location_service.httpx.get", side_effect=_429_and_bad_json_then_ipapi):
            rec2, diag2 = mgr.lookup_ip_with_diagnostics("106.51.20.5", allow_external_fallback=True)
            assert rec2["city"] == "Hyderabad"
            assert diag2["fallback_provider"] == "ipapi.co"
            assert diag2["fallback_status"] == "succeeded"

        # 3. Total outage -> cooldown active & stale country-only result NOT cached for 900s
        mgr.invalidate_cache()
        outage_calls = {"n": 0}

        def _total_outage(_url, **_kwargs):
            outage_calls["n"] += 1
            raise httpx.ConnectError("network down")

        with patch("services.location_service.httpx.get", side_effect=_total_outage):
            rec_out, diag_out = mgr.lookup_ip_with_diagnostics("106.51.30.5", allow_external_fallback=True)
            assert rec_out["country"] == "India"
            assert rec_out["city"] is None
            assert diag_out["fallback_status"] == "no_city_or_error"
            assert outage_calls["n"] == 3

            # Immediate next call hits 60s cooldown (0 external HTTP calls)
            rec_cool, diag_cool = mgr.lookup_ip_with_diagnostics("106.51.30.5", allow_external_fallback=True)
            assert rec_cool["city"] is None
            assert diag_cool["fallback_status"] == "cooldown"
            assert outage_calls["n"] == 3
    finally:
        mgr.close()


def test_ipinfo_token_bearer_header_and_httpx_log_suppression(tmp_path, caplog):
    """
    Verify optional IPINFO_TOKEN is sent via Authorization Bearer header (never in URL/logs)
    and httpx/httpcore INFO loggers are suppressed so visitor IPs never leak in URL logs.
    """
    import logging

    assert logging.getLogger("httpx").level >= logging.WARNING
    assert logging.getLogger("httpcore").level >= logging.WARNING

    db_file = _write_test_mmdb(
        tmp_path / "GeoLite2-City.mmdb",
        [
            (
                "183.182.0.0/16",
                {
                    "country": {"iso_code": "IN", "names": {"en": "India"}},
                    "location": {"latitude": 21.9974, "longitude": 79.0011, "accuracy_radius": 1000},
                },
            ),
        ],
    )
    mgr = GeoIPDatabaseManager(db_file, cache_ttl_s=900.0)
    captured = {}

    def _fake_ipinfo(url, headers=None, **_kwargs):
        captured["url"] = url
        captured["headers"] = dict(headers or {})
        return MagicMock(
            status_code=200,
            json=lambda: {
                "city": "Daskroi",
                "region": "Gujarat",
                "country": "IN",
                "loc": "22.9900,72.5800",
                "timezone": "Asia/Kolkata",
            },
        )

    secret_token = "ipinfo_test_secret_token_xyz"
    try:
        with (
            patch.dict(os.environ, {"IPINFO_TOKEN": secret_token}),
            patch("services.location_service.httpx.get", side_effect=_fake_ipinfo),
            caplog.at_level("INFO"),
        ):
            rec, diag = mgr.lookup_ip_with_diagnostics("183.182.88.146", allow_external_fallback=True)
            assert rec["city"] == "Daskroi"
            assert rec["state_or_region"] == "Gujarat"
            assert diag["fallback_provider"] == "ipinfo.io"
            assert captured["headers"].get("Authorization") == f"Bearer {secret_token}"
            assert secret_token not in captured["url"]
            assert secret_token not in caplog.text
            assert "183.182.88.146" not in caplog.text
    finally:
        mgr.close()
