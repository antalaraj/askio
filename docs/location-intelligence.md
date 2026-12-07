# Automatic Approximate Location Intelligence Architecture

Askio provides automatic approximate location context without requesting browser GPS permissions, showing popups, requiring login, or calling paid geolocation APIs.

## Attribution & License Notice

This product includes GeoLite2 data created by MaxMind, available from [https://www.maxmind.com](https://www.maxmind.com).
All runtime lookups read the local MaxMind GeoLite2 City `.mmdb` database using the open-source `geoip2` + `maxminddb` Python libraries (₹0 external per-visitor API spend). Binary `.mmdb` files must never be committed to Git.

---

## Request Lifecycle & Architecture

```mermaid
flowchart LR
    Visitor["Visitor HTTP Request"] -->|Edge TLS + Proxy| PF["Werkzeug ProxyFix (TRUSTED_PROXY_COUNT)"]
    PF -->|"Validated request.remote_addr"| IP["Public IP Validator (IPv4/IPv6)"]
    IP -->|"Ephem. Salted HMAC Key"| CACHE["TTL Location Cache (<= 1024 entries)"]
    CACHE -->|Miss| MMDB["Local GeoLite2-City.mmdb Reader"]
    MMDB -->|Normalized Context| G["Flask g.location_context"]
    G -->|"/api/health init + /api/chat*"| TOOLS["Weather, Web Search & System Prompt"]
```

### 1. Client IP Extraction & Proxy Security
* **Trusted Proxy Configuration:** Werkzeug `ProxyFix` is enabled ONLY when `0 < TRUSTED_PROXY_COUNT <= 5` (`0` for direct local/Docker access; `1` on Render where traffic arrives via Render's edge routing). Raw `X-Forwarded-For` headers are **never** parsed directly by routes.
* **Header Spoofing Defense:** Any arbitrary `X-Forwarded-For` injected by an untrusted client is ignored when `TRUSTED_PROXY_COUNT=0` and peeled cleanly from the right when `TRUSTED_PROXY_COUNT > 0`. User query/body overrides (`?ip=`, `?lat=`, client `location` JSON) are ignored completely.
* **IPv4/IPv6 Validation:** `normalize_public_ip()` normalizes valid IPv4/IPv6 addresses (unwrapping IPv4-mapped IPv6) and rejects private, loopback, link-local, CGNAT (`100.64.0.0/10`), multicast, documentation/test-net, reserved, and malformed addresses.
* **Privacy:** Complete IP addresses are never logged, never returned to the frontend, never stored in database chat history, and never sent to Groq. Cache keys use ephemeral per-process `HMAC-SHA256` digests.

### 2. Canonical Location Model (`location_service.py`)
Every response shares a unified schema:

| Field | Description |
|---|---|
| `country`, `country_code` | ISO country name and 2-letter uppercase code |
| `state_or_region` | Primary subdivision (state/province), kept separate from city |
| `district` | Second-level subdivision **only** when GeoLite2 reliably provides one; never invented |
| `city` | Estimated city name when available (`null` when unknown) |
| `latitude`, `longitude` | Approximate IP block centroid (`null` when unavailable) |
| `timezone` | IANA timezone string from GeoLite2 |
| `accuracy_radius_km` | GeoLite2 accuracy radius estimate in km (never fabricated) |
| `source` | Strictly `ip_geolocation`, `user_query`, or `unavailable` |
| `confidence` | `medium` (`<= 50 km` city+coords), `low` (`> 50 km` / missing city / expired DB), `very_low` (`> 200 km`), `user_specified`, or `unavailable` |
| `detected_at` | UTC ISO-8601 timestamp |

### 3. Seamless Frontend & Tool Behavior
* **Zero Prompts / Zero Popups:** Askio never calls `navigator.geolocation.getCurrentPosition()` or `watchPosition()`. `GET /api/health` delivers the visitor's initial approximate context immediately to the UI during startup (zero extra round-trip, works without login).
* **Weather Integration (`weather_service.py`):**
  * Explicit locations in the user's message (`weather in Tokyo`, `user_query`) always override IP detection.
  * For automatic local weather (`What is the weather?`), coordinates are used only when uncertainty is reasonable (`accuracy_radius_km <= 50`); otherwise Open-Meteo city-level lookup is preferred, and uncertain IP estimates are never described as GPS or street-level.
* **Web Search & System Context:** Only coarse city/region context is shared with local search queries and the Groq system prompt — never coordinates or raw IP addresses.

### 4. GeoLite2 Installation, Ephemeral Startup & Zero-Downtime Updates (`geoip_updater.py`)
1. Startup orchestration runs `python -m services.geoip_updater --ensure` (`render.yaml` & `backend/Dockerfile`), plus a non-blocking background guard in `create_app()` when `GEOLITE2_AUTO_UPDATE=true`.
2. **No Repeated Downloads & Multi-Worker Safety:** Existing valid databases younger than `GEOLITE2_UPDATE_INTERVAL_DAYS` (`7` days) skip downloading immediately; a thread lock + cross-process advisory file lock (`fcntl`/`msvcrt`) prevents multiple Gunicorn workers from racing, and a failure cooldown (`GEOLITE2_FAILURE_COOLDOWN_S=3600`) prevents retry storms on temporary errors or invalid keys (resetting automatically if credentials change).
3. Authenticates via HTTP Basic Auth (`MAXMIND_ACCOUNT_ID`, `MAXMIND_LICENSE_KEY`), verifies `.tar.gz.sha256`, safely extracts only `GeoLite2-City.mmdb`, validates readability with `geoip2.database.Reader`, atomically replaces via `os.replace`, and triggers `GeoIPDatabaseManager.reload()` with zero dropped active requests.
4. Missing credentials or failed updates never block application startup: previous valid databases are preserved untouched, and missing databases report `source: "unavailable"`.

### 5. Accuracy Limitations
* **Not GPS precision:** IP geolocation estimates ISP/network routing blocks, typically within **5–100+ km**, and cannot identify street addresses or exact neighborhoods.
* **VPNs, Proxies & Mobile CGNAT:** Visitors on corporate VPNs, iCloud Private Relay, or carrier-grade mobile NAT gateways may resolve to their exit gateway's city/region rather than their physical city.
* **100% accuracy is never possible or claimed:** Users can always mention another city directly in chat to override automatic detection.
