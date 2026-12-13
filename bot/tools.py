from __future__ import annotations

import asyncio
import html
import ipaddress
import json
import os
import re
import socket
from typing import Any
from urllib.parse import urljoin, urlparse
import httpx

API_BASE = os.getenv("SOMTUM_API_BASE", "https://api.somtum.fun").rstrip("/")
WEB_BASE = os.getenv("SOMTUM_WEB_BASE", "https://osu.somtum.fun").rstrip("/")
LINK_GATEWAY_URL = os.getenv("LINK_GATEWAY_URL", "").rstrip("/")
MANIFEST_URL = os.getenv("SOMTUM_DL_MANIFEST", "https://dl.somtum.fun/manifest.json")
WIKI_RAW = os.getenv("SOMTUM_WIKI_RAW", "https://raw.githubusercontent.com/somtum-fun/somtum-wiki/main").rstrip("/")

# Optional read-only OAuth2 client_credentials (scope=public ONLY) for /api/v2/* endpoints like beatmap search
OAUTH_CLIENT_ID = os.getenv("SOMTUM_OAUTH_CLIENT_ID", "").strip()
OAUTH_CLIENT_SECRET = os.getenv("SOMTUM_OAUTH_CLIENT_SECRET", "").strip()
_v2_token: dict[str, Any] = {"token": None, "expires_at": 0.0}


async def _get_v2_token(http: httpx.AsyncClient) -> str | None:
    if not (OAUTH_CLIENT_ID and OAUTH_CLIENT_SECRET):
        return None
    import time
    now = time.monotonic()
    if _v2_token["token"] and now < _v2_token["expires_at"] - 60:
        return _v2_token["token"]
    r = await http.post(
        f"{WEB_BASE}/oauth/token",
        json={
            "client_id": int(OAUTH_CLIENT_ID) if OAUTH_CLIENT_ID.isdigit() else OAUTH_CLIENT_ID,
            "client_secret": OAUTH_CLIENT_SECRET,
            "grant_type": "client_credentials",
            "scope": "public",
        },
        headers={"Accept": "application/json"},
    )
    if not r.is_success:
        return None
    data = r.json()
    _v2_token["token"] = data.get("access_token")
    _v2_token["expires_at"] = now + float(data.get("expires_in", 3600))
    return _v2_token["token"]

# Known public somtum-wiki pages (read-only markdown)
WIKI_PAGES: dict[str, str] = {
    p: f"wiki/{p}/en.md"
    for p in (
        "API",
        "Beatmap_ranking_procedure",
        "Beatmap_ranking_procedure/Ranking_queue",
        "Bot_account",
        "Brand_identity",
        "Client/Release_stream",
        "Custom_rulesets",
        "Daily_challenge",
        "FAQ",
        "Help_centre",
        "Help_centre/Common_problems",
        "Help_centre/Reporting_a_bug",
        "Help_centre/Reporting_a_security_problem",
        "Help_centre/Upgrading_to_lazer",
        "History_of_somtum.fun",
        "Lazer_private_server",
        "Lazer_private_server/Platforms",
        "Legal",
        "Legal/Copyright",
        "Legal/Privacy",
        "Legal/Restrictions",
        "Legal/Rules",
        "Legal/Terms",
        "Main_page",
        "Map_of_the_day",
        "Old_clients",
        "Open_source",
        "osu!dan",
        "osu!droid",
        "People/Staff_log",
        "People/Team",
        "People/User_groups",
        "People/User_title",
        "People/Users_with_unique_titles",
        "Performance_points",
        "Performance_points/Custom_speed_glitch",
        "Relax_and_Autopilot",
        "Reporting_bad_behaviour/Abuse",
        "Rules",
        "Rules/AI_policy",
        "Rules/Tablet_filters",
        "Rules/Visual_content_considerations",
        "Social_media",
        "Stable_client",
        "Stable_private_server",
        "TomYum_(server)",
        "Tools",
        "Tournaments",
        "Tournaments/Tournament_client",
        "TumThai_and_TumThai!Next",
        "Why_somtum.fun",
    )
}

MODE_MAP = {
    "vn!osu": 0, "osu": 0, "std": 0, "standard": 0,
    "vn!taiko": 1, "taiko": 1,
    "vn!catch": 2, "catch": 2, "ctb": 2,
    "vn!mania": 3, "mania": 3,
    "rx!osu": 4, "rx": 4, "relax": 4,
    "rx!taiko": 5,
    "rx!catch": 6,
    "ap!osu": 8, "ap": 8, "autopilot": 8,
}

# Explicit allowlist of safe public player info fields (never expose email/ip/client/priv internals)
SAFE_PLAYER_INFO_FIELDS = ("id", "name", "country", "creation_time", "latest_activity", "clan_id", "clan_name", "clan_tag")

# Strictly allowlisted public GitHub repos for read-only issue/discussion/source lookup
PUBLIC_GITHUB_REPOS: dict[str, str] = {
    "ppy/osu": "master",
    "somtum-fun/TumThai": "master",
    "somtum-fun/somtum-launcher": "main",
    "somtum-fun/TomYum-OSS": "master",
    "ppy/osu-wiki": "master",
}
_github_tree_cache: dict[str, tuple[list[str], float]] = {}

BRAVE_SEARCH_API_KEY = os.getenv("BRAVE_SEARCH_API_KEY", "").strip()
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "").strip()
_BLOCKED_HOSTS = {"localhost", "somtum-link-gateway", "redis", "db", "mysql", "mariadb", "server", "web"}


def _validate_public_https_url(raw_url: str) -> str:
    """SSRF guard: allow only https:// URLs whose resolved IPs are strictly global public unicast."""
    parsed = urlparse(raw_url.strip())
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Only public https:// URLs are allowed")
    host = parsed.hostname.lower().rstrip(".")
    if host in _BLOCKED_HOSTS or "." not in host or host.endswith((".local", ".internal", ".lan", ".localhost")):
        raise ValueError(f"Blocked non-public hostname '{host}'")
    infos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
    if not infos:
        raise ValueError(f"Could not resolve '{host}'")
    for info in infos:
        ip_obj = ipaddress.ip_address(info[4][0])
        if (
            not ip_obj.is_global
            or ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
        ):
            raise ValueError(f"Blocked non-public IP for '{host}'")
    return raw_url.strip()


def _parse_mode(mode: str | int | None) -> int:
    if isinstance(mode, int):
        return mode
    if not mode:
        return 0
    s = str(mode).strip().lower()
    if s.isdigit():
        return int(s)
    return MODE_MAP.get(s, 0)


def _sanitize_player_info(raw: dict[str, Any]) -> dict[str, Any]:
    return {k: raw[k] for k in SAFE_PLAYER_INFO_FIELDS if k in raw}


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_server_status",
            "description": "Get live somtum.fun online player count, total registered users, clans, and latest TumThai / TumThai!Next / Somtum Launcher versions.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_player_profile",
            "description": "Get a player's public somtum.fun profile and stats (pp, rank, accuracy, playcount, country) across vanilla, relax, and autopilot modes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Player username on somtum.fun"},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_player_scores",
            "description": "Get a player's public top ('best') or recent ('recent') scores on somtum.fun.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Player username"},
                    "scope": {"type": "string", "enum": ["best", "recent"], "default": "best"},
                    "mode": {"type": "string", "description": "Mode: osu, taiko, catch, mania, rx (rx!osu), rx!taiko, rx!catch, ap (ap!osu)", "default": "osu"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_lazer_or_custom_scores",
            "description": "Get a player's osu!lazer, Relax/AP, or custom ruleset (touhosu, sentakki, rush, tau, bosu, hishigata, swing, etc.) top ('best') or recent ('recent') scores from osu.somtum.fun.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Player username on somtum.fun"},
                    "mode": {"type": "string", "description": "Mode or custom ruleset slug: osu, taiko, fruits, mania, osurx, osuap, touhosu, sentakki, rush, tau, bosu, hishigata, swing", "default": "osu"},
                    "scope": {"type": "string", "enum": ["best", "recent"], "default": "best"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_beatmaps",
            "description": "Search beatmapsets on osu.somtum.fun via public API v2 (requires optional public-scope OAuth client credentials).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Beatmap title, artist, or mapper"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_leaderboard",
            "description": "Get the top players (or teams/clans) on somtum.fun's global or country leaderboard for ANY standard mode (osu, taiko, catch, mania), variant (rx, rx!taiko, rx!catch, ap, ez, fl, td, dr), custom ruleset (touhosu, sentakki, rush, tau, bosu, hishigata, swing, etc.), or 'team'/'clan' ranking.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "description": "Mode, mod variant, custom ruleset slug, or 'team': osu, taiko, catch, mania, rx, rx!taiko, rx!catch, ap, ez, fl, td, dr, touhosu, sentakki, rush, tau, bosu, hishigata, swing, team", "default": "osu"},
                    "country": {"type": "string", "description": "Optional 2-letter country code (e.g. TH, US, JP)"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 15, "default": 10},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_top_plays",
            "description": "Get the server-wide highest PP single plays (Top Plays ranking) on somtum.fun for any standard mode (osu, taiko, fruits, mania), variant (vanilla, relax, autopilot, ez, fl, td, dr), OR custom ruleset (touhosu, sentakki, rush, tau, bosu, hishigata, swing, etc.). Use this whenever someone asks for the highest PP play / top play on the server (NOT get_leaderboard).",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "description": "Ruleset or custom ruleset slug: osu, taiko, fruits (or catch), mania, touhosu, sentakki, rush, tau, bosu, hishigata, swing, etc.", "default": "osu"},
                    "variant": {"type": "string", "description": "Optional variant (for standard modes): vanilla (default), relax, autopilot, ez, fl, td, dr", "default": "vanilla"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 15, "default": 10},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_players",
            "description": "Search for public somtum.fun players by partial username.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Username substring to search"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_wiki_page",
            "description": f"Read an official somtum.fun wiki page (supports English 'en' and Thai 'th'). Tip: use 'Lazer_private_server/Platforms' for ALL OS/distro install steps (Windows, Linux, Arch/AUR, NixOS flake, Gentoo/Fedora, macOS, Android). Available pages: {', '.join(WIKI_PAGES.keys())}",
            "parameters": {
                "type": "object",
                "properties": {
                    "page": {"type": "string", "description": "Wiki page name from the available pages list"},
                    "lang": {"type": "string", "enum": ["en", "th"], "default": "en", "description": "Language ('th' for Thai, 'en' for English; auto-falls back to 'en')"},
                },
                "required": ["page"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_official_osu_wiki",
            "description": "Search or read upstream official osu! wiki articles (osu.ppy.sh/wiki via ppy/osu-wiki) for general osu! mechanics, mods (DA, CL, EZ, etc.), PP/CSR concepts, mapping, skinning, or gameplay terms in English or Thai.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keywords to search osu-wiki article paths (used when path is omitted)"},
                    "path": {"type": "string", "description": "Exact osu-wiki article path (e.g. 'Gameplay/Game_modifier/Difficulty_Adjust' or 'Performance_points')"},
                    "lang": {"type": "string", "default": "en", "description": "Language code ('en', 'th', 'ja', 'id', 'ko', 'zh', etc.; falls back to 'en')"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the public web (Wikipedia EN/TH, GitHub public issues & repos, StackExchange Linux/tech Q&A, or Brave/Tavily web search) for general facts, songs/artists, Linux/Windows errors, or external osu! tools.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query"},
                    "lang": {"type": "string", "default": "en", "description": "Preferred Wikipedia language ('en', 'th', 'ja', etc.)"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_web_page",
            "description": "Fetch and read text from a public https:// URL (e.g. a link shared in Discord chat or returned by web_search).",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Public https:// URL to read"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_recent_releases",
            "description": "Get the latest public GitHub releases and changelogs for TumThai, somtum-launcher, or tosu.",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "enum": ["TumThai", "somtum-launcher", "tosu"], "default": "TumThai"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 5, "default": 3},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_github_issues_and_discussions",
            "description": "Search public GitHub issues AND discussions in ppy/osu, somtum-fun/TumThai, somtum-fun/somtum-launcher, or somtum-fun/TomYum-OSS. Use this whenever a user reports a TumThai/lazer error message, crash, audio/graphics bug, or asks if an upstream osu!lazer issue has a known fix.",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "enum": ["ppy/osu", "somtum-fun/TumThai", "somtum-fun/somtum-launcher", "somtum-fun/TomYum-OSS"], "default": "ppy/osu"},
                    "query": {"type": "string", "description": "Error text or keywords (e.g. 'BASS faulted error code 3 Driver')"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 8, "default": 5},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_github_thread",
            "description": "Read a specific public GitHub issue or discussion (title + question + comments/resolution) from ppy/osu, somtum-fun/TumThai, somtum-fun/somtum-launcher, or somtum-fun/TomYum-OSS.",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "enum": ["ppy/osu", "somtum-fun/TumThai", "somtum-fun/somtum-launcher", "somtum-fun/TomYum-OSS"], "default": "ppy/osu"},
                    "kind": {"type": "string", "enum": ["discussion", "issue"], "default": "discussion"},
                    "number": {"type": "integer", "description": "Issue or discussion number"},
                },
                "required": ["number"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_public_source_file",
            "description": "Find or read public source files in somtum-fun/TumThai, somtum-fun/somtum-launcher, somtum-fun/TomYum-OSS, or ppy/osu. Pass 'query' to search file paths, or 'path' to read a specific file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "enum": ["somtum-fun/TumThai", "somtum-fun/somtum-launcher", "somtum-fun/TomYum-OSS", "ppy/osu"], "default": "somtum-fun/TumThai"},
                    "path": {"type": "string", "description": "Exact relative file path inside the repo to read"},
                    "query": {"type": "string", "description": "Substring to search for file paths in the repo (used when path is omitted)"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_channel_polls",
            "description": "Read active or recent Discord polls and recent public chat feedback in the current Discord channel.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "minimum": 5, "maximum": 50, "default": 25},
                },
                "required": [],
            },
        },
    },
]


async def execute_tool(
    http: httpx.AsyncClient,
    name: str,
    args: dict[str, Any],
    discord_channel: Any = None,
) -> str:
    try:
        if name == "get_server_status":
            r_cnt = await http.get(f"{API_BASE}/v1/get_player_count")
            r_man = await http.get(MANIFEST_URL)
            counts = r_cnt.json().get("counts", {}) if r_cnt.is_success else {}
            man = r_man.json() if r_man.is_success else {}
            online_list = []
            if LINK_GATEWAY_URL:
                try:
                    r_on = await http.get(f"{LINK_GATEWAY_URL}/online", timeout=3.0)
                    if r_on.is_success:
                        online_list = r_on.json().get("online", [])
                except Exception:
                    pass
            return json.dumps({
                "counts": counts,
                "online_players": online_list,
                "latest_versions": {
                    "tumthai": man.get("lazer", {}).get("version"),
                    "tumthai_next": man.get("lazer_next", {}).get("version"),
                    "launcher": man.get("self", {}).get("version"),
                    "wine": man.get("wine", {}).get("version"),
                },
            })

        if name == "get_player_profile":
            r = await http.get(f"{API_BASE}/v1/get_player_info", params={"name": args["name"], "scope": "all"})
            if not r.is_success:
                return json.dumps({"error": f"Player lookup failed (HTTP {r.status_code})"})
            data = r.json()
            player = data.get("player")
            if not player:
                return json.dumps({"error": "Player not found"})
            return json.dumps({
                "info": _sanitize_player_info(player.get("info", {})),
                "stats": player.get("stats", {}),
                "profile_url": f"https://osu.somtum.fun/users/{player.get('info', {}).get('id')}",
            })

        if name == "get_player_scores":
            scope = args.get("scope", "best")
            mode = _parse_mode(args.get("mode", "osu"))
            limit = max(1, min(10, int(args.get("limit", 5))))
            r = await http.get(
                f"{API_BASE}/v1/get_player_scores",
                params={"name": args["name"], "scope": scope, "mode": mode, "limit": limit},
            )
            if not r.is_success:
                return json.dumps({"error": f"Scores lookup failed (HTTP {r.status_code})"})
            scores = r.json().get("scores", [])[:limit]
            trimmed = []
            for s in scores:
                bm = s.get("beatmap") or {}
                trimmed.append({
                    "id": s.get("id"),
                    "beatmap": f"{bm.get('artist', '?')} - {bm.get('title', '?')} [{bm.get('version', '?')}]",
                    "beatmap_id": bm.get("id"),
                    "stars": bm.get("diff"),
                    "pp": s.get("pp"),
                    "acc": s.get("acc"),
                    "grade": s.get("grade"),
                    "max_combo": s.get("max_combo"),
                    "mods": s.get("mods"),
                    "n300": s.get("n300"),
                    "n100": s.get("n100"),
                    "n50": s.get("n50"),
                    "nmiss": s.get("nmiss"),
                    "play_time": s.get("play_time"),
                })
            return json.dumps({"mode": mode, "scope": scope, "scores": trimmed})

        if name == "get_lazer_or_custom_scores":
            # Resolve username -> numeric user_id via public v1 lookup
            r_u = await http.get(f"{API_BASE}/v1/get_player_info", params={"name": args["name"], "scope": "info"})
            if not r_u.is_success or not r_u.json().get("player"):
                return json.dumps({"error": f"Player '{args['name']}' not found"})
            uid = r_u.json()["player"]["info"]["id"]
            mode = str(args.get("mode", "osu")).strip().lower()
            scope = "recent" if args.get("scope") == "recent" else "best"
            limit = max(1, min(10, int(args.get("limit", 5))))
            r = await http.get(
                f"{WEB_BASE}/users/{uid}/scores/{scope}",
                params={"mode": mode, "limit": limit},
                headers={"Accept": "application/json"},
            )
            if not r.is_success:
                return json.dumps({"error": f"Lazer/custom scores lookup failed for mode='{mode}' (HTTP {r.status_code})"})
            trimmed = []
            for s in (r.json() or [])[:limit]:
                bm = s.get("beatmap") or {}
                bms = s.get("beatmapset") or {}
                mods = [m.get("acronym") for m in (s.get("mods") or []) if isinstance(m, dict) and m.get("acronym")]
                trimmed.append({
                    "id": s.get("id"),
                    "custom_ruleset": (s.get("custom_ruleset") or {}).get("name"),
                    "beatmap": f"{bms.get('artist', '?')} - {bms.get('title', '?')} [{bm.get('version', '?')}]",
                    "stars": bm.get("difficulty_rating"),
                    "pp": s.get("pp"),
                    "accuracy": round(float(s.get("accuracy", 0)) * 100, 2) if s.get("accuracy") is not None else None,
                    "rank": s.get("rank"),
                    "max_combo": s.get("max_combo"),
                    "total_score": s.get("total_score"),
                    "mods": mods,
                    "ended_at": s.get("ended_at"),
                })
            return json.dumps({"user_id": uid, "mode": mode, "scope": scope, "scores": trimmed})

        if name == "search_beatmaps":
            token = await _get_v2_token(http)
            if not token:
                return json.dumps({"error": "API v2 beatmap search is not configured (set SOMTUM_OAUTH_CLIENT_ID and SOMTUM_OAUTH_CLIENT_SECRET with public scope)."})
            limit = max(1, min(10, int(args.get("limit", 5))))
            r = await http.get(
                f"{WEB_BASE}/api/v2/beatmapsets/search",
                params={"q": args["query"]},
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
            if not r.is_success:
                return json.dumps({"error": f"Beatmap search failed (HTTP {r.status_code})"})
            sets = [
                {
                    "id": s.get("id"),
                    "artist": s.get("artist"),
                    "title": s.get("title"),
                    "creator": s.get("creator"),
                    "status": s.get("status"),
                    "url": f"{WEB_BASE}/beatmapsets/{s.get('id')}",
                }
                for s in (r.json().get("beatmapsets") or [])[:limit]
            ]
            return json.dumps({"beatmapsets": sets})

        if name == "get_leaderboard":
            raw_mode = str(args.get("mode", "osu")).strip().lower()
            limit = max(1, min(15, int(args.get("limit", 10))))
            country = str(args["country"]).strip().upper() if args.get("country") else ""
            # Fast v1 JSON API for standard + rx/ap modes
            if raw_mode in MODE_MAP or raw_mode.isdigit():
                mode = _parse_mode(raw_mode)
                params: dict[str, Any] = {"mode": mode, "limit": limit}
                if country:
                    params["country"] = country.lower()
                r = await http.get(f"{API_BASE}/v1/get_leaderboard", params=params)
                if not r.is_success:
                    return json.dumps({"error": f"Leaderboard lookup failed (HTTP {r.status_code})"})
                lb = r.json().get("leaderboard", [])[:limit]
                return json.dumps({"mode": mode, "leaderboard": lb})
            # Web ranking table for custom rulesets, mod variants (ez/fl/td/dr), or team/clan rankings
            ua_hdr = {"User-Agent": "somtum-ai-bot/1.0"}
            if raw_mode in ("team", "teams", "clan", "clans"):
                url = f"{WEB_BASE}/rankings/osu/team"
                qparams: dict[str, Any] = {}
            elif raw_mode in ("ez", "fl", "td", "dr"):
                url = f"{WEB_BASE}/rankings/osu/performance"
                qparams = {"variant": raw_mode}
                if country:
                    qparams["country"] = country
            else:
                url = f"{WEB_BASE}/rankings/rulesets/{raw_mode}"
                qparams = {"country": country} if country else {}
            r = await http.get(url, params=qparams, headers=ua_hdr, follow_redirects=True, timeout=12.0)
            if not r.is_success:
                return json.dumps({"error": f"Ranking lookup failed for '{raw_mode}' (HTTP {r.status_code})"})
            rows = []
            for tr in re.findall(r'<tr[^>]*class="[^"]*ranking-page-table__row[^"]*"[^>]*>(.*?)</tr>', r.text, re.S):
                if "ranking-page-table__row--inactive" in tr:
                    continue
                cols = [
                    re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", td))).strip()
                    for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
                ]
                cols = [c for c in cols if c]
                if cols:
                    rows.append(cols)
                if len(rows) >= limit:
                    break
            return json.dumps({"mode": raw_mode, "url": str(r.url), "rows": rows})

        if name == "get_top_plays":
            raw_mode = str(args.get("mode", "osu")).strip().lower()
            mode_aliases = {
                "std": "osu", "standard": "osu", "osu": "osu",
                "taiko": "taiko",
                "catch": "fruits", "ctb": "fruits", "fruits": "fruits",
                "mania": "mania",
            }
            variant = str(args.get("variant") or "").strip().lower()
            if raw_mode in ("rx", "relax", "rx!osu", "osurx"):
                raw_mode, variant = "osu", "rx"
            elif raw_mode in ("ap", "autopilot", "ap!osu", "osuap"):
                raw_mode, variant = "osu", "ap"
            elif raw_mode == "rx!taiko":
                raw_mode, variant = "taiko", "rx"
            elif raw_mode == "rx!catch":
                raw_mode, variant = "fruits", "rx"
            mode = mode_aliases.get(raw_mode, raw_mode)
            if variant in ("", "vanilla", "all", "vn"):
                variant = ""
            elif variant == "relax":
                variant = "rx"
            elif variant == "autopilot":
                variant = "ap"
            limit = max(1, min(15, int(args.get("limit", 10))))
            params = {"variant": variant} if variant else {}
            r = await http.get(
                f"{WEB_BASE}/rankings/top-plays/{mode}",
                params=params,
                follow_redirects=True,
                timeout=15.0,
            )
            if not r.is_success:
                return json.dumps({"error": f"Top plays lookup failed (HTTP {r.status_code})"})
            m = re.search(r'data-props="([^"]+)"\s+data-react="ranking-top-plays"', r.text)
            if not m:
                return json.dumps({"error": "Top plays data not found on page"})
            props = json.loads(html.unescape(m.group(1)))
            scores = (props.get("scores") or [])[:limit]
            out = []
            for idx, s in enumerate(scores, start=int(props.get("first_score_rank") or 1)):
                bm = s.get("beatmap") or {}
                bms = s.get("beatmapset") or {}
                u = s.get("user") or {}
                stats = s.get("statistics") or {}
                mods = [
                    mod.get("acronym")
                    for mod in (s.get("mods") or [])
                    if isinstance(mod, dict) and mod.get("acronym")
                ]
                acc = s.get("accuracy")
                out.append({
                    "rank": idx,
                    "player": u.get("username"),
                    "country": u.get("country_code"),
                    "beatmap": f"{bms.get('artist', '?')} - {bms.get('title', '?')} [{bm.get('version', '?')}]",
                    "stars": bm.get("difficulty_rating"),
                    "pp": round(float(s["pp"]), 2) if s.get("pp") is not None else None,
                    "accuracy": round(float(acc) * 100, 2) if acc is not None else None,
                    "max_combo": s.get("max_combo"),
                    "misses": stats.get("miss", 0),
                    "mods": mods,
                    "ended_at": s.get("ended_at"),
                })
            return json.dumps({
                "mode": mode,
                "variant": variant or "vanilla",
                "url": str(r.url),
                "top_plays": out,
            })

        if name == "search_players":
            r = await http.get(f"{API_BASE}/v1/search_players", params={"q": args["query"]})
            if not r.is_success:
                return json.dumps({"error": f"Search failed (HTTP {r.status_code})"})
            return json.dumps({"results": (r.json().get("result") or [])[:10]})

        if name == "read_wiki_page":
            page = args["page"].strip()
            lang = "th" if str(args.get("lang", "en")).strip().lower() == "th" else "en"
            # Match case-insensitively or by substring
            rel = WIKI_PAGES.get(page)
            if not rel:
                low = page.lower()
                for k, v in WIKI_PAGES.items():
                    if k.lower() == low or low in k.lower():
                        rel = v
                        page = k
                        break
            if not rel:
                return json.dumps({"error": "Unknown wiki page", "available_pages": list(WIKI_PAGES.keys())})
            target_rel = rel.replace("/en.md", f"/{lang}.md") if lang != "en" else rel
            r = await http.get(f"{WIKI_RAW}/{target_rel}")
            if not r.is_success and lang != "en":
                lang = "en"
                r = await http.get(f"{WIKI_RAW}/{rel}")
            if not r.is_success:
                return json.dumps({"error": f"Wiki fetch failed (HTTP {r.status_code})"})
            text = re.sub(r"<!--.*?-->", "", r.text, flags=re.S).strip()
            return json.dumps({"page": page, "lang": lang, "url": f"https://osu.somtum.fun/wiki/{lang}/{page}", "content": text[:14000]})

        if name == "read_official_osu_wiki":
            lang = re.sub(r"[^a-z-]", "", str(args.get("lang", "en")).strip().lower()) or "en"
            path = str(args.get("path") or "").strip().strip("/")
            if path.startswith("wiki/"):
                path = path[5:]
            if path.endswith(".md"):
                path = path.rsplit("/", 1)[0]
            ua_hdr = {"User-Agent": "somtum-ai-bot/1.0", "Accept": "application/vnd.github+json"}
            if path:
                if ".." in path.split("/"):
                    return json.dumps({"error": "Invalid wiki path"})
                r = await http.get(f"https://raw.githubusercontent.com/ppy/osu-wiki/master/wiki/{path}/{lang}.md", headers=ua_hdr, timeout=10.0)
                if not r.is_success and lang != "en":
                    lang = "en"
                    r = await http.get(f"https://raw.githubusercontent.com/ppy/osu-wiki/master/wiki/{path}/en.md", headers=ua_hdr, timeout=10.0)
                if not r.is_success:
                    return json.dumps({"error": f"osu-wiki article '{path}' not found (HTTP {r.status_code})"})
                text = re.sub(r"<!--.*?-->", "", r.text, flags=re.S).strip()
                return json.dumps({
                    "path": path,
                    "lang": lang,
                    "url": f"https://osu.ppy.sh/wiki/{lang}/{path}",
                    "content": text[:10000],
                })
            query = str(args.get("query") or "").strip().lower()
            if not query:
                return json.dumps({"error": "Provide 'query' or 'path'"})
            import time as _time
            now = _time.monotonic()
            cached = _github_tree_cache.get("ppy/osu-wiki")
            if cached and now - cached[1] < 1800:
                articles = cached[0]
            else:
                rt = await http.get(
                    "https://api.github.com/repos/ppy/osu-wiki/git/trees/master",
                    params={"recursive": "1"},
                    headers=ua_hdr,
                    timeout=15.0,
                )
                if not rt.is_success:
                    return json.dumps({"error": f"osu-wiki index lookup failed (HTTP {rt.status_code})"})
                articles = [
                    item["path"][5:-6]
                    for item in (rt.json().get("tree") or [])
                    if item.get("type") == "blob" and item["path"].startswith("wiki/") and item["path"].endswith("/en.md")
                ]
                _github_tree_cache["ppy/osu-wiki"] = (articles, now)
            tokens = [t for t in re.split(r"[\s/_-]+", query) if t]
            scored = []
            for a in articles:
                al = a.lower()
                hits = sum(1 for t in tokens if t in al)
                if hits:
                    scored.append((hits, -len(a), a))
            scored.sort(reverse=True)
            return json.dumps({"query": query, "matches": [a for _, _, a in scored[:20]]})

        if name == "web_search":
            query = str(args.get("query") or "").strip()[:200]
            if not query:
                return json.dumps({"error": "query is required"})
            lang = re.sub(r"[^a-z]", "", str(args.get("lang") or "en").lower())[:5] or "en"
            if re.search(r"[\u0E00-\u0E7F]", query):
                lang = "th"
            ua_hdr = {"User-Agent": "somtum-ai-bot/1.0 (https://osu.somtum.fun)"}

            # 1. Optional full web search engine API if configured
            if BRAVE_SEARCH_API_KEY:
                rb = await http.get(
                    "https://api.search.brave.com/res/v1/web/search",
                    params={"q": query, "count": 6},
                    headers={**ua_hdr, "Accept": "application/json", "X-Subscription-Token": BRAVE_SEARCH_API_KEY},
                    timeout=10.0,
                )
                if rb.is_success:
                    results = [
                        {"title": w.get("title"), "url": w.get("url"), "snippet": w.get("description")}
                        for w in (rb.json().get("web", {}).get("results") or [])[:6]
                    ]
                    return json.dumps({"engine": "brave", "query": query, "results": results})
            if TAVILY_API_KEY:
                rt = await http.post(
                    "https://api.tavily.com/search",
                    json={"api_key": TAVILY_API_KEY, "query": query, "max_results": 6},
                    headers=ua_hdr,
                    timeout=10.0,
                )
                if rt.is_success:
                    results = [
                        {"title": w.get("title"), "url": w.get("url"), "snippet": (w.get("content") or "")[:300]}
                        for w in (rt.json().get("results") or [])[:6]
                    ]
                    return json.dumps({"engine": "tavily", "query": query, "results": results})

            # 2. Keyless multi-source public search: Wikipedia (lang + en) + GitHub global + StackExchange
            async def _wiki(wlang: str) -> list[dict[str, Any]]:
                try:
                    rw = await http.get(
                        f"https://{wlang}.wikipedia.org/w/api.php",
                        params={"action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": 3},
                        headers=ua_hdr,
                        timeout=8.0,
                    )
                    if not rw.is_success:
                        return []
                    out = []
                    for it in (rw.json().get("query", {}).get("search") or [])[:3]:
                        snip = re.sub(r"<[^>]+>", "", html.unescape(it.get("snippet") or "")).strip()
                        title = it.get("title", "")
                        out.append({
                            "source": f"wikipedia-{wlang}",
                            "title": title,
                            "url": f"https://{wlang}.wikipedia.org/wiki/{title.replace(' ', '_')}",
                            "snippet": snip,
                        })
                    return out
                except Exception:
                    return []

            async def _github() -> list[dict[str, Any]]:
                out_gh: list[dict[str, Any]] = []
                gh_hdr = {**ua_hdr, "Accept": "application/vnd.github+json"}
                try:
                    rr, rg = await asyncio.gather(
                        http.get("https://api.github.com/search/repositories", params={"q": query, "per_page": 4}, headers=gh_hdr, timeout=8.0),
                        http.get("https://api.github.com/search/issues", params={"q": query, "per_page": 3}, headers=gh_hdr, timeout=8.0),
                    )
                    if rr.is_success:
                        for it in (rr.json().get("items") or [])[:4]:
                            out_gh.append({
                                "source": "github-repo",
                                "title": f"{it.get('full_name')} ({it.get('stargazers_count', 0)}★)",
                                "url": it.get("html_url"),
                                "snippet": (it.get("description") or "")[:240],
                            })
                    if rg.is_success:
                        for it in (rg.json().get("items") or [])[:3]:
                            out_gh.append({
                                "source": "github-issue",
                                "title": it.get("title"),
                                "url": it.get("html_url"),
                                "snippet": (it.get("body") or "")[:220].replace("\n", " "),
                            })
                except Exception:
                    pass
                return out_gh

            async def _stackex() -> list[dict[str, Any]]:
                try:
                    rs = await http.get(
                        "https://api.stackexchange.com/2.3/search/advanced",
                        params={"order": "desc", "sort": "relevance", "q": query, "site": "stackoverflow", "pagesize": 2},
                        headers=ua_hdr,
                        timeout=8.0,
                    )
                    ru = await http.get(
                        "https://api.stackexchange.com/2.3/search/advanced",
                        params={"order": "desc", "sort": "relevance", "q": query, "site": "unix", "pagesize": 2},
                        headers=ua_hdr,
                        timeout=8.0,
                    )
                    items = []
                    for r_x, sname in ((ru, "unix.stackexchange"), (rs, "stackoverflow")):
                        if r_x.is_success:
                            for it in (r_x.json().get("items") or [])[:2]:
                                items.append({
                                    "source": sname,
                                    "title": html.unescape(it.get("title") or ""),
                                    "url": it.get("link"),
                                    "answered": it.get("is_answered"),
                                })
                    return items
                except Exception:
                    return []

            tasks = [_wiki(lang), _github(), _stackex()]
            if lang != "en":
                tasks.append(_wiki("en"))
            batches = await asyncio.gather(*tasks)
            combined = [item for batch in batches for item in batch]
            return json.dumps({"engine": "multi-public (wikipedia+github+stackexchange)", "query": query, "results": combined})

        if name == "read_web_page":
            target = _validate_public_https_url(str(args.get("url") or ""))
            ua_hdr = {"User-Agent": "somtum-ai-bot/1.0 (https://osu.somtum.fun)"}
            # Manually follow up to 3 redirects while validating EVERY hop against SSRF
            resp = None
            for _ in range(4):
                resp = await http.get(target, headers=ua_hdr, follow_redirects=False, timeout=10.0)
                if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                    target = _validate_public_https_url(urljoin(target, resp.headers["location"]))
                    continue
                break
            if resp is None or not resp.is_success:
                code = resp.status_code if resp is not None else 0
                return json.dumps({"error": f"Fetch failed (HTTP {code})"})
            ctype = (resp.headers.get("content-type") or "").lower()
            if "json" in ctype:
                return json.dumps({"url": target, "content": resp.text[:8000]})
            raw_html = resp.text[:150000]
            tm = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.S | re.I)
            title = re.sub(r"\s+", " ", html.unescape(tm.group(1))).strip() if tm else ""
            cleaned = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I)
            cleaned = re.sub(r"<[^>]+>", " ", cleaned)
            cleaned = re.sub(r"\s+", " ", html.unescape(cleaned)).strip()
            return json.dumps({"url": target, "title": title[:200], "content": cleaned[:8000]})

        if name == "get_recent_releases":
            repo = args.get("repo", "TumThai")
            if repo not in ("TumThai", "somtum-launcher", "tosu"):
                return json.dumps({"error": "Unsupported repo"})
            limit = max(1, min(5, int(args.get("limit", 3))))
            r = await http.get(
                f"https://api.github.com/repos/somtum-fun/{repo}/releases",
                params={"per_page": limit},
                headers={"Accept": "application/vnd.github+json"},
            )
            if not r.is_success:
                return json.dumps({"error": f"GitHub API error (HTTP {r.status_code})"})
            out = [
                {
                    "tag": rel.get("tag_name"),
                    "name": rel.get("name"),
                    "prerelease": rel.get("prerelease"),
                    "published_at": rel.get("published_at"),
                    "url": rel.get("html_url"),
                    "body": (rel.get("body") or "")[:1000],
                }
                for rel in r.json()[:limit]
            ]
            return json.dumps({"repo": f"somtum-fun/{repo}", "releases": out})

        if name == "search_github_issues_and_discussions":
            repo = str(args.get("repo", "ppy/osu")).strip()
            if repo not in PUBLIC_GITHUB_REPOS:
                return json.dumps({"error": f"Repo '{repo}' is not in the public allowlist"})
            query = str(args.get("query", "")).strip()[:200]
            if not query:
                return json.dumps({"error": "query is required"})
            limit = max(1, min(8, int(args.get("limit", 5))))
            gh_headers = {"User-Agent": "somtum-ai-bot/1.0", "Accept": "application/vnd.github+json"}

            discussions: list[dict[str, Any]] = []
            try:
                rd = await http.get(
                    f"https://github.com/{repo}/discussions",
                    params={"discussions_q": query},
                    headers={"User-Agent": "somtum-ai-bot/1.0"},
                    timeout=10.0,
                )
                if rd.is_success:
                    seen: set[int] = set()
                    idx = rd.text.find("discussions-list")
                    search_html = rd.text[idx:] if idx != -1 else rd.text
                    for m in re.finditer(
                        rf'href="/{re.escape(repo)}/discussions/(\d+)"[^>]*>(.*?)</a>',
                        search_html,
                        re.S,
                    ):
                        num = int(m.group(1))
                        title = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", m.group(2)))).strip()
                        if not title or num in seen:
                            continue
                        seen.add(num)
                        discussions.append({
                            "number": num,
                            "title": title[:160],
                            "url": f"https://github.com/{repo}/discussions/{num}",
                        })
                        if len(discussions) >= limit:
                            break
            except Exception:
                pass

            issues: list[dict[str, Any]] = []
            try:
                ri = await http.get(
                    "https://api.github.com/search/issues",
                    params={"q": f"repo:{repo} {query}", "per_page": limit},
                    headers=gh_headers,
                    timeout=10.0,
                )
                if ri.is_success:
                    for it in (ri.json().get("items") or [])[:limit]:
                        issues.append({
                            "number": it.get("number"),
                            "title": (it.get("title") or "")[:160],
                            "state": it.get("state"),
                            "comments": it.get("comments"),
                            "url": it.get("html_url"),
                        })
            except Exception:
                pass

            return json.dumps({"repo": repo, "query": query, "discussions": discussions, "issues": issues})

        if name == "read_github_thread":
            repo = str(args.get("repo", "ppy/osu")).strip()
            if repo not in PUBLIC_GITHUB_REPOS:
                return json.dumps({"error": f"Repo '{repo}' is not in the public allowlist"})
            kind = "issue" if str(args.get("kind", "discussion")).lower() == "issue" else "discussion"
            number = int(args["number"])
            if kind == "issue":
                gh_headers = {"User-Agent": "somtum-ai-bot/1.0", "Accept": "application/vnd.github+json"}
                ri = await http.get(f"https://api.github.com/repos/{repo}/issues/{number}", headers=gh_headers, timeout=10.0)
                if not ri.is_success:
                    return json.dumps({"error": f"Issue lookup failed (HTTP {ri.status_code})"})
                data = ri.json()
                comments_out: list[str] = []
                rc = await http.get(
                    f"https://api.github.com/repos/{repo}/issues/{number}/comments",
                    params={"per_page": 8},
                    headers=gh_headers,
                    timeout=10.0,
                )
                if rc.is_success:
                    for c in rc.json()[:8]:
                        user = (c.get("user") or {}).get("login", "?")
                        comments_out.append(f"{user}: {(c.get('body') or '')[:600]}")
                return json.dumps({
                    "repo": repo,
                    "kind": "issue",
                    "number": number,
                    "title": data.get("title"),
                    "state": data.get("state"),
                    "url": data.get("html_url"),
                    "body": (data.get("body") or "")[:1500],
                    "comments": comments_out,
                })
            # Discussion HTML parse (public, no token required)
            rd = await http.get(
                f"https://github.com/{repo}/discussions/{number}",
                headers={"User-Agent": "somtum-ai-bot/1.0"},
                timeout=10.0,
            )
            if not rd.is_success:
                return json.dumps({"error": f"Discussion lookup failed (HTTP {rd.status_code})"})
            tm = re.search(r"<title>(.*?)</title>", rd.text, re.S)
            title = html.unescape(tm.group(1)).strip() if tm else f"Discussion #{number}"
            raw_blocks = re.findall(r'<td[^>]*class="[^"]*comment-body[^"]*"[^>]*>(.*?)</td>', rd.text, re.S)
            cleaned_blocks: list[str] = []
            for b in raw_blocks:
                txt = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", b))).strip()
                if txt:
                    cleaned_blocks.append(txt[:700])
            # Keep OP + first 3 replies + last 4 replies (where accepted fixes usually live)
            if len(cleaned_blocks) > 8:
                cleaned_blocks = cleaned_blocks[:4] + cleaned_blocks[-4:]
            return json.dumps({
                "repo": repo,
                "kind": "discussion",
                "number": number,
                "title": title,
                "url": f"https://github.com/{repo}/discussions/{number}",
                "posts": cleaned_blocks,
            })

        if name == "read_public_source_file":
            repo = str(args.get("repo", "somtum-fun/TumThai")).strip()
            branch = PUBLIC_GITHUB_REPOS.get(repo)
            if not branch:
                return json.dumps({"error": f"Repo '{repo}' is not in the public allowlist"})
            path = str(args.get("path") or "").strip().lstrip("/")
            if path:
                if ".." in path.split("/"):
                    return json.dumps({"error": "Invalid path"})
                r = await http.get(
                    f"https://raw.githubusercontent.com/{repo}/{branch}/{path}",
                    headers={"User-Agent": "somtum-ai-bot/1.0"},
                    timeout=10.0,
                )
                if not r.is_success:
                    return json.dumps({"error": f"File fetch failed (HTTP {r.status_code})"})
                return json.dumps({
                    "repo": repo,
                    "path": path,
                    "url": f"https://github.com/{repo}/blob/{branch}/{path}",
                    "content": r.text[:6000],
                })
            query = str(args.get("query") or "").strip().lower()
            if not query:
                return json.dumps({"error": "Provide either 'path' or 'query'"})
            import time as _time
            now = _time.monotonic()
            cached = _github_tree_cache.get(repo)
            if cached and now - cached[1] < 900:
                files = cached[0]
            else:
                rt = await http.get(
                    f"https://api.github.com/repos/{repo}/git/trees/{branch}",
                    params={"recursive": "1"},
                    headers={"User-Agent": "somtum-ai-bot/1.0", "Accept": "application/vnd.github+json"},
                    timeout=15.0,
                )
                if not rt.is_success:
                    return json.dumps({"error": f"Repo tree lookup failed (HTTP {rt.status_code})"})
                files = [item["path"] for item in (rt.json().get("tree") or []) if item.get("type") == "blob"]
                _github_tree_cache[repo] = (files, now)
            matches = [f for f in files if query in f.lower()][:25]
            return json.dumps({"repo": repo, "query": query, "matches": matches})

        if name == "read_channel_polls":
            if discord_channel is None:
                return json.dumps({"error": "No Discord channel context"})
            limit = max(5, min(50, int(args.get("limit", 25))))
            polls = []
            async for msg in discord_channel.history(limit=limit):
                poll = getattr(msg, "poll", None)
                if poll is not None:
                    answers = [
                        {"text": a.text, "votes": a.vote_count}
                        for a in (poll.answers or [])
                    ]
                    polls.append({
                        "author": msg.author.display_name,
                        "question": poll.question,
                        "total_votes": poll.total_votes,
                        "finalized": poll.is_finalised(),
                        "answers": answers,
                        "created_at": msg.created_at.isoformat(),
                    })
            return json.dumps({"polls": polls})

        return json.dumps({"error": f"Unknown tool '{name}'"})
    except Exception as exc:
        return json.dumps({"error": f"Tool '{name}' failed: {type(exc).__name__}: {exc}"})
