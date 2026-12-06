import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

from services.calculator_service import calculate_expression
from services.code_executor_service import execute_python_code, is_python_execution_enabled
from services.search_service import web_search
from services.url_service import fetch_webpage
from services.weather_service import (
    format_location_source_note,
    get_ip_fallback_location,
    get_weather_by_city,
    get_weather_by_coords,
)

logger = logging.getLogger(__name__)

TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the internet for real-time news, recent events, technology updates, current facts, or research.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Concise search query."}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate",
            "description": "Evaluate mathematical expressions, arithmetic, percentages (e.g. '25% of 80,000'), trigonometry, logs, or statistics accurately.",
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {"type": "string", "description": "The mathematical expression to evaluate."}
                },
                "required": ["expression"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "execute_python",
            "description": "Execute Python code in an isolated sandbox to compute results, test algorithms, or format data. Use print() to output results.",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "Valid Python 3 code to execute."}
                },
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_webpage",
            "description": "Fetch and read the text content of a public http/https webpage URL provided by the user.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full public URL starting with http:// or https://"}
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get live current weather (temperature, condition, humidity, wind) for a specific city or the user's current location.",
            "parameters": {
                "type": "object",
                "properties": {
                    "location": {
                        "type": "string",
                        "description": "City name (e.g. 'Ahmedabad', 'London') or 'current' for the user's local weather.",
                    }
                },
                "required": ["location"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_current_datetime",
            "description": "Get the current local date, day of the week, time, and timezone.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def get_active_tools_schema() -> list[dict[str, Any]]:
    """Return tool schemas enabled for the current security configuration."""
    if is_python_execution_enabled():
        return list(TOOLS_SCHEMA)
    return [t for t in TOOLS_SCHEMA if t["function"]["name"] != "execute_python"]


def infer_forced_tool_choice(user_text: str) -> Any:
    """Ensure high-confidence intents reliably invoke the right tool on iteration 0."""
    text = (user_text or "").strip()
    if not text:
        return "auto"

    if re.search(r"https?://\S+", text, re.IGNORECASE):
        return {"type": "function", "function": {"name": "fetch_webpage"}}

    if re.search(r"\b(weather|forecast|temperature in|how hot|how cold)\b", text, re.IGNORECASE):
        return {"type": "function", "function": {"name": "get_weather"}}

    if re.search(
        r"\b(search the web|search online|look up online|latest news|recent news|news on|news about|who won the latest)\b",
        text,
        re.IGNORECASE,
    ):
        return {"type": "function", "function": {"name": "web_search"}}

    if is_python_execution_enabled() and re.search(
        r"\b(verify.*python|run python|execute python)\b", text, re.IGNORECASE
    ):
        return {"type": "function", "function": {"name": "execute_python"}}

    return "auto"


def execute_tool_safely(
    name: str,
    args: dict[str, Any],
    client_info: dict[str, Any] | None,
    collected_sources: list[dict[str, str]],
) -> str:
    """Validate arguments and execute a whitelisted backend tool safely."""
    try:
        if not isinstance(args, dict):
            return json.dumps({"error": "Invalid tool arguments format."})

        if name == "web_search":
            query = str(args.get("query", "")).strip()[:500]
            # Add city/region-level context ONLY for explicit local queries (never send raw coords)
            if re.search(r"\b(near me|nearby|around me|in my city|my area)\b", query, re.IGNORECASE):
                loc = (client_info or {}).get("location") or {}
                city_ctx = str(loc.get("city") or loc.get("locality") or "").strip()
                state_ctx = str(loc.get("state") or "").strip()
                if city_ctx and city_ctx.lower() not in query.lower():
                    region_hint = ", ".join(p for p in (city_ctx, state_ctx) if p)
                    query = f"{query} {region_hint}"[:500]
            res = web_search(query, max_results=5)
            for item in res.get("results", []):
                if item.get("url"):
                    collected_sources.append(
                        {"title": item.get("title", item["url"]), "url": item["url"]}
                    )
            return json.dumps(res, ensure_ascii=False)

        if name == "calculate":
            expr = str(args.get("expression", "")).strip()[:500]
            return json.dumps(calculate_expression(expr), ensure_ascii=False)

        if name == "execute_python":
            if not is_python_execution_enabled():
                return json.dumps(
                    {"error": "Python execution is disabled in this environment for security isolation."}
                )
            code = str(args.get("code", ""))[:6000]
            return json.dumps(execute_python_code(code), ensure_ascii=False)

        if name == "fetch_webpage":
            url = str(args.get("url", "")).strip()[:2000]
            res = fetch_webpage(url)
            if not res.get("error") and res.get("url"):
                collected_sources.append({"title": res.get("title", res["url"]), "url": res["url"]})
            return json.dumps(res, ensure_ascii=False)

        if name == "get_weather":
            loc_query = str(args.get("location") or "").strip()[:120]
            weather_text = None
            loc = (client_info or {}).get("location") or {}
            has_client_coords = loc.get("latitude") is not None and loc.get("longitude") is not None
            generic_loc_terms = {"", "current", "local", "my location", "here", "default"}
            known_local_labels = {
                str(loc.get(field) or "").strip().lower()
                for field in ("city", "locality", "subdistrict", "district")
                if loc.get(field)
            }
            query_matches_client_location = (
                loc_query.lower() in generic_loc_terms
                or (has_client_coords and loc_query.lower() in known_local_labels)
            )
            source_note = format_location_source_note(loc)

            # Use actual client coordinates when querying user's own/current location
            # even if the display city was resolved to the metro city while locality is distinct.
            if has_client_coords and query_matches_client_location:
                display_city = str(loc.get("city") or loc.get("locality") or "Current Location").strip()
                display_state = str(loc.get("state") or "").strip()
                display_label = ", ".join(p for p in (display_city, display_state) if p)
                weather_text = get_weather_by_coords(
                    float(loc["latitude"]),
                    float(loc["longitude"]),
                    display_label,
                    source_note=source_note,
                )

            if not weather_text and loc_query and loc_query.lower() not in generic_loc_terms:
                weather_text = get_weather_by_city(loc_query)

            if not weather_text and has_client_coords:
                display_city = str(loc.get("city") or loc.get("locality") or "Current Location").strip()
                display_state = str(loc.get("state") or "").strip()
                display_label = ", ".join(p for p in (display_city, display_state) if p)
                weather_text = get_weather_by_coords(
                    float(loc["latitude"]),
                    float(loc["longitude"]),
                    display_label,
                    source_note=source_note,
                )

            if not weather_text and not has_client_coords:
                ip_loc = get_ip_fallback_location((client_info or {}).get("client_ip"))
                if ip_loc and ip_loc.get("latitude") is not None and ip_loc.get("longitude") is not None:
                    ip_display = ", ".join(
                        p for p in (str(ip_loc.get("city") or "").strip(), str(ip_loc.get("country") or "").strip()) if p
                    )
                    weather_text = get_weather_by_coords(
                        float(ip_loc["latitude"]),
                        float(ip_loc["longitude"]),
                        ip_display or "Local Area",
                        source_note=format_location_source_note(ip_loc),
                    )

            if not weather_text and loc_query:
                logger.info("Falling back to web search for weather in '%s'", loc_query)
                search_res = web_search(f"current weather temperature in {loc_query}", max_results=3)
                if search_res.get("results"):
                    snippets = "\n".join(
                        [f"- {r.get('title')}: {r.get('snippet')}" for r in search_res["results"]]
                    )
                    return f"[LIVE SEARCH RESULTS FOR {loc_query.upper()} WEATHER]\n{snippets}"

            if weather_text:
                return weather_text
            return json.dumps({"error": f"Could not retrieve weather for '{loc_query}'."})

        if name == "get_current_datetime":
            info = client_info or {}
            return json.dumps(
                {
                    "local_time": info.get("local_time")
                    or datetime.now().strftime("%A, %B %d, %Y %I:%M %p"),
                    "timezone": info.get("timezone") or "Local/UTC",
                    "utc_iso": datetime.now(UTC).isoformat(),
                }
            )

        return json.dumps({"error": f"Unknown tool: {name}"})
    except Exception as e:
        logger.warning("Tool '%s' failed: %s", name, str(e))
        return json.dumps({"error": f"Tool execution error: {e!s}"})
