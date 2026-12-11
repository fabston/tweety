"""
Credit : https://github.com/iSarabjitDhiman/TweeterPy/tree/master/tweeterpy/tid
"""

import base64
import hashlib
import math
import random
import re
import time
from functools import reduce
from typing import List, Union
from urllib.parse import urljoin

import bs4
import httpx

from .utils import base64_encode, float_to_hex, is_odd

# Legacy hash style from older X/Twitter home payloads
ON_DEMAND_HASH_REGEX = re.compile(
    r"""['"]ondemand\.s['"]\s*:\s*['"]([\w-]+)['"]""",
    flags=(re.VERBOSE | re.MULTILINE),
)

# Webpack chunk map (March 2026+): chunk id and file hash are keyed separately
ON_DEMAND_CHUNK_REGEX = re.compile(
    r"""[,{](\d+):["']ondemand\.s["']""",
    flags=(re.VERBOSE | re.MULTILINE),
)

# Direct absolute script URL in HTML (e.g. //abs.twimg.com/...)
ONDEMAND_DIRECT_PATH_REGEX = re.compile(
    r"""(?:https?:)?//abs\.twimg\.com(?P<path>/responsive-web/client-web[^'"]*/ondemand\.s\.[^'"]+?\.js)""",
    flags=(re.VERBOSE | re.MULTILINE),
)

# Relative script URL in HTML (e.g. /responsive-web/client-web/...)
ONDEMAND_REL_PATH_REGEX = re.compile(
    r"""['"](?P<path>/responsive-web/client-web[^'"]*/ondemand\.s\.[^'"]+?\.js)['"]""",
    flags=(re.VERBOSE | re.MULTILINE),
)

# Extract all script src entries from home HTML
SCRIPT_SRC_REGEX = re.compile(
    r"""<script[^>]+src=['"](?P<src>[^'"]+)['"]""",
    flags=(re.IGNORECASE | re.MULTILINE),
)

# Extract preload script href entries from home HTML
PRELOAD_SCRIPT_HREF_REGEX = re.compile(
    r"""<link[^>]+rel=['"]preload['"][^>]+as=['"]script['"][^>]+href=['"](?P<href>[^'"]+)['"]""",
    flags=(re.IGNORECASE | re.MULTILINE),
)

# X's x-web build (since ~2026-12-09) has no ondemand.s file. The home HTML lists its JS assets
# by name in inline scripts instead, and the key indices sit in one of them:
#   ["D2S4gxP0"].forEach(function(name){var href="https://abs.twimg.com/x-web/x-web/assets/"+name+".js";…
XWEB_ASSET_LIST_REGEX = re.compile(
    r"""\[(?P<names>(?:\s*['"][\w-]+['"]\s*,?)+)\]\.forEach\(function\(\w+\)\{var\s+href\s*=\s*['"](?P<base>https://abs\.twimg\.com/[^'"]+/)['"]\s*\+\s*\w+\s*\+\s*['"](?P<ext>\.js)['"]""",
    flags=(re.MULTILINE),
)
XWEB_ASSET_NAME_REGEX = re.compile(r"""['"]([\w-]+)['"]""")

# Any JS asset URL embedded in home HTML (inline manifests, etc.)
EMBEDDED_JS_URL_REGEX = re.compile(
    r"""https://abs\.twimg\.com[^\s"'<>]+\.js""",
    flags=(re.MULTILINE),
)

# Fallback: discover ondemand path inside downloaded JS bundles
ONDEMAND_IN_JS_REGEX = re.compile(
    r"""(?P<path>/responsive-web/client-web[^"']*/ondemand\.s\.[^"']+?\.js)""",
    flags=(re.MULTILINE),
)

# X's x-web build since ~2026-12-11: the home HTML names ONE entry script, which statically imports a dozen
# bundles; one of those loads the transaction-id module with a dynamic import, in backticks:
#   import(`./Bfb5lWTK.js`).then(e=>e.default())      ← the key indices are in that module
JS_STATIC_IMPORT_REGEX = re.compile(r"""(?:\bfrom|\bimport)\s*["'`](?P<path>\.{1,2}/[^"'`]+\.js)["'`]""")
JS_DEFAULT_DYNAMIC_IMPORT_REGEX = re.compile(
    r"""import\(\s*["'`](?P<path>\.{1,2}/[^"'`]+\.js)["'`]\s*\)\.then\(\s*\w+\s*=>\s*\w+\.default\(\)\s*\)"""
)
TRANSACTION_HEADER = "x-client-transaction-id"
MAX_IMPORTED_BUNDLES = 40
# Key indices per site build (the page's own script URLs), for the life of the process — see get_indices.
_INDICES_BY_BUILD = {}

# The numbered loading-animation frames the key derivation reads (see `get_frames`)
FRAME_ID_REGEX = re.compile(r"loading-x-anim-\d+")

# Primary and fallback index extractors
INDICES_REGEX = re.compile(
    r"""\(\s*\w+\[(\d+)\]\s*,\s*16\)""",
    flags=(re.VERBOSE | re.MULTILINE),
)
INDICES_FALLBACK_REGEX = re.compile(
    r"""\[\s*(\d+)\s*\]\s*,\s*16\b""",
    flags=(re.VERBOSE | re.MULTILINE),
)


def interpolate(from_list: List[Union[float, int]], to_list: List[Union[float, int]], f: Union[float, int]):
    if len(from_list) != len(to_list):
        raise Exception(f"Mismatched interpolation arguments {from_list}: {to_list}")
    out = []
    for i in range(len(from_list)):
        out.append(interpolate_num(from_list[i], to_list[i], f))
    return out


def interpolate_num(from_val: List[Union[float, int]], to_val: List[Union[float, int]], f: Union[float, int]):
    if all([isinstance(number, (int, float)) for number in [from_val, to_val]]):
        return from_val * (1 - f) + to_val * f

    if all([isinstance(number, bool) for number in [from_val, to_val]]):
        return from_val if f < 0.5 else to_val


def convert_rotation_to_matrix(rotation: Union[float, int]):
    rad = math.radians(rotation)
    return [math.cos(rad), -math.sin(rad), math.sin(rad), math.cos(rad)]


def convertRotationToMatrix(degrees: Union[float, int]):
    radians = degrees * math.pi / 180
    """
    [cos(r), -sin(r), 0]
    [sin(r), cos(r), 0]

    in this order:
    [cos(r), sin(r), -sin(r), cos(r), 0, 0]
    """
    cos = math.cos(radians)
    sin = math.sin(radians)
    return [cos, sin, -sin, cos, 0, 0]


class Cubic:
    def __init__(self, curves: List[Union[float, int]]):
        self.curves = curves

    def get_value(self, _time: Union[float, int]):
        start_gradient = end_gradient = start = mid = 0.0
        end = 1.0

        if _time <= 0.0:
            if self.curves[0] > 0.0:
                start_gradient = self.curves[1] / self.curves[0]
            elif self.curves[1] == 0.0 and self.curves[2] > 0.0:
                start_gradient = self.curves[3] / self.curves[2]
            return start_gradient * _time

        if _time >= 1.0:
            if self.curves[2] < 1.0:
                end_gradient = (self.curves[3] - 1.0) / (self.curves[2] - 1.0)
            elif self.curves[2] == 1.0 and self.curves[0] < 1.0:
                end_gradient = (self.curves[1] - 1.0) / (self.curves[0] - 1.0)
            return 1.0 + end_gradient * (_time - 1.0)

        while start < end:
            mid = (start + end) / 2
            x_est = self.calculate(self.curves[0], self.curves[2], mid)
            if abs(_time - x_est) < 0.00001:
                return self.calculate(self.curves[1], self.curves[3], mid)
            if x_est < _time:
                start = mid
            else:
                end = mid
        return self.calculate(self.curves[1], self.curves[3], mid)

    @staticmethod
    def calculate(a, b, m):
        return 3.0 * a * (1 - m) * (1 - m) * m + 3.0 * b * (1 - m) * m * m + m * m * m


class TransactionGenerator:
    DEFAULT_KEYWORD = "obfiowerehiring"
    ADDITIONAL_RANDOM_NUMBER = 3
    DEFAULT_ROW_INDEX = None
    DEFAULT_KEY_BYTES_INDICES = None

    def __init__(self, home_page_html: Union[bs4.BeautifulSoup, httpx.Response]):
        self.home_page_html = self.validate_response(home_page_html)
        self.DEFAULT_ROW_INDEX, self.DEFAULT_KEY_BYTES_INDICES = self.get_indices(self.home_page_html)
        self.key = self.get_key(response=self.home_page_html)
        self.key_bytes = self.get_key_bytes(key=self.key)
        self.animation_key = self.get_animation_key(key_bytes=self.key_bytes, response=self.home_page_html)

    def _normalize_script_src(self, src: str) -> str:
        if src.startswith("//"):
            return f"https:{src}"
        if src.startswith("/"):
            return f"https://x.com{src}"
        return src

    @staticmethod
    def _ondemand_urls_from_webpack(html: str) -> List[str]:
        chunk_match = ON_DEMAND_CHUNK_REGEX.search(html)
        if not chunk_match:
            return []

        chunk_id = chunk_match.group(1)
        hash_pattern = re.compile(
            rf"""[,{{]{re.escape(chunk_id)}:["']([0-9a-fA-F]+)["']""",
        )
        hash_match = hash_pattern.search(html)
        if not hash_match:
            return []

        hash_value = hash_match.group(1)
        return [
            f"https://abs.twimg.com/responsive-web/client-web/ondemand.s.{hash_value}a.js",
            f"https://abs.twimg.com/responsive-web/client-web/ondemand.s.{hash_value}.js",
        ]

    def get_indices(self, home_page_html=None):
        response = self.validate_response(home_page_html) or self.home_page_html
        html = str(response)

        candidate_urls = []
        asset_urls = []

        # Webpack chunk map: resolve ondemand.s hash via chunk id (current X layout)
        candidate_urls.extend(self._ondemand_urls_from_webpack(html))

        # Preferred: direct ondemand URLs already present in home HTML
        for m in ONDEMAND_DIRECT_PATH_REGEX.finditer(html):
            candidate_urls.append(f"https://abs.twimg.com{m.group('path')}")

        for m in ONDEMAND_REL_PATH_REGEX.finditer(html):
            candidate_urls.append(f"https://abs.twimg.com{m.group('path')}")

        # Legacy fallback (older payload style)
        hash_match = ON_DEMAND_HASH_REGEX.search(html)
        if hash_match:
            hash_value = hash_match.group(1)
            candidate_urls.append(f"https://abs.twimg.com/responsive-web/client-web/ondemand.s.{hash_value}.js")
            candidate_urls.append(f"https://abs.twimg.com/responsive-web/client-web/ondemand.s.{hash_value}a.js")

        # Collect script/preload assets from home HTML for fallback parsing. The x-web asset lists
        # first: on the current layout the indices are in one of them, and the list below is capped.
        for m in XWEB_ASSET_LIST_REGEX.finditer(html):
            for name in XWEB_ASSET_NAME_REGEX.findall(m.group("names")):
                asset_urls.append(f"{m.group('base')}{name}{m.group('ext')}")
        for m in SCRIPT_SRC_REGEX.finditer(html):
            src = self._normalize_script_src(m.group("src"))
            asset_urls.append(src)
        for m in PRELOAD_SCRIPT_HREF_REGEX.finditer(html):
            href = self._normalize_script_src(m.group("href"))
            asset_urls.append(href)
        for m in EMBEDDED_JS_URL_REGEX.finditer(html):
            asset_urls.append(m.group(0))

        # De-dup preserving order
        seen = set()
        candidate_urls = [url for url in candidate_urls if not (url in seen or seen.add(url))]
        seen_assets = set()
        asset_urls = [url for url in asset_urls if not (url in seen_assets or seen_assets.add(url))]

        def parse_indices(js_text: str):
            vals = [int(m.group(1)) for m in INDICES_REGEX.finditer(js_text)]
            if len(vals) < 2:
                vals = [int(m.group(1)) for m in INDICES_FALLBACK_REGEX.finditer(js_text)]
            return vals if len(vals) >= 2 else None

        # A) Try ondemand candidates first
        for url in candidate_urls:
            try:
                r = httpx.get(url, timeout=15)
                if r.status_code == 200 and r.text:
                    vals = parse_indices(r.text)
                    if vals:
                        return vals[0], vals[1:]
            except Exception:
                continue

        # B) x-web module graph (the current layout): follow the entry scripts' static imports; a bundle that sets the
        # transaction-id header loads the module holding the indices with `import(…).then(e=>e.default())`.
        # The scripts the page itself names (its entry script) go FIRST: a logged-in page also carries the older
        # asset-name lists, dozens of URLs, and they used up the whole fetch budget before the entry was read.
        embedded = [m.group(0) for m in EMBEDDED_JS_URL_REGEX.finditer(html)]
        # The entry script's name carries the site build's hash, so the indices found for it hold for every
        # session until X ships a new build: later sessions skip ~3 MB of script downloads.
        build = tuple(embedded)
        if build and build in _INDICES_BY_BUILD:
            vals = _INDICES_BY_BUILD[build]
            return vals[0], vals[1:]
        ordered = list(dict.fromkeys(embedded + asset_urls))
        vals = self._indices_from_module_graph(ordered, parse_indices)
        if vals:
            if build:
                if len(_INDICES_BY_BUILD) >= 8:
                    _INDICES_BY_BUILD.clear()
                _INDICES_BY_BUILD[build] = vals
            return vals[0], vals[1:]

        # C) Older layouts: parse indices directly from the first asset bundles the page lists
        for url in asset_urls[:20]:
            try:
                r = httpx.get(url, timeout=12)
                if r.status_code != 200 or not r.text:
                    continue

                vals = parse_indices(r.text)
                if vals:
                    return vals[0], vals[1:]

                # If bundle references ondemand path, fetch that too
                js_match = ONDEMAND_IN_JS_REGEX.search(r.text)
                if js_match:
                    ondemand_url = f"https://abs.twimg.com{js_match.group('path')}"
                    r2 = httpx.get(ondemand_url, timeout=12)
                    if r2.status_code == 200 and r2.text:
                        vals2 = parse_indices(r2.text)
                        if vals2:
                            return vals2[0], vals2[1:]
            except Exception:
                continue

        raise Exception("Couldn't get animation key indices")

    @staticmethod
    def _indices_from_module_graph(entry_urls: List[str], parse_indices):
        """The key indices from the module the page's scripts import dynamically, or None. Walks the static
        imports from `entry_urls` (each script's imports before the next start URL), at most
        MAX_IMPORTED_BUNDLES files; each bundle that mentions the transaction-id header has its
        default-export dynamic imports fetched and parsed."""
        # `queued` only stops a URL entering the queue twice. `read` holds what was really fetched: the module
        # is often ALSO named in the page's start list (a logged-in page lists it), and treating that as
        # "already handled" skipped it at the one moment its import was found.
        queue, queued, read = list(entry_urls), set(entry_urls), set()
        fetched = 0
        while queue and fetched < MAX_IMPORTED_BUNDLES:
            url = queue.pop(0)
            if url in read:
                continue
            read.add(url)
            try:
                r = httpx.get(url, timeout=15)
            except Exception:
                continue
            fetched += 1
            if r.status_code != 200 or not r.text:
                continue
            js = r.text
            if TRANSACTION_HEADER in js:
                for m in JS_DEFAULT_DYNAMIC_IMPORT_REGEX.finditer(js):
                    module_url = urljoin(url, m.group("path"))
                    if module_url in read:
                        continue
                    read.add(module_url)
                    try:
                        r2 = httpx.get(module_url, timeout=15)
                    except Exception:
                        continue
                    if r2.status_code == 200 and r2.text:
                        vals = parse_indices(r2.text)
                        if vals:
                            return vals
            # A script's own imports are read BEFORE the rest of the start list: the entry script's bundles hold
            # the module, and the start list can be long (see the caller).
            imports = []
            for m in JS_STATIC_IMPORT_REGEX.finditer(js):
                nxt = urljoin(url, m.group("path"))
                if nxt not in queued:
                    queued.add(nxt)
                    imports.append(nxt)
            queue[0:0] = imports
        return None

    def validate_response(self, response: Union[bs4.BeautifulSoup, httpx.Response]):
        if not isinstance(response, (bs4.BeautifulSoup, httpx.Response)):
            raise Exception("Unable to get Twitter Home Page")
        return response if isinstance(response, bs4.BeautifulSoup) else bs4.BeautifulSoup(response.content, "lxml")

    def get_key(self, response=None):
        response = self.validate_response(response) or self.home_page_html
        element = response.select_one("[name='twitter-site-verification']")
        if not element:
            raise Exception("Couldn't get twitter site verification code")
        return element.get("content")

    def get_key_bytes(self, key: str):
        return list(base64.b64decode(bytes(key, "utf-8")))

    def get_frames(self, response=None):
        response = self.validate_response(response) or self.home_page_html
        # Only the numbered frames (loading-x-anim-0 … -3). Since the x-web build (~2026-12-09) the
        # page also has `loading-x-anim-css` (a <style>) and `loading-x-anim-svgs` (their wrapper),
        # which the bare prefix matched too: `frames[n % 4]` then picked one of those half the time.
        return [
            frame
            for frame in response.select("[id^='loading-x-anim-']")
            if FRAME_ID_REGEX.fullmatch(frame.get("id") or "")
        ]

    def get_2d_array(self, key_bytes: List[Union[float, int]], response, frames: bs4.ResultSet = None):
        if not frames:
            frames = self.get_frames(response)
        return [
            [int(x) for x in re.sub(r"[^\d]+", " ", item).strip().split()]
            for item in list(list(frames[key_bytes[5] % 4].children)[0].children)[1].get("d")[9:].split("C")
        ]

    def solve(self, value, min_val, max_val, rounding: bool):
        result = value * (max_val - min_val) / 255 + min_val
        return math.floor(result) if rounding else round(result, 2)

    def animate(self, frames, target_time):
        from_color = [float(item) for item in [*frames[:3], 1]]
        to_color = [float(item) for item in [*frames[3:6], 1]]
        from_rotation = [0.0]
        to_rotation = [self.solve(float(frames[6]), 60.0, 360.0, True)]
        frames = frames[7:]
        curves = [self.solve(float(item), is_odd(counter), 1.0, False) for counter, item in enumerate(frames)]
        cubic = Cubic(curves)
        val = cubic.get_value(target_time)
        color = interpolate(from_color, to_color, val)
        color = [value if value > 0 else 0 for value in color]
        rotation = interpolate(from_rotation, to_rotation, val)
        matrix = convert_rotation_to_matrix(rotation[0])
        str_arr = [format(round(value), "x") for value in color[:-1]]
        for value in matrix:
            rounded = round(value, 2)
            if rounded < 0:
                rounded = -rounded
            hex_value = float_to_hex(rounded)
            str_arr.append(f"0{hex_value}".lower() if hex_value.startswith(".") else hex_value if hex_value else "0")
        str_arr.extend(["0", "0"])
        animation_key = re.sub(r"[.-]", "", "".join(str_arr))
        return animation_key

    def get_animation_key(self, key_bytes, response):
        total_time = 4096
        row_index = key_bytes[self.DEFAULT_ROW_INDEX] % 16
        frame_time = reduce(
            lambda num1, num2: num1 * num2, [key_bytes[index] % 16 for index in self.DEFAULT_KEY_BYTES_INDICES]
        )
        arr = self.get_2d_array(key_bytes, response)
        frame_row = arr[row_index]

        target_time = float(frame_time) / total_time
        animation_key = self.animate(frame_row, target_time)
        return animation_key

    def generate_transaction_id(
        self, method: str, path: str, response=None, key=None, animation_key=None, time_now=None
    ):
        try:
            time_now = time_now or math.floor((time.time() * 1000 - 1682924400 * 1000) / 1000)
            time_now_bytes = [(time_now >> (i * 8)) & 0xFF for i in range(4)]
            key = key or self.key or self.get_key(response)
            key_bytes = self.get_key_bytes(key)
            animation_key = animation_key or self.animation_key or self.get_animation_key(key_bytes, response)
            hash_val = hashlib.sha256(
                f"{method}!{path}!{time_now}{self.DEFAULT_KEYWORD}{animation_key}".encode()
            ).digest()
            hash_bytes = list(hash_val)
            random_num = random.randint(0, 255)
            bytes_arr = [*key_bytes, *time_now_bytes, *hash_bytes[:16], self.ADDITIONAL_RANDOM_NUMBER]
            out = bytearray([random_num, *[item ^ random_num for item in bytes_arr]])
            return base64_encode(out).strip("=")
        except Exception as error:
            raise Exception(f"Couldn't generate transaction ID.\n{error}")


if __name__ == "__main__":
    pass
