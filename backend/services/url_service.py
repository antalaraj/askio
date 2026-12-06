import ipaddress
import logging
import socket
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

MAX_CONTENT_BYTES = 2 * 1024 * 1024  # 2MB
MAX_EXTRACTED_CHARS = 6000
MAX_REDIRECTS = 3
ALLOWED_PORTS = {None, 80, 443}
BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
    "instance-data",
}
CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")

def _is_public_ip(ip_str: str) -> bool:
    """Return True only if IP (including unwrapped IPv4-mapped IPv6) is globally routable."""
    ip_obj = ipaddress.ip_address(ip_str)
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    ):
        return False

    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in CGNAT_NETWORK:
        return False

    return True

def _resolve_and_validate_url(url: str) -> tuple[bool, str, str, str, int]:
    """
    Validate URL scheme, host, port, and resolve all DNS A/AAAA records to verify
    every target IP is public. Returns (ok, error_reason, pinned_ip, hostname, port).
    """
    try:
        parsed = urlparse(url.strip())
        if parsed.scheme not in ("http", "https"):
            return False, "Only http:// and https:// URLs are supported.", "", "", 0
        if parsed.username or parsed.password:
            return False, "URLs containing embedded credentials are blocked for security.", "", "", 0

        hostname = (parsed.hostname or "").strip().rstrip(".").lower()
        if not hostname:
            return False, "Invalid URL: missing hostname.", "", "", 0
        if hostname in BLOCKED_HOSTNAMES or hostname.endswith((".local", ".internal", ".localhost")):
            return False, "Access to private or internal hostnames is blocked for security.", "", "", 0

        try:
            port = parsed.port
        except ValueError:
            return False, "Invalid URL port.", "", "", 0

        if port not in ALLOWED_PORTS:
            return False, f"Port {port} is blocked; only standard HTTP/HTTPS ports (80/443) are permitted.", "", "", 0

        effective_port = port or (443 if parsed.scheme == "https" else 80)

        addr_info = socket.getaddrinfo(hostname, effective_port, type=socket.SOCK_STREAM)
        if not addr_info:
            return False, "Could not resolve hostname.", "", "", 0

        pinned_ip = ""
        for info in addr_info:
            ip_str = str(info[4][0]).split("%")[0]
            if not _is_public_ip(ip_str):
                return False, "Access to private or internal network addresses is blocked for security.", "", "", 0
            if not pinned_ip:
                pinned_ip = ip_str

        return True, "", pinned_ip, hostname, effective_port
    except socket.gaierror:
        return False, "Could not resolve hostname.", "", "", 0
    except Exception as e:
        return False, f"URL validation failed: {str(e)}", "", "", 0

def _build_pinned_url(original_url: str, pinned_ip: str, port: int) -> str:
    """Rewrite URL netloc to pinned IP (mitigating DNS rebinding TOCTOU)."""
    parsed = urlparse(original_url)
    ip_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    default_port = 443 if parsed.scheme == "https" else 80
    netloc = ip_host if port == default_port else f"{ip_host}:{port}"
    return urlunparse((parsed.scheme, netloc, parsed.path or "/", parsed.params, parsed.query, ""))

def _stream_limited_response(
    client: httpx.Client,
    current_url: str,
    pinned_ip: str,
    hostname: str,
    port: int,
    headers: dict[str, str],
) -> tuple[int, str, str, bytes, str]:
    """Execute GET against pinned IP with SNI/Host preservation and strict streaming byte cap."""
    parsed = urlparse(current_url)
    pinned_url = _build_pinned_url(current_url, pinned_ip, port)
    host_header = hostname if port in (80, 443) else f"{hostname}:{port}"
    req_headers = {**headers, "Host": host_header}
    extensions = {"sni_hostname": hostname} if parsed.scheme == "https" else {}

    with client.stream("GET", pinned_url, headers=req_headers, extensions=extensions) as resp:
        location = resp.headers.get("location", "")
        content_type = resp.headers.get("content-type", "").lower()
        encoding = resp.encoding or "utf-8"

        if resp.is_redirect:
            return resp.status_code, location, content_type, b"", encoding

        chunks = []
        total = 0
        for chunk in resp.iter_bytes():
            total += len(chunk)
            if total > MAX_CONTENT_BYTES:
                chunks.append(chunk[: MAX_CONTENT_BYTES - (total - len(chunk))])
                break
            chunks.append(chunk)

        return resp.status_code, location, content_type, b"".join(chunks), encoding

def fetch_webpage(url: str) -> dict[str, Any]:
    """Safely fetch and extract readable text content from a public webpage."""
    if not url or not isinstance(url, str):
        return {"error": "URL is required."}

    current_url = url.strip()
    headers = {
        "User-Agent": "AskioAssistant/1.0 (+https://github.com/antalaraj/askio)"
    }
    timeout = httpx.Timeout(connect=4.0, read=6.0, write=4.0, pool=4.0)

    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            for hop in range(MAX_REDIRECTS + 1):
                is_safe, reason, pinned_ip, hostname, port = _resolve_and_validate_url(current_url)
                if not is_safe:
                    err_prefix = "Redirect blocked: " if hop > 0 else ""
                    return {"url": url, "error": f"{err_prefix}{reason}"}

                status_code, location, content_type, raw_bytes, encoding = _stream_limited_response(
                    client, current_url, pinned_ip, hostname, port, headers
                )

                if status_code in (301, 302, 303, 307, 308):
                    if not location:
                        return {"url": url, "error": "Webpage returned an empty redirect."}
                    if hop >= MAX_REDIRECTS:
                        return {"url": url, "error": f"Exceeded maximum redirects ({MAX_REDIRECTS})."}
                    current_url = urljoin(current_url, location.strip())
                    continue

                if status_code >= 400:
                    return {"url": url, "error": f"Webpage returned HTTP {status_code}."}

                if "text/html" not in content_type and "text/plain" not in content_type:
                    return {"url": url, "error": f"Unsupported content type: {content_type}"}

                html_text = raw_bytes.decode(encoding, errors="replace")
                break
            else:
                return {"url": url, "error": f"Exceeded maximum redirects ({MAX_REDIRECTS})."}

        soup = BeautifulSoup(html_text, "html.parser")
        title = soup.title.string.strip() if soup.title and soup.title.string else url

        for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "aside"]):
            tag.decompose()

        text = soup.get_text(separator="\n")
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        cleaned_text = "\n".join(lines)[:MAX_EXTRACTED_CHARS]

        return {
            "url": url,
            "title": title,
            "content": cleaned_text,
        }
    except httpx.TimeoutException:
        return {"url": url, "error": "Request timed out while fetching webpage."}
    except Exception as e:
        logger.warning("Failed to fetch URL '%s': %s", url, str(e))
        return {"url": url, "error": f"Could not retrieve webpage: {str(e)}"}
