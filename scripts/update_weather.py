#!/usr/bin/env python3
"""Regenerate the weather window of banner.svg (Hosur, Tamil Nadu, India).

Design rules
------------
* The banner artwork is static. This script replaces ONLY the block between
  ``<!-- WEATHER:START -->`` and ``<!-- WEATHER:END -->`` in the SVG, so a
  weather refresh can never overwrite any other illustration.
* Weather data comes from Open-Meteo (https://open-meteo.com, no API key).
* Nothing is ever invented. If the API is unreachable the last good payload
  from the cache file is reused (state="cached"); with no cache at all an
  honest "Weather data unavailable" scene is shown.

Usage
-----
    python3 scripts/update_weather.py --input banner.svg

Test-only switches (never used by the workflow):
    --mock --weather-code 61 --temperature 24 --is-day 1   # render a scene
    --offline                                              # force fallback
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

# --- Location: Hosur, Tamil Nadu, India ------------------------------------
LATITUDE = 12.7403
LONGITUDE = 77.8253
LOCATION = "Hosur"
TIMEZONE = "Asia/Kolkata"
API_URL = (
    "https://api.open-meteo.com/v1/forecast"
    f"?latitude={LATITUDE}&longitude={LONGITUDE}"
    "&current=temperature_2m,weather_code,is_day"
    "&timezone=Asia%2FKolkata"
)

START_MARK = "<!-- WEATHER:START -->"
END_MARK = "<!-- WEATHER:END -->"

# --- WMO weather code classification ---------------------------------------
# weather_code -> (scene palette, human-readable condition name)
WMO = {
    0: ("sunny", "Clear sky"),
    1: ("sunny", "Mainly clear"),
    2: ("partly", "Partly cloudy"),
    3: ("cloudy", "Overcast"),
    45: ("foggy", "Fog"),
    48: ("foggy", "Rime fog"),
    51: ("rainy", "Light drizzle"),
    53: ("rainy", "Drizzle"),
    55: ("rainy", "Heavy drizzle"),
    56: ("rainy", "Freezing drizzle"),
    57: ("rainy", "Freezing drizzle"),
    61: ("rainy", "Light rain"),
    63: ("rainy", "Rain"),
    65: ("rainy", "Heavy rain"),
    66: ("rainy", "Freezing rain"),
    67: ("rainy", "Freezing rain"),
    71: ("snowy", "Light snow"),
    73: ("snowy", "Snow"),
    75: ("snowy", "Heavy snow"),
    77: ("snowy", "Snow grains"),
    80: ("rainy", "Rain showers"),
    81: ("rainy", "Rain showers"),
    82: ("rainy", "Heavy rain showers"),
    85: ("snowy", "Snow showers"),
    86: ("snowy", "Heavy snow showers"),
    95: ("stormy", "Thunderstorm"),
    96: ("stormy", "Thunderstorm, hail"),
    99: ("stormy", "Thunderstorm, hail"),
}
DRIZZLE_CODES = {51, 53, 55, 56, 57}

# --- Scene palettes (4 sky bands, distant hills, ground, tree, cloud tones) --
def _pal(sky, hill, ground, tree, cloud, veil=None):
    return {"sky": sky, "hill": hill, "ground": ground, "tree": tree,
            "cloud": cloud, "veil": veil}


PALETTES = {
    "sunny": {
        "day":   _pal(["#5bb8ef", "#78cbf5", "#95d9f9", "#b2e6fc"],
                      "#6fbf73", "#57a862", "#3f8f4f", ("#ffffff", "#dce6f0")),
        "night": _pal(["#0a0e2a", "#0e1334", "#131940", "#1a2150"],
                      "#24513a", "#1b4030", "#163326", ("#404a6b", "#303850")),
    },
    "cloudy": {
        "day":   _pal(["#9fb4c8", "#aec0d1", "#bccadb", "#c9d5e2"],
                      "#5fae66", "#4f9a58", "#3a7f47", ("#eef3f8", "#d3dde8")),
        "night": _pal(["#171d33", "#1c2340", "#222a4a", "#293254"],
                      "#1e4530", "#183826", "#122b1e", ("#333c58", "#272e45")),
    },
    "rainy": {
        "day":   _pal(["#7d8ea3", "#8a9bb0", "#97a8bc", "#a4b4c6"],
                      "#3f6b4a", "#35593f", "#2a4a35", ("#b8c4d2", "#9fadc0")),
        "night": _pal(["#12172a", "#171d33", "#1c2440", "#222b4a"],
                      "#1a3b2a", "#14301f", "#10271a", ("#2a3248", "#222a3e")),
    },
    "foggy": {
        "day":   _pal(["#b9c2c9", "#c4ccd2", "#cfd6db", "#d9dee2"],
                      "#8fa08f", "#7d8f7d", "#6d7f6d", ("#d8dee4", "#c6ced6"),
                      veil=("#ffffff", 0.15)),
        "night": _pal(["#2a3040", "#323949", "#3a4151", "#424a5a"],
                      "#333c4a", "#2b333f", "#242b36", ("#3c4356", "#333a4c"),
                      veil=("#8a93a8", 0.18)),
    },
    "stormy": {
        "day":   _pal(["#4a5568", "#525e72", "#5a677c", "#627085"],
                      "#2f4a3a", "#263c2f", "#1f3227", ("#3f4757", "#333a49")),
        "night": _pal(["#0c101c", "#101524", "#151b2e", "#1a2138"],
                      "#14281f", "#0f2017", "#0b1a12", ("#1c2233", "#161b2a")),
    },
    "snowy": {
        "day":   _pal(["#aebccd", "#bcc9d8", "#c9d5e1", "#d6e0ea"],
                      "#cfdbe6", "#bcccd9", "#9fb2c2", ("#e8eef5", "#ccd6e0")),
        "night": _pal(["#151c2e", "#1a2236", "#202a40", "#27314c"],
                      "#26303f", "#1f2836", "#1a222e", ("#2c3548", "#232b3c")),
    },
}

# Cloud placements per scene (x, y of a 64x30 pixel cloud).
CLOUDS = {
    "sunny-clear": [],
    "sunny-mild": [(316, 164)],
    "partly": [(168, 158), (96, 214)],
    "cloudy": [(94, 142), (206, 164), (128, 212), (300, 158)],
    "rainy": [(94, 136), (212, 146), (146, 196)],
    "stormy": [(94, 134), (196, 150), (280, 136)],
    "snowy": [(94, 136), (212, 146), (146, 196)],
    "foggy": [],
}

STARS = [(112, 146), (170, 138), (222, 168), (286, 150), (128, 210),
         (204, 232), (262, 200), (374, 224), (150, 262), (346, 266)]
TWINKLE_STARS = {0: "0s", 3: "0.9s", 6: "1.7s"}


# --------------------------------------------------------------------------- #
# Data acquisition
# --------------------------------------------------------------------------- #
def _ssl_context():
    """Return a TLS context.

    GitHub's Ubuntu runners use the system CA bundle automatically; on some
    local macOS Python installs the default paths are empty, so prefer
    certifi's bundle when it is available.
    """
    import ssl

    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def fetch_weather(url: str, timeout: float) -> dict:
    """Fetch current conditions from Open-Meteo. Raises on any failure."""
    req = urllib.request.Request(url, headers={"User-Agent": "praveen-profile-banner/1.0"})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        payload = json.load(resp)
    current = payload["current"]
    return {
        "temperature": float(current["temperature_2m"]),
        "code": int(current["weather_code"]),
        "is_day": int(current["is_day"]),
        "observed": str(current["time"]),
    }


def load_cache(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        float(data["temperature"])
        int(data["code"])
        int(data["is_day"])
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_cache(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- #
# Scene construction (pure SVG string building)
# --------------------------------------------------------------------------- #
def classify(code: int) -> tuple[str, str]:
    return WMO.get(code, ("cloudy", f"Weather code {code}"))


def cloud_svg(x: int, y: int, body: str, shade: str) -> str:
    return (
        f'<g transform="translate({x},{y})">'
        f'<rect x="0" y="16" width="64" height="14" fill="{body}"/>'
        f'<rect x="8" y="8" width="26" height="8" fill="{body}"/>'
        f'<rect x="28" y="2" width="22" height="14" fill="{body}"/>'
        f'<rect x="46" y="10" width="16" height="10" fill="{body}"/>'
        f'<rect x="0" y="26" width="64" height="4" fill="{shade}"/>'
        f"</g>"
    )


def sun_svg() -> str:
    rays = "".join(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#ffd93d"/>'
        for x, y, w, h in [
            (155, 144, 6, 8), (155, 200, 6, 8), (128, 171, 8, 6), (180, 171, 8, 6),
            (136, 152, 6, 6), (174, 152, 6, 6), (136, 194, 6, 6), (174, 194, 6, 6),
        ]
    )
    body = "".join(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#ffd93d"/>'
        for x, y, w, h in [
            (150, 158, 16, 4), (144, 162, 28, 6), (140, 168, 36, 16),
            (144, 184, 28, 6), (150, 190, 16, 4),
        ]
    )
    return (
        "<g>"
        f'<g>{rays}<animate attributeName="opacity" values="0.75;1;0.75" '
        'dur="4s" repeatCount="indefinite"/></g>'
        f"{body}</g>"
    )


def moon_svg() -> str:
    moon = "".join(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{c}"/>'
        for x, y, w, h, c in [
            (326, 152, 12, 4, "#f0ead0"), (320, 156, 24, 6, "#f0ead0"),
            (316, 162, 32, 16, "#f0ead0"), (320, 178, 24, 6, "#f0ead0"),
            (326, 184, 12, 4, "#f0ead0"),
            (324, 164, 7, 7, "#d8d0b0"), (336, 172, 6, 6, "#d8d0b0"),
        ]
    )
    stars = []
    for i, (x, y) in enumerate(STARS):
        if i in TWINKLE_STARS:
            stars.append(
                f'<rect x="{x}" y="{y}" width="4" height="4" fill="#e8ecff">'
                f'<animate attributeName="opacity" values="0.4;1;0.4" '
                f'dur="2.6s" begin="{TWINKLE_STARS[i]}" repeatCount="indefinite"/>'
                "</rect>"
            )
        else:
            stars.append(f'<rect x="{x}" y="{y}" width="4" height="4" fill="#e8ecff"/>')
    return f"<g>{moon}{''.join(stars)}</g>"


def ground_svg(pal: dict) -> str:
    return "".join([
        f'<rect x="94" y="334" width="312" height="26" fill="{pal["ground"]}"/>',
        f'<rect x="120" y="326" width="96" height="8" fill="{pal["hill"]}"/>',
        f'<rect x="144" y="318" width="48" height="8" fill="{pal["hill"]}"/>',
        f'<rect x="272" y="328" width="88" height="6" fill="{pal["hill"]}"/>',
        f'<rect x="292" y="322" width="48" height="6" fill="{pal["hill"]}"/>',
        f'<rect x="346" y="300" width="5" height="34" fill="{pal["tree"]}"/>',
        f'<rect x="336" y="294" width="26" height="8" fill="{pal["tree"]}"/>',
        f'<rect x="340" y="288" width="18" height="6" fill="{pal["tree"]}"/>',
    ])


def rain_svg(code: int) -> str:
    cols = [104, 146, 188, 230, 272, 314, 356, 398]
    if code in DRIZZLE_CODES:
        cols, drop_h, dur, color, op = [124, 208, 292, 376], 8, "0.9s", "#a8c4de", 0.7
    elif code >= 95:
        cols, drop_h, dur, color, op = cols, 14, "0.4s", "#8fb4d6", 0.7
    else:
        drop_h, dur, color, op = 12, "0.55s", "#9fc8ea", 0.85
    rows = "".join(
        f'<rect x="{x}" y="{y}" width="3" height="{drop_h}"/>'
        for y in range(104, 356, 24) for x in cols
    )
    return (
        f'<g fill="{color}" opacity="{op}">{rows}'
        '<animateTransform attributeName="transform" type="translate" '
        f'values="0 0; 0 24" dur="{dur}" repeatCount="indefinite"/></g>'
    )


def snow_svg() -> str:
    cols = [104, 146, 188, 230, 272, 314, 356, 394]
    rows = "".join(
        f'<rect x="{x}" y="{y}" width="5" height="5"/>'
        for y in range(104, 356, 24) for x in cols
    )
    return (
        f'<g fill="#ffffff" opacity="0.9">{rows}'
        '<animateTransform attributeName="transform" type="translate" '
        'values="0 0; 0 24" dur="2.2s" repeatCount="indefinite"/></g>'
    )


def fog_svg(pal: dict) -> str:
    parts = []
    if pal["veil"]:
        color, op = pal["veil"]
        parts.append(f'<rect x="94" y="128" width="312" height="232" fill="{color}" opacity="{op}"/>')
    for y, h, op, begin in [(150, 26, 0.35, "0s"), (196, 30, 0.3, "2s"),
                            (250, 34, 0.35, "4s"), (304, 40, 0.4, "6s")]:
        parts.append(
            f'<rect x="84" y="{y}" width="332" height="{h}" fill="#ffffff" opacity="{op}">'
            '<animateTransform attributeName="transform" type="translate" '
            'values="0 0; 10 0; 0 0" keyTimes="0;0.5;1" dur="7s" '
            f'begin="{begin}" repeatCount="indefinite"/></rect>'
        )
    return "".join(parts)


def lightning_svg() -> str:
    steps = [(312, 166), (304, 178), (296, 190), (304, 202),
             (296, 214), (288, 226), (296, 238)]
    bolt = "".join(
        f'<rect x="{x}" y="{y}" width="14" height="12" fill="#ffe45e"/>'
        for x, y in steps
    )
    glow = "".join(
        f'<rect x="{x + 6}" y="{y}" width="14" height="12" fill="#fff6c2"/>'
        for x, y in steps
    )
    return (
        "<g>"
        '<g opacity="0.25">' + glow + "</g>" + bolt +
        '<animate attributeName="opacity" values="0;0;1;0;1;0;0" '
        'keyTimes="0;0.42;0.45;0.48;0.6;0.63;1" dur="3.5s" repeatCount="indefinite"/>'
        "</g>"
    )


def build_inner(temp: float, code: int, is_day: bool) -> str:
    """Return the SVG inner content for the window scene."""
    scene, _condition = classify(code)
    day_key = "day" if is_day else "night"
    palette_scene = "sunny" if scene == "partly" else scene
    pal = PALETTES[palette_scene][day_key]

    parts = []
    # sky bands
    for i, color in enumerate(pal["sky"]):
        parts.append(f'<rect x="94" y="{128 + i * 58}" width="312" height="58" fill="{color}"/>')

    # celestial bodies (only when the sky would actually show them)
    if scene in ("sunny", "partly"):
        parts.append(sun_svg() if is_day else moon_svg())

    # clouds (with a slow, subtle drift)
    if scene == "sunny" and code == 0:
        cloud_key = "sunny-clear"
    elif scene == "sunny":
        cloud_key = "sunny-mild"
    else:
        cloud_key = scene
    body, shade = pal["cloud"]
    clouds = "".join(cloud_svg(x, y, body, shade) for x, y in CLOUDS[cloud_key])
    if clouds:
        parts.append(
            f'<g>{clouds}<animateTransform attributeName="transform" type="translate" '
            'values="0 0; 6 0; 0 0" keyTimes="0;0.5;1" dur="9s" repeatCount="indefinite"/></g>'
        )

    # distant scenery
    parts.append(ground_svg(pal))

    # precipitation
    if scene == "rainy":
        parts.append(rain_svg(code))
    elif scene == "stormy":
        parts.append(rain_svg(95))
    elif scene == "snowy":
        parts.append(snow_svg())

    # fog sits in front of everything
    if scene == "foggy":
        parts.append(fog_svg(pal))

    if scene == "stormy":
        parts.append(lightning_svg())

    return "\n".join(parts)


def wrap_group(state: str, observed: str, inner: str) -> str:
    """Weather scene only — the label box under the window was removed by
    design, so state/observation time live in data attributes alone."""
    return (
        f'    <g id="weather-scene" data-weather="{state}" data-observed="{html.escape(observed)}">\n'
        f'      <g clip-path="url(#glassClip)">\n{inner}\n      </g>\n'
        "    </g>"
    )


def unavailable_group() -> str:
    inner = "\n".join([
        '<rect x="94" y="128" width="312" height="58" fill="#3a4152"/>',
        '<rect x="94" y="186" width="312" height="58" fill="#424a5a"/>',
        '<rect x="94" y="244" width="312" height="58" fill="#4a5263"/>',
        '<rect x="94" y="302" width="312" height="58" fill="#525b6d"/>',
        '<rect x="94" y="334" width="312" height="26" fill="#3f4656"/>',
        '<rect x="94" y="128" width="312" height="232" fill="#8a93a8" opacity="0.25"/>',
    ])
    return wrap_group("unavailable", "", inner)


def build_group(payload: dict, fresh: bool) -> str:
    temp = payload["temperature"]
    code = payload["code"]
    is_day = bool(payload["is_day"])
    observed = payload.get("observed", "")

    inner = build_inner(temp, code, is_day)
    state = "live" if fresh else "cached"
    return wrap_group(state, observed, inner)


# --------------------------------------------------------------------------- #
# Injection
# --------------------------------------------------------------------------- #
def inject(svg: str, group: str) -> str:
    start = svg.find(START_MARK)
    end = svg.find(END_MARK)
    if start == -1 or end == -1 or end < start:
        raise SystemExit(
            f"error: weather markers not found in input SVG "
            f"({START_MARK!r} ... {END_MARK!r})"
        )
    return svg[: start + len(START_MARK)] + "\n" + group + "\n    " + svg[end:]


def existing_state(block: str) -> str | None:
    m = re.search(r'data-weather="(\w+)"', block)
    return m.group(1) if m else None


def warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning::{message}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", default="banner.svg", help="SVG containing the weather markers")
    parser.add_argument("--output", default=None, help="where to write (default: in place)")
    parser.add_argument("--cache", default=".weather-cache.json", help="last-good payload file")
    parser.add_argument("--api-url", default=API_URL, help="override Open-Meteo endpoint (tests)")
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--offline", action="store_true", help="skip the network (test fallback)")
    parser.add_argument("--mock", action="store_true",
                        help="TEST ONLY: use the --weather-code/--temperature/--is-day values")
    parser.add_argument("--weather-code", type=int, default=None)
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument("--is-day", type=int, choices=(0, 1), default=None)
    parser.add_argument("--observed", default=None, help="observation time label for --mock")
    args = parser.parse_args(argv)

    input_path = Path(args.input)
    output_path = Path(args.output) if args.output else input_path
    cache_path = Path(args.cache)

    svg = input_path.read_text(encoding="utf-8")
    start = svg.find(START_MARK)
    end = svg.find(END_MARK)
    if start == -1 or end == -1 or end < start:
        print(f"error: weather markers missing in {input_path}", file=sys.stderr)
        return 1
    block = svg[start:end]

    # ---- decide which payload (if any) we can honestly show ----------------
    payload: dict | None = None
    fresh = False

    if args.mock:
        if args.weather_code is None or args.temperature is None or args.is_day is None:
            print("error: --mock requires --weather-code, --temperature and --is-day",
                  file=sys.stderr)
            return 1
        payload = {"temperature": args.temperature, "code": args.weather_code,
                   "is_day": args.is_day,
                   "observed": args.observed or "test-data"}
        fresh = True
        print("note: rendering test data from --mock (this is NOT live weather)")
    elif args.offline:
        print("note: --offline requested, skipping the API")
    else:
        try:
            payload = fetch_weather(args.api_url, args.timeout)
            fresh = True
        except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as exc:
            warn(f"Open-Meteo request failed ({exc}); falling back to cached data")

    if payload is None:
        cached = load_cache(cache_path)
        if cached is not None:
            payload, fresh = cached, False
            warn(f"using cached observation from {cached.get('observed', 'unknown')}")
        elif existing_state(block) in ("live", "cached"):
            # No cache, but the banner already shows a real observation: keep it
            # rather than overwrite real data with an "unavailable" scene.
            warn("no cache available; keeping the last embedded observation")
            return 0
        else:
            new_svg = inject(svg, unavailable_group())
            if new_svg != svg:
                output_path.write_text(new_svg, encoding="utf-8")
            print("rendered honest fallback: weather data unavailable")
            return 0

    group = build_group(payload, fresh)
    new_svg = inject(svg, group)
    if new_svg == svg:
        print("weather scene already up to date")
    else:
        output_path.write_text(new_svg, encoding="utf-8")
        state = "live" if fresh else "cached"
        print(
            f"updated {output_path} [{state}]: "
            f"{LOCATION} {payload['temperature']}°C, "
            f"{classify(payload['code'])[1]}, "
            f"{'day' if payload['is_day'] else 'night'}"
        )

    if fresh and not args.mock:
        save_cache(cache_path, payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
