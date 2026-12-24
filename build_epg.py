#!/usr/bin/env python3
"""Build a merged XMLTV guide for a Strong 8K (Xtream-style) playlist.

Credentials come from STRONG8K_SERVER, STRONG8K_USERNAME, and STRONG8K_PASSWORD.
They are masked in GitHub Actions logs and never written to the guide, the
coverage summary, or log lines.
"""
import argparse
import collections
import datetime as dt
import gzip
import io
import json
import os
import re
import socket
import sys
import tempfile
import urllib.error
import urllib.parse as up
import urllib.request as ur
import xml.parsers.expat
import xml.sax.saxutils as sax

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}
PLAYER_UAS = (
    UA,
    {"User-Agent": "TiviMate/5.1.0 (Linux; Android 12)"},
)
FREE_SOURCES = [
    "https://epgshare01.online/epgshare01/epg_ripper_ALL_SOURCES1.xml.gz",
]
# Playlist ids whose provider listings are wrong: publish this epgshare01 channel's
# programmes under the playlist id instead. TiviMate uses them only if this
# source outranks the provider guide, or the channel is assigned manually.
OVERRIDE_FREE = {"WKMGDT2.us": "Dabl.Network.LLC.us2"}
HERE = os.path.dirname(os.path.abspath(__file__))
MAX_GZIP = 40 * 1024 * 1024
HARD_GZIP = 90 * 1024 * 1024
PLAYLIST_PORTS = (8080, 80, 25461, 8000, 25462)

# Quality / technical tokens dropped before matching.
TECH = {
    "hd", "fhd", "uhd", "sd", "4k", "8k", "hevc", "h265", "h264", "hdr",
    "720p", "1080p", "2160p", "4320p", "x264", "x265", "hq", "lq",
    "60fps", "50fps", "raw", "backup", "dt", "mpeg", "avc",
}
# Dropped only for a secondary key so "HBO East" still matches "HBO".
REGION = {"east", "west", "pacific", "atlantic", "central", "mountain", "hawaii", "midwest", "alternate", "alt"}
TRAIL = {"channel", "network", "television", "tv"}
LOOSE_STOP = {
    "news", "sport", "sports", "movie", "movies", "music", "plus", "max",
    "extra", "premium", "live", "east", "west", "pacific", "channel",
    "network", "television", "tv", "the", "and", "box", "one", "two",
    "gold", "hit", "hits", "action", "family", "comedy", "drama", "kids", "adult",
}
NUMWORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
}
# Both sides are rewritten to the same form.
ALIASES = {
    "bbcone": "bbc1", "bbctwo": "bbc2", "bbcthree": "bbc3", "bbcfour": "bbc4",
    "natgeo": "nationalgeographic", "ngc": "nationalgeographic",
    "natgeowild": "nationalgeographicwild", "ngwild": "nationalgeographicwild",
    "id": "investigationdiscovery",
    "e": "eentertainment",
    "c4": "channel4",
    "itv": "itv1",
    "homeandgarden": "hgtv", "homeandgardentelevision": "hgtv",
}
# On-screen names that mean a specific New York station. Applied only when the
# name does not already contain a different call sign (so "ABC 7 (WLS)" stays WLS).
STATION_ALIASES = {
    "fox5": "wnyw",
    "abc7": "wabc",
    "msnow": "msnbc",
    "sportsnetnewyork": "sny",
    "snysportsnetnewyork": "sny",
}
NOT_CALLS = {
    "kids", "west", "will", "with", "word", "keep", "know", "kick", "king",
    "walk", "want", "week", "well", "wide", "wild", "wind", "wine", "wing",
    "wise", "wolf", "wood", "work", "kiss", "knee", "knew", "kill", "kind",
}
ID_SUFFIX = re.compile(r"\.(?:[a-z]{2}_locals\d+|[a-z]{2}\d?|plex)$", re.I)
PREFIX = re.compile(
    r"^(?:usa|uk|us|gb|ca|au|nz|ie|de|fr|es|it|pt|nl|br|mx|in|ar|ae|za|tr|pl|se|no|dk|be|tv)\s*[-|:]\s*",
    re.I,
)
VOD_GROUP = re.compile(r"\b(vod|movies?|series|film|films|serie|tv ?shows?|cinema|replay|catch.?up)\b", re.I)
CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

_EXACT = []    # case-sensitive secret strings, longest first
_FOLDED = []   # host-like strings matched case-insensitively
_FOLD_RES = []


class FetchError(Exception):
    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


def log(*parts):
    print(*parts, file=sys.stderr, flush=True)


def emit_masks():
    """Register credential variants with the Actions log masker.

    Writes only to the real stdout, before the scrubber is installed, so the
    runner sees the value. Nothing else is printed.
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    seen = []
    for value in _mask_values():
        if value not in seen:
            seen.append(value)
    out = sys.__stdout__
    for value in sorted(seen, key=len, reverse=True):
        if "\n" in value or "\r" in value or "::" in value:
            continue
        if len(value) < 4:
            continue
        out.write(f"::add-mask::{value}\n")
    out.flush()


def _account():
    server = os.environ.get("STRONG8K_SERVER", "") or ""
    user = os.environ.get("STRONG8K_USERNAME", "") or ""
    pw = os.environ.get("STRONG8K_PASSWORD", "") or ""
    return server.strip(), user.strip(), pw.strip()


def _mask_values():
    """Every variant worth hiding in an Actions log, including short secrets."""
    server, user, pw = _account()
    values = []

    def add(v):
        if v and v not in values:
            values.append(v)

    for raw in (server, user, pw):
        if not raw:
            continue
        add(raw)
        add(raw.rstrip("/"))
        add(up.quote(raw, safe=""))
        add(up.quote_plus(raw))
    _scheme, host, port = _split_server(server)
    if host:
        netloc = f"{host}:{port}" if port else host
        add(host)
        add(netloc)
        add(f"http://{netloc}")
        add(f"https://{netloc}")
    if user and pw:
        add(f"username={user}")
        add(f"password={pw}")
        add(f"/{user}/{pw}")
    return values


def _distinctive(value):
    """True when a raw secret is safe to search for inside ordinary guide text.

    Short alphabetic secrets are common words (channel names, descriptions).
    Those are still removed from URLs via the username=/password= patterns.
    """
    if len(value) >= 12:
        return True
    return any(not ch.isalpha() for ch in value)


def _scan_needles():
    """Return (exact, folded) strings that must not appear in published files."""
    server, user, pw = _account()
    exact, folded = [], []

    def add(bucket, v):
        if v and len(v) >= 4 and v not in exact and v not in folded:
            bucket.append(v)

    if user and _distinctive(user):
        add(exact, user)
        add(exact, up.quote(user, safe=""))
    if pw and _distinctive(pw):
        add(exact, pw)
        add(exact, up.quote(pw, safe=""))
        add(exact, up.quote_plus(pw))
    if user and pw:
        add(exact, f"username={user}")
        add(exact, f"password={pw}")
        add(exact, f"username={up.quote(user, safe='')}")
        add(exact, f"password={up.quote(pw, safe='')}")
        add(exact, f"/{user}/{pw}")
        add(exact, f"/{up.quote(user, safe='')}/{up.quote(pw, safe='')}")
    _scheme, host, port = _split_server(server)
    if host and len(host) >= 4 and ("." in host or host.replace(".", "").isdigit()):
        netloc = f"{host}:{port}" if port else host
        add(folded, host)
        add(folded, netloc)
        add(folded, f"http://{netloc}")
        add(folded, f"https://{netloc}")
        if server:
            add(folded, server)
            add(folded, server.rstrip("/"))
    exact.sort(key=len, reverse=True)
    folded.sort(key=len, reverse=True)
    return exact, folded


def install_scrubber():
    """Replace stdout/stderr so later log lines cannot contain credentials."""
    global _EXACT, _FOLDED, _FOLD_RES
    _EXACT, _FOLDED = _scan_needles()
    _FOLD_RES = [re.compile(re.escape(n), re.I) for n in _FOLDED]
    if not isinstance(sys.stdout, _ScrubIO):
        sys.stdout = _ScrubIO(sys.__stdout__)
    if not isinstance(sys.stderr, _ScrubIO):
        sys.stderr = _ScrubIO(sys.__stderr__)


class _ScrubIO(io.TextIOBase):
    def __init__(self, underlying):
        self._u = underlying

    def write(self, s):
        if not isinstance(s, str):
            s = str(s)
        return self._u.write(scrub(s))

    def flush(self):
        self._u.flush()

    def isatty(self):
        return False


def scrub(s):
    if not s:
        return s
    for n in _EXACT:
        if n in s:
            s = s.replace(n, "***")
    for rx in _FOLD_RES:
        s = rx.sub("***", s)
    return s


def text_has_secret(text):
    if any(n in text for n in _EXACT):
        return True
    low = text.lower()
    return any(n.lower() in low for n in _FOLDED)


def file_has_secret(path):
    exact = [n.encode("utf-8", "ignore") for n in _EXACT]
    folded = [n.encode("utf-8", "ignore").lower() for n in _FOLDED]
    if not exact and not folded:
        return False
    keep = max(len(n) for n in exact + folded) - 1
    opener = gzip.open if path.endswith(".gz") else open
    overlap = b""
    with opener(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            data = overlap + chunk
            if any(n and n in data for n in exact):
                return True
            if folded:
                low = data.lower()
                if any(n and n in low for n in folded):
                    return True
            overlap = data[-keep:] if keep > 0 else b""
    return False


def _split_server(server):
    raw = (server or "").strip()
    if not raw:
        return "http", "", None
    if "://" not in raw:
        raw = "http://" + raw
    u = up.urlparse(raw)
    # Plain HTTP only: ignore an https scheme on the secret and use http.
    host = u.hostname or ""
    return "http", host, u.port


def candidate_targets(server, user, pw):
    """Return (base, url) playlist candidates. URLs contain credentials; never log them."""
    scheme, host, port = _split_server(server)
    if not host or not user or not pw:
        return []
    if ":" in host and not host.startswith("["):
        host_fmt = f"[{host}]"
    else:
        host_fmt = host
    if port:
        bases = [f"{scheme}://{host_fmt}:{port}"]
    else:
        bases = [f"{scheme}://{host_fmt}"]
        bases += [f"{scheme}://{host_fmt}:{p}" for p in PLAYLIST_PORTS]
    uq, pq = up.quote(user, safe=""), up.quote(pw, safe="")
    q = f"username={uq}&password={pq}"
    out = []
    for b in bases:
        out.append((b, f"{b}/get.php?{q}&type=m3u_plus&output=ts"))
        out.append((b, f"{b}/get.php?{q}&type=m3u_plus"))
        out.append((b, f"{b}/playlist/{uq}/{pq}/m3u_plus"))
    return out


def _base_from_parts(scheme, host, port):
    if not scheme or not host:
        return ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port else host
    return f"{scheme}://{netloc}"


def prefer_ipv4():
    """Skip IPv6. A hanging AAAA lookup otherwise doubles every failed connect."""
    if getattr(socket, "_epg_ipv4", False):
        return
    orig = socket.getaddrinfo

    def wrapped(host, port, family=0, typ=0, proto=0, flags=0):
        if family == socket.AF_UNSPEC:
            family = socket.AF_INET
        return orig(host, port, family, typ, proto, flags)

    socket.getaddrinfo = wrapped
    socket._epg_ipv4 = True


def _unlink(path):
    try:
        os.remove(path)
    except OSError:
        pass


def fetch(url, dest, timeout, limit, headers=None):
    prefer_ipv4()
    req = ur.Request(url, headers=headers or UA)
    try:
        resp = ur.urlopen(req, timeout=timeout)
    except ur.HTTPError as e:
        raise FetchError(f"http-{e.code}") from None
    except TimeoutError:
        raise FetchError("timeout") from None
    except ur.URLError as e:
        if isinstance(getattr(e, "reason", None), TimeoutError):
            raise FetchError("timeout") from None
        raise FetchError("network") from None
    except OSError:
        raise FetchError("network") from None
    try:
        total = 0
        try:
            with open(dest, "wb") as f:
                while True:
                    buf = resp.read(1 << 20)
                    if not buf:
                        break
                    total += len(buf)
                    if total > limit:
                        raise FetchError("too-large")
                    f.write(buf)
        except FetchError:
            _unlink(dest)
            raise
        except Exception:
            _unlink(dest)
            raise FetchError("network") from None
        # Keep scheme://host[:port] only. netloc can be user:pass@host, so rebuild it.
        p = up.urlparse(resp.geturl())
        base = _base_from_parts(p.scheme, p.hostname or "", p.port)
        del p
        return base
    finally:
        resp.close()


def _cred_query(user, pw):
    return f"username={up.quote(user, safe='')}&password={up.quote(pw, safe='')}"


def _read_json(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return json.load(f)


def _as_list(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("streams", "data", "categories"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def api_is_authorized(path):
    """True when player_api.php accepted the account. Never logs the body."""
    try:
        data = _read_json(path)
    except (OSError, json.JSONDecodeError, UnicodeError):
        return False
    if not isinstance(data, dict):
        return False
    info = data.get("user_info")
    if not isinstance(info, dict):
        return False
    auth = info.get("auth")
    status = str(info.get("status") or "").strip().lower()
    if auth in (0, "0", False) or status in {"disabled", "banned", "expired"}:
        return False
    return auth in (1, "1", True) or status == "active"


def channels_from_api(categories, streams):
    """Live channels from Xtream player_api JSON. Drops icons and stream URLs."""
    groups = {}
    for cat in _as_list(categories):
        if not isinstance(cat, dict):
            continue
        cid = str(cat.get("category_id", "")).strip()
        name = str(cat.get("category_name") or "").strip()
        if cid and name:
            groups[cid] = name
    out = []
    for row in _as_list(streams):
        if not isinstance(row, dict):
            continue
        kind = str(row.get("stream_type") or "live").strip().lower()
        if kind and kind != "live":
            continue
        name = str(row.get("name") or "").strip()
        tvg = str(row.get("epg_channel_id") or "").strip()
        if tvg.lower() in {"0", "none", "null"}:
            tvg = ""
        if not name and not tvg:
            continue
        out.append({
            "tvg_id": tvg,
            "tvg_name": name,
            "group": groups.get(str(row.get("category_id", "")).strip(), ""),
            "name": name,
        })
    return out


def _api_get(base, query, dest, headers, timeout, limit):
    # The URL embeds credentials. Callers must not log it.
    return fetch(f"{base}/player_api.php?{query}", dest, timeout, limit, headers=headers)


def load_live_catalog(work):
    """Return (provider_base, live channels) from player_api.php or an M3U playlist.

    Strong-style panels often refuse get.php with HTTP 884 and still answer
    player_api.php, which is how TiviMate itself loads the lineup.
    """
    server = os.environ.get("STRONG8K_SERVER", "")
    user = os.environ.get("STRONG8K_USERNAME", "")
    pw = os.environ.get("STRONG8K_PASSWORD", "")
    cands = candidate_targets(server, user, pw)
    if not cands:
        raise SystemExit("missing STRONG8K_SERVER, STRONG8K_USERNAME, or STRONG8K_PASSWORD")
    bases = []
    for base, _url in cands:
        if base not in bases:
            bases.append(base)
    query = _cred_query(user, pw)
    failures = []
    for i, base in enumerate(bases):
        authed_headers = None
        unreachable = False
        for headers in PLAYER_UAS:
            dest = os.path.join(work, "api-auth.json")
            try:
                _api_get(base, query, dest, headers, timeout=20, limit=4 << 20)
            except FetchError as e:
                failures.append(f"api:{e.kind}")
                log(f"player api base {i}: {e.kind}")
                _unlink(dest)
                # HTTP 884 is the panel refusing this client. One other user agent is worth trying.
                if e.kind == "http-884":
                    continue
                if e.kind in {"network", "timeout"}:
                    unreachable = True
                break
            if api_is_authorized(dest):
                authed_headers = headers
                _unlink(dest)
                break
            failures.append("api:rejected")
            log(f"player api base {i}: rejected")
            _unlink(dest)
            break
        if unreachable and authed_headers is None:
            continue
        if authed_headers is not None:
            channels = []
            try:
                cat_path = os.path.join(work, "api-cats.json")
                stream_path = os.path.join(work, "api-live.json")
                _api_get(base, query + "&action=get_live_categories", cat_path, authed_headers, 120, 20 << 20)
                _api_get(base, query + "&action=get_live_streams", stream_path, authed_headers, 300, 120 << 20)
                channels = channels_from_api(_read_json(cat_path), _read_json(stream_path))
            except (FetchError, OSError, json.JSONDecodeError, UnicodeError) as e:
                kind = e.kind if isinstance(e, FetchError) else "unreadable"
                failures.append(f"api:{kind}")
                log(f"player api base {i}: {kind}")
            finally:
                _unlink(os.path.join(work, "api-cats.json"))
                _unlink(os.path.join(work, "api-live.json"))
                _unlink(os.path.join(work, "api-auth.json"))
            if channels:
                log(f"live lineup loaded from player api base {i} ({len(channels)} channels)")
                return base, channels
            failures.append("api:empty")
            log(f"player api base {i}: empty")
        # get.php is often locked (HTTP 884). Try it only after the API misses.
        m3u_path = os.path.join(work, "playlist.m3u")
        for url in [u for b, u in cands if b == base][:1]:
            try:
                got = fetch(url, m3u_path, timeout=60, limit=80 << 20, headers=PLAYER_UAS[0])
            except FetchError as e:
                failures.append(f"m3u:{e.kind}")
                log(f"playlist base {i}: {e.kind}")
                _unlink(m3u_path)
                break
            if _looks_like_m3u(m3u_path):
                log(f"playlist fetched from base {i}")
                live = live_channels(parse_m3u(m3u_path))
                _unlink(m3u_path)
                if live:
                    return got or base, live
            failures.append("m3u:not-m3u")
            log(f"playlist base {i}: not-m3u")
            _unlink(m3u_path)
    counts = collections.Counter(failures)
    summary = ", ".join(f"{k} x{v}" for k, v in sorted(counts.items()))
    raise SystemExit(f"no playlist candidate worked ({summary})")


def _looks_like_m3u(path):
    with open(path, "rb") as f:
        head = f.read(4096)
    if head.startswith(b"\x1f\x8b"):
        try:
            with gzip.open(path, "rb") as f:
                head = f.read(4096)
        except OSError:
            return False
    return b"#EXTM3U" in head or b"#EXTINF" in head


ATTR = re.compile(r'([\w-]+)="([^"]*)"')


def _unescape_m3u(s):
    return (s.replace("&amp;", "&").replace("&quot;", '"')
             .replace("&apos;", "'").replace("&lt;", "<").replace("&gt;", ">"))


def parse_m3u(path):
    chans, cur = [], None
    opener = gzip.open if _is_gz(path) else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line.startswith("#EXTINF"):
                head, _, name = line.partition(",")
                a = dict(ATTR.findall(head))
                cur = {
                    "tvg_id": _unescape_m3u(a.get("tvg-id", "")).strip(),
                    "tvg_name": _unescape_m3u(a.get("tvg-name", "")).strip(),
                    "group": _unescape_m3u(a.get("group-title", "")).strip(),
                    "name": _unescape_m3u(name).strip(),
                }
            elif line and not line.startswith("#") and cur is not None:
                cur["url"] = line
                chans.append(cur)
                cur = None
    return chans


def _is_gz(path):
    with open(path, "rb") as f:
        return f.read(2) == b"\x1f\x8b"


def is_live(url, group):
    path = up.urlparse(url or "").path.lower()
    if re.search(r"/(movie|series)/", path):
        return False
    if re.search(r"\.(mp4|mkv|avi|mov|wmv)$", path):
        return False
    if "/live/" in path:
        return True
    if VOD_GROUP.search(group or ""):
        return False
    return True


def live_channels(chans):
    out = []
    for c in chans:
        if not is_live(c.get("url", ""), c.get("group", "")):
            continue
        out.append({
            "tvg_id": c.get("tvg_id", ""),
            "tvg_name": c.get("tvg_name", ""),
            "group": c.get("group", ""),
            "name": c.get("name", ""),
        })
    return out


def tokenize(text, *, id_mode=False):
    s = (text or "").strip().lower()
    if not s:
        return []
    if id_mode:
        s = ID_SUFFIX.sub("", s)
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"\[[^\]]*\]", " ", s)
    for _ in range(2):
        n = PREFIX.sub("", s)
        if n == s:
            break
        s = n
    s = re.sub(r"^\d{2,5}\s*[-.:|]\s*", "", s)
    s = re.sub(r"^\d{3,5}\s+", "", s)
    s = s.replace("&", " and ").replace("+", " plus ")
    parts = [p for p in re.split(r"[^a-z0-9]+", s) if p]
    out = []
    for p in parts:
        p = NUMWORDS.get(p, p)
        if p in TECH:
            continue
        out.append(p)
    return out


def name_keys(text, *, id_mode=False):
    tokens = tokenize(text, id_mode=id_mode)
    if not tokens:
        return []
    cands = [(1, "".join(tokens))]
    if len(tokens) >= 3 and tokens[-2] == "music" and tokens[-1] == "television":
        cands.append((2, "".join(tokens[:-2])))
    trimmed = list(tokens)
    while trimmed and trimmed[-1] in TRAIL:
        trimmed.pop()
    if trimmed and "".join(trimmed) != cands[0][1]:
        cands.append((2, "".join(trimmed)))
    if any(p in REGION for p in tokens):
        core = [p for p in tokens if p not in REGION]
        if core:
            cands.append((3, "".join(core)))
            core2 = list(core)
            while core2 and core2[-1] in TRAIL:
                core2.pop()
            if core2:
                cands.append((3, "".join(core2)))
    if len(tokens) >= 3 and tokens[0] == "bbc" and tokens[1] in {"1", "2", "3", "4"}:
        cands.append((4, f"bbc{tokens[1]}"))
    out, seen = [], set()
    for pri, key in cands:
        key = ALIASES.get(key, key)
        if not key or key.isdigit():
            continue
        minlen = 2 if pri == 1 else 3
        if len(key) < minlen:
            continue
        if pri >= 2 and key in LOOSE_STOP:
            continue
        if key in seen:
            continue
        seen.add(key)
        out.append((pri, key))
    return out


def station_keys(text):
    """Call sign or normalized station name used to share listings across copies.

    Any standalone US call sign (W/K plus 2 or 3 letters) is the station, even
    inside a long playlist name: "TV: A3 NEW YORK 02 WCBS CBS" -> wcbs.
    "ABC7 NEW YORK" and "FOX 5 NEW YORK" map to WABC and WNYW. A different
    call sign wins, so "ABC7 (WLS)" and "WLS ABC7 CHICAGO" stay WLS.
    """
    raw = text or ""
    signs, seen = [], set()

    def add(sig):
        sig = (sig or "").lower()
        if re.fullmatch(r"[kw][a-z]{2,3}", sig) and sig not in NOT_CALLS and sig not in seen:
            seen.add(sig)
            signs.append(sig)

    for m in re.finditer(r"(?<![A-Za-z])([KWkw][A-Za-z]{2,3})(?![A-Za-z])", raw):
        add(m.group(1))
    if signs:
        return signs
    low = raw.lower()
    nyc = re.search(r"new\s*york", low) is not None
    if nyc and re.search(r"fox\s*5(?!\d)", low):
        return ["wnyw"]
    if nyc and re.search(r"abc\s*7(?!\d)", low):
        return ["wabc"]
    if re.search(r"\bms\s*now\b", low) or re.search(r"\bsny\b", low):
        return ["msnbc" if re.search(r"\bms\s*now\b", low) else "sny"]
    if re.search(r"sports\s*net\s*new\s*york", low):
        return ["sny"]
    tokens = tokenize(raw, id_mode=True)
    if re.search(r"backup|ᵇᵏ", raw, re.I):
        while tokens and tokens[-1].isdigit():
            tokens.pop()
    if not tokens:
        return []
    key = STATION_ALIASES.get("".join(tokens), "".join(tokens))
    if len(key) < 2 or key.isdigit():
        return []
    return [key]


def playlist_keys(ch):
    keys = []
    tid = (ch.get("tvg_id") or "").strip()
    if tid:
        keys.append((0, tid.casefold()))
        keys.extend(name_keys(tid, id_mode=True))
    for text in (ch.get("tvg_name") or "", ch.get("name") or "", tid):
        if text:
            keys.extend(name_keys(text, id_mode=False))
            for key in station_keys(text):
                keys.append((1, key))
    best = {}
    for pri, key in keys:
        if key not in best or pri < best[key]:
            best[key] = pri
    return [(pri, key) for key, pri in best.items()]


def source_keys(src_id, display_names):
    keys = [(0, (src_id or "").casefold())]
    keys.extend(name_keys(src_id or "", id_mode=True))
    for name in display_names or []:
        keys.extend(name_keys(name, id_mode=False))
        for key in station_keys(name):
            keys.append((1, key))
    for key in station_keys(src_id or ""):
        keys.append((1, key))
    best = {}
    for pri, key in keys:
        if key and (key not in best or pri < best[key]):
            best[key] = pri
    return [(pri, key) for key, pri in best.items()]


def source_rank(src_id):
    s = (src_id or "").lower()
    score = len(s)
    us = s.endswith(".us") or ".us2" in s or ".us_" in s
    if us:
        if "east" in s:
            score -= 50
        if "pacific" in s or ".west." in s or s.endswith(".west.us2"):
            score += 80
    if ".uk" in s and ".lon." in s:
        score -= 40
    if "+1" in s or "plus1" in s or "alternate" in s:
        score += 100
    return score


def emit_id_for(ch):
    tid = (ch.get("tvg_id") or "").strip()
    if tid:
        return tid
    return (ch.get("tvg_name") or ch.get("name") or "").strip()


def display_for(ch):
    return (ch.get("tvg_name") or ch.get("name") or ch.get("tvg_id") or "").strip()


def _listing(eid, provider_24, provider_assigned, free_assigned):
    if eid in provider_24:
        return provider_assigned.get(eid, (None, False, 0))[0]
    free = free_assigned.get(eid)
    if free and free[0]:
        return free[0]
    prov = provider_assigned.get(eid)
    if prov and prov[0]:
        return prov[0]
    return None


def copy_shared_listings(live, provider_24, provider_assigned, free_assigned):
    """Give an uncovered copy the programmes of the same station.

    The published id is the playlist id TiviMate looks up (tvg-id, otherwise
    the channel name). A covered "WCBS.us" or "US: WNBC" therefore fills a
    Sling row named WCBS or WNBC.
    """
    available = {}
    for ch in live:
        eid = emit_id_for(ch)
        if not eid or eid in available:
            continue
        plist = _listing(eid, provider_24, provider_assigned, free_assigned)
        if plist:
            available[eid] = plist
    donors = {}

    blobs = {}

    def rank(eid, key):
        low = blobs.get(eid, "").lower()
        # Prefer the New York feed when several stations share a call sign.
        nyc = 0 if key in {"wcbs", "wnbc", "wnyw", "wabc"} and "new york" in low else 1
        flat = re.sub(r"[^a-z0-9]+", "", eid.lower())
        starts = 0 if flat.startswith(key) else 1
        return (nyc, starts, len(eid), -len(available[eid]))

    for ch in live:
        eid = emit_id_for(ch)
        if eid not in available:
            continue
        texts = (ch.get("tvg_id"), ch.get("tvg_name"), ch.get("name"))
        blobs[eid] = " ".join(t for t in texts if t)
        keys = []
        for text in texts:
            keys.extend(station_keys(text or ""))
        for key in keys:
            prev = donors.get(key)
            if prev is None or rank(eid, key) < rank(prev, key):
                donors[key] = eid
    copied = {}
    for ch in live:
        eid = emit_id_for(ch)
        if not eid or eid in available or eid in copied:
            continue
        donor = None
        for text in (ch.get("tvg_name"), ch.get("name"), ch.get("tvg_id")):
            for key in station_keys(text or ""):
                cand = donors.get(key)
                if cand and cand != eid:
                    donor = cand
                    break
            if donor:
                break
        if donor:
            copied[eid] = available[donor]
    return copied


_HINT = re.compile(
    r"^(?:(?P<us>usa|us)|(?P<uk>uk|gb)|(?P<ca>ca)|(?P<au>au)|(?P<nz>nz)|(?P<ie>ie)"
    r"|(?P<de>de)|(?P<fr>fr)|(?P<es>es)|(?P<it>it)|(?P<pt>pt)|(?P<br>br)|(?P<mx>mx)"
    r"|(?P<ar>ar)|(?P<ae>ae)|(?P<za>za)|(?P<tr>tr)|(?P<pl>pl)|(?P<se>se)|(?P<nl>nl)"
    r"|(?P<dk>dk))\b",
    re.I,
)
_HINT_LATE = re.compile(
    r"[|/\-]\s*(?P<cc>usa|us|uk|gb|ca|au|nz|ie|de|fr|es|it|pt|br|mx|ar|ae|za|tr|pl|se|nl|dk)\b",
    re.I,
)


def country_hint(ch):
    """Country code from a playlist group or name prefix, or '' if unknown."""
    for text in (ch.get("group") or "", ch.get("tvg_name") or "", ch.get("name") or ""):
        s = text.strip().lower()
        m = _HINT.match(s)
        if not m:
            m2 = _HINT_LATE.search(s)
            if not m2:
                continue
            cc = m2.group("cc").lower()
        else:
            cc = next(k for k, v in m.groupdict().items() if v)
        if cc in ("usa", "us"):
            return "us"
        if cc == "gb":
            return "uk"
        return cc
    return ""


def source_country(src_id):
    m = re.search(r"\.([a-z]{2})(?:\d|_locals\d+)?$", (src_id or "").lower())
    if not m:
        return ""
    cc = m.group(1)
    if cc == "gb":
        return "uk"
    return cc


def build_index(channels):
    """Map match key -> [(priority, emit_id)] for channels that have an emit id."""
    index = collections.defaultdict(list)
    emit_display = {}
    hints = {}
    for ch in channels:
        eid = emit_id_for(ch)
        if not eid:
            continue
        emit_display.setdefault(eid, display_for(ch) or eid)
        hints.setdefault(eid, country_hint(ch))
        for pri, key in playlist_keys(ch):
            index[key].append((pri, eid))
    return index, emit_display, hints


def match_channel(src_id, display_names, index, best, hints=None):
    """Update best[emit_id] = (score, rank, src_id) from one source channel."""
    hints = hints or {}
    rank = source_rank(src_id)
    src_cc = source_country(src_id)
    seen = {}
    for spri, key in source_keys(src_id, display_names):
        for ppri, eid in index.get(key, ()):
            penalty = 0
            # An exact id match is intentional. Otherwise prefer the playlist's country.
            if not (spri == 0 and ppri == 0):
                hint = hints.get(eid, "")
                if hint and src_cc and hint != src_cc:
                    penalty = 3
            score = spri + ppri + penalty
            prev = seen.get(eid)
            if prev is None or score < prev:
                seen[eid] = score
    for eid, score in seen.items():
        cand = (score, rank, src_id)
        cur = best.get(eid)
        if cur is None or cand < cur:
            best[eid] = cand


def ptime(s):
    if not s:
        return None
    m = re.match(r"(\d{14})\s*([+-]\d{4})?", s.strip())
    if not m:
        return None
    t = dt.datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    off = m.group(2) or "+0000"
    delta = dt.timedelta(hours=int(off[1:3]), minutes=int(off[3:5]))
    t = t - delta if off[0] == "+" else t + delta
    return t.replace(tzinfo=dt.timezone.utc)


def _el_text(el):
    return "".join(el[2]).strip()


def _kids(el, tag):
    return [c for c in el[3] if c[0] == tag]


def parse_xmltv(path, on_channel, on_programme):
    stack = []

    def start(name, attrs):
        stack.append([name, dict(attrs), [], []])

    def char(data):
        if stack:
            stack[-1][2].append(data)

    def end(name):
        el = stack.pop()
        parent_is_root = (not stack) or stack[-1][0] == "tv"
        if name in ("channel", "programme") and parent_is_root:
            if name == "channel":
                on_channel(el)
            else:
                on_programme(el)
        elif stack:
            stack[-1][3].append(el)

    parser = xml.parsers.expat.ParserCreate()
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = char
    opener = gzip.open if _is_gz(path) else open
    try:
        with opener(path, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    parser.Parse(b"", True)
                    break
                parser.Parse(chunk, False)
    except xml.parsers.expat.ExpatError as e:
        raise FetchError("unreadable-xml") from None
    except FetchError:
        raise
    except Exception:
        raise FetchError("unreadable-xml") from None


def _clean_text(s, limit=None):
    s = CTRL.sub("", s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = scrub(s)
    if limit is not None and len(s) > limit:
        cut = s[:limit]
        sp = cut.rfind(" ")
        s = (cut[:sp] if sp > limit * 0.6 else cut).rstrip()
    return s


def _lang(attrs):
    return attrs.get("xml:lang") or attrs.get("lang") or ""


def programme_tuple(el, now, end):
    attrs = el[1]
    start_raw = attrs.get("start", "").strip()
    stop_raw = attrs.get("stop", "").strip()
    start_dt = ptime(start_raw)
    stop_dt = ptime(stop_raw) if stop_raw else None
    if start_dt is None:
        return None
    if stop_dt is None:
        stop_dt = start_dt + dt.timedelta(minutes=30)
    if not (stop_dt > now and start_dt < end):
        return None
    titles = []
    for t in _kids(el, "title"):
        text = _clean_text(_el_text(t), 180)
        if text:
            titles.append((_lang(t[1]), text))
    if not titles:
        return None
    # Prefer an English title, otherwise the first.
    title = titles[0][1]
    for lang, text in titles:
        if lang.lower().startswith("en"):
            title = text
            break
    subs = _kids(el, "sub-title")
    subtitle = _clean_text(_el_text(subs[0]), 160) if subs else ""
    descs = _kids(el, "desc")
    desc = _clean_text(_el_text(descs[0]), 500) if descs else ""
    cats = []
    for c in _kids(el, "category"):
        text = _clean_text(_el_text(c), 40)
        if text and text not in cats:
            cats.append(text)
        if len(cats) == 3:
            break
    episode = ""
    ep_nodes = _kids(el, "episode-num")
    preferred = [e for e in ep_nodes if e[1].get("system") == "xmltv_ns"] or ep_nodes
    if preferred:
        episode = _clean_text(_el_text(preferred[0]), 40)
        episode_system = preferred[0][1].get("system") or ""
    else:
        episode_system = ""
    rating = ""
    rating_system = ""
    rats = _kids(el, "rating")
    if rats:
        vals = _kids(rats[0], "value")
        rating = _clean_text(_el_text(vals[0]) if vals else _el_text(rats[0]), 20)
        rating_system = _clean_text(rats[0][1].get("system", ""), 20)
    return (start_dt, stop_dt, start_raw, stop_raw, title, subtitle, desc, tuple(cats), episode, episode_system, rating, rating_system)


def collect_xmltv(path, index, now, end, hints=None, also_needed=None):
    """Return (src_id -> prog list, match best). Programmes kept only for matched ids.

    also_needed keeps programmes for pinned source ids even when the name
    matcher would not select them.
    """
    hints = hints or {}
    extra_needed = {src for src in (also_needed or ()) if src}
    summaries = []
    best = {}
    needed = set()
    progs = collections.defaultdict(list)
    frozen = {"done": False}

    def on_channel(el):
        if frozen["done"]:
            return
        cid = (el[1].get("id") or "").strip()
        if not cid:
            return
        names = []
        for d in _kids(el, "display-name"):
            text = _clean_text(_el_text(d), 120)
            if text and text not in names:
                names.append(text)
            if len(names) == 6:
                break
        summaries.append((cid, names))

    def on_programme(el):
        if not frozen["done"]:
            for cid, names in summaries:
                match_channel(cid, names, index, best, hints)
            needed.update(src for _score, _rank, src in best.values())
            needed.update(extra_needed)
            frozen["done"] = True
            summaries.clear()
        cid = (el[1].get("channel") or "").strip()
        if cid not in needed:
            return
        prog = programme_tuple(el, now, end)
        if prog is not None:
            progs[cid].append(prog)

    parse_xmltv(path, on_channel, on_programme)
    if not frozen["done"]:
        for cid, names in summaries:
            match_channel(cid, names, index, best, hints)
    return progs, best


def has24(plist, now, horizon):
    return any(p[0] < horizon and p[1] > now for p in plist)


def assign_programmes(best, progs, now):
    """emit_id -> (prog list, has_next_24h)."""
    horizon = now + dt.timedelta(hours=24)
    out = {}
    for eid, (_score, _rank, src) in best.items():
        plist = progs.get(src) or []
        if not plist:
            continue
        dedup = []
        seen = set()
        for p in sorted(plist, key=lambda x: x[0]):
            key = (p[2], p[4])
            if key in seen:
                continue
            seen.add(key)
            dedup.append(p)
        out[eid] = (dedup, has24(dedup, now, horizon), _score)
    return out


def esc(s):
    return sax.escape(scrub(s or ""), {'"': "&quot;"})


def write_guide(path, emit_display, chosen, desc_limit, day_span, now):
    """Write a small supplement: channels that have programmes, title and times only.

    desc_limit is accepted so older callers keep working. Descriptions, icons,
    categories, and episode numbers are omitted so a TV can load the file.
    """
    del desc_limit
    window_end = now + dt.timedelta(days=day_span)
    rows = []
    for i, plist in chosen.items():
        kept = [p for p in plist if p[0] < window_end]
        if kept:
            rows.append((i, kept))
    rows.sort(key=lambda item: ((emit_display.get(item[0]) or item[0]).casefold(), item[0]))
    n_prog = 0
    with gzip.open(path, "wb", compresslevel=9) as f:
        f.write(b'<?xml version="1.0" encoding="UTF-8"?>\n')
        f.write(b'<tv generator-info-name="tivimate-epg">\n')
        for i, _progs in rows:
            name = emit_display.get(i) or i
            f.write(f'<channel id="{esc(i)}"><display-name>{esc(name)}</display-name></channel>\n'.encode("utf-8"))
        for i, progs in rows:
            for p in progs:
                _start_dt, _stop_dt, start_raw, stop_raw, title = p[0], p[1], p[2], p[3], p[4]
                n_prog += 1
                f.write(
                    f'<programme start="{esc(start_raw)}" stop="{esc(stop_raw)}" channel="{esc(i)}">'
                    f"<title>{esc(title)}</title></programme>\n".encode("utf-8")
                )
        f.write(b"</tv>\n")
    return n_prog


def render_coverage(stats):
    lines = [
        "# EPG coverage",
        "",
        "Guide: https://raw.githubusercontent.com/jcarrow12/tivimate-epg/main/epg.xml.gz",
        "",
        f"Generated: {stats['generated']}",
        "",
        "| | |",
        "| --- | ---: |",
        f"| Live channels | {stats['live_total']} |",
        f"| Covered by provider EPG | {stats['covered_by_provider']} |",
        f"| Added in this file | {stats['newly_covered']} |",
        f"| Still uncovered | {stats['uncovered']} |",
        f"| Channels in published file | {stats['published_channels']} |",
        f"| Programmes in published file | {stats['programmes']} |",
        f"| Compressed size | {stats['size_label']} |",
        "",
        "The published file is a supplement. It contains only channels the provider guide does not already cover, and only channels that have programmes. Add it in TiviMate next to the provider XMLTV URL.",
        "",
        "## Still uncovered",
        "",
    ]
    groups = stats["uncovered_by_group"]
    if not groups:
        lines.append("None.")
        lines.append("")
        return "\n".join(lines)
    for group, names in groups:
        lines.append(f"### {group} ({len(names)})")
        lines.append("")
        for name in names:
            lines.append(f"- {name}")
        lines.append("")
    return "\n".join(lines)


def _safe_label(s, fallback):
    s = _clean_text(s or "", 80)
    low = s.lower()
    if not s or "://" in s or "username=" in low or "password=" in low or "***" in s:
        return fallback
    return s


def _size_label(n):
    if n >= 1 << 20:
        return f"{n / (1 << 20):.1f} MB"
    if n >= 1 << 10:
        return f"{n / (1 << 10):.0f} KB"
    return f"{n} B"


def build(m3u_path, out_path, coverage_path, provider_path=None, free_paths=None,
          now=None, days=3, work=None):
    """Build epg.xml.gz and coverage.md. Returns the stats dict.

    m3u_path=None fetches the playlist using environment credentials.
    provider_path=None fetches the provider xmltv.php using those credentials.
    free_paths=None downloads the public epgshare01 sources.
    """
    if not isinstance(sys.stderr, _ScrubIO):
        install_scrubber()
    now = now or dt.datetime.now(dt.timezone.utc)
    end = now + dt.timedelta(days=days)
    own_work = work is None
    if work is None:
        work = tempfile.mkdtemp(prefix="epg-")
    os.makedirs(work, exist_ok=True)
    provider_failed = False
    free_failed = False
    try:
        if m3u_path is None:
            provider_base, live = load_live_catalog(work)
            log(f"playlist: {len(live)} live channels")
        else:
            provider_base = None
            chans = parse_m3u(m3u_path)
            live = live_channels(chans)
            if not live:
                raise SystemExit("no live channels parsed")
            log(f"playlist: {len(chans)} entries, {len(live)} live, {len(chans) - len(live)} vod/series")
            del chans
        if not live:
            raise SystemExit("no live channels parsed")

        index, emit_display, hints = build_index(live)
        provider_assigned = {}
        if provider_path is None and provider_base:
            user = os.environ.get("STRONG8K_USERNAME", "")
            pw = os.environ.get("STRONG8K_PASSWORD", "")
            provider_path = os.path.join(work, "provider.xml")
            q = f"username={up.quote(user, safe='')}&password={up.quote(pw, safe='')}"
            url = f"{provider_base}/xmltv.php?{q}"
            try:
                fetch(url, provider_path, timeout=600, limit=400 << 20)
            except FetchError as e:
                provider_failed = True
                provider_path = None
                log(f"provider EPG unavailable: {e.kind}")
            del url, q
        if provider_path:
            try:
                progs, best = collect_xmltv(provider_path, index, now, end, hints)
                provider_assigned = assign_programmes(best, progs, now)
                log(f"provider matched {len(provider_assigned)} channel ids")
            except FetchError as e:
                provider_failed = True
                log(f"provider EPG unreadable: {e.kind}")

        horizon = now + dt.timedelta(hours=24)
        # score 0 is an exact id match, so the provider XMLTV already uses this id.
        # A name match borrows programmes onto a different playlist id and still
        # has to be published here, or TiviMate cannot see them.
        provider_24 = {
            eid for eid, (plist, ok, score) in provider_assigned.items() if ok and score == 0
        }
        provider_24 -= set(OVERRIDE_FREE)
        # Channels still missing the next 24h are eligible for the public guide.
        need = []
        seen_eids = set()
        for ch in live:
            eid = emit_id_for(ch)
            if not eid or eid in provider_24 or eid in seen_eids:
                continue
            seen_eids.add(eid)
            need.append(ch)
        free_index, _disp, free_hints = build_index(need) if need else ({}, {}, {})
        free_assigned = {}
        paths = list(free_paths) if free_paths is not None else []
        if free_paths is None:
            for src in FREE_SOURCES:
                dest = os.path.join(work, os.path.basename(up.urlparse(src).path) or "free.xml.gz")
                ok = False
                for attempt in (1, 2):
                    try:
                        log(f"downloading {os.path.basename(dest)} attempt {attempt}")
                        fetch(src, dest, timeout=600, limit=350 << 20)
                        ok = True
                        break
                    except FetchError as e:
                        log(f"free source attempt {attempt}: {e.kind}")
                if ok:
                    paths.append(dest)
                else:
                    free_failed = True
        if need and not paths and free_paths is None:
            free_failed = True
        live_ids = {emit_id_for(ch) for ch in live if emit_id_for(ch)}
        pinned_filled = set()
        pinned_srcs = set(OVERRIDE_FREE.values())
        for path in paths:
            pending_pins = {
                eid for eid in OVERRIDE_FREE
                if eid in live_ids and eid not in pinned_filled
            }
            if not need and not pending_pins:
                break
            try:
                progs, best = collect_xmltv(
                    path, free_index, now, end, free_hints,
                    also_needed=pinned_srcs if pending_pins else None,
                )
            except FetchError as e:
                free_failed = True
                log(f"free EPG unreadable: {e.kind}")
                continue
            got = assign_programmes(best, progs, now)
            filled = 0
            for eid, payload in got.items():
                if eid not in free_assigned:
                    free_assigned[eid] = payload
                    filled += 1
            for eid, src in OVERRIDE_FREE.items():
                if eid not in live_ids or eid in pinned_filled:
                    continue
                pinned = assign_programmes({eid: (0, 0, src)}, progs, now).get(eid)
                if pinned and pinned[0]:
                    if eid not in free_assigned:
                        filled += 1
                    free_assigned[eid] = pinned
                    pinned_filled.add(eid)
            log(f"public EPG newly matched {filled} channel ids ({len(free_assigned)} total)")
            # Drop emit ids that now have any programmes so later files fill the rest only.
            still = []
            have = set(free_assigned)
            for ch in need:
                if emit_id_for(ch) not in have:
                    still.append(ch)
            need = still
            free_index, _disp, free_hints = build_index(need) if need else ({}, {}, {})

        copied = copy_shared_listings(live, provider_24, provider_assigned, free_assigned)
        if copied:
            log(f"copied listings onto {len(copied)} channel ids")
        for ch in live:
            eid = emit_id_for(ch)
            if eid in copied:
                emit_display.setdefault(eid, display_for(ch))

        # Published file is a supplement. Channels the provider already covers
        # stay on the provider guide, so they are not written here.
        chosen = {}
        for eid, (plist, _ok, score) in provider_assigned.items():
            if plist and score != 0:
                pinned = free_assigned.get(eid)
                if eid in OVERRIDE_FREE and pinned and pinned[0]:
                    continue
                chosen[eid] = plist
        for eid, (plist, _ok, _score) in free_assigned.items():
            if plist and eid not in provider_24:
                chosen[eid] = plist
        for eid, plist in copied.items():
            if plist and eid not in provider_24 and eid not in chosen:
                chosen[eid] = plist

        if not chosen and provider_failed and free_failed:
            raise SystemExit("no guide data produced")

        tmp = None
        n_prog = 0
        size = 0
        saw_oversize = False
        for desc_limit, span in ((500, days), (160, days), (0, days), (0, min(days, 2)), (0, 1)):
            draft = f"{out_path}.{desc_limit}.{span}.tmp"
            draft_n = write_guide(draft, emit_display, chosen, desc_limit, span, now)
            draft_size = os.path.getsize(draft)
            log(f"guide draft {_size_label(draft_size)}, {draft_n} programmes, desc={desc_limit}, days={span}")
            if draft_n == 0:
                os.remove(draft)
                continue
            if draft_size > HARD_GZIP:
                saw_oversize = True
                os.remove(draft)
                continue
            if tmp is None or draft_size < size:
                if tmp and os.path.exists(tmp):
                    os.remove(tmp)
                tmp, n_prog, size = draft, draft_n, draft_size
            else:
                os.remove(draft)
            if size <= MAX_GZIP:
                break
        if tmp is None:
            raise SystemExit("guide file is too large to publish" if saw_oversize else "no programmes matched")
        if file_has_secret(tmp):
            os.remove(tmp)
            raise SystemExit("refusing to write guide: output matched a credential pattern")

        # Coverage counts are per live playlist row, not per unique id.
        covered_provider = 0
        newly = 0
        groups = collections.defaultdict(list)
        for ch in live:
            eid = emit_id_for(ch)
            if eid and eid in provider_24:
                covered_provider += 1
                continue
            if eid and eid in chosen:
                newly += 1
                continue
            g = _safe_label(ch.get("group"), "(no group)")
            n = _safe_label(display_for(ch), "(unnamed)")
            groups[g].append(n)
        uncovered_by_group = []
        for g, names in groups.items():
            uniq = sorted(set(names), key=str.casefold)
            uncovered_by_group.append((g, uniq))
        uncovered_by_group.sort(key=lambda gn: (-len(gn[1]), gn[0].casefold()))
        stats = {
            "generated": now.strftime("%Y-%m-%d %H:%M UTC"),
            "live_total": len(live),
            "covered_by_provider": covered_provider,
            "newly_covered": newly,
            "uncovered": len(live) - covered_provider - newly,
            "published_channels": len(chosen),
            "programmes": n_prog,
            "size_bytes": size,
            "size_label": _size_label(size),
            "uncovered_by_group": uncovered_by_group,
        }
        text = render_coverage(stats)
        if text_has_secret(text):
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
            raise SystemExit("refusing to write coverage: output matched a credential pattern")
        os.replace(tmp, out_path)
        with open(coverage_path, "w", encoding="utf-8") as f:
            f.write(text)
        log(
            f"counts live={stats['live_total']} provider={stats['covered_by_provider']} "
            f"new={stats['newly_covered']} uncovered={stats['uncovered']} "
            f"programmes={stats['programmes']} size={stats['size_label']}"
        )
        return stats
    finally:
        if own_work:
            try:
                for fn in os.listdir(work):
                    try:
                        os.remove(os.path.join(work, fn))
                    except OSError:
                        pass
                os.rmdir(work)
            except OSError:
                pass


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build a merged XMLTV guide")
    ap.add_argument("--out", default=os.path.join(HERE, "epg.xml.gz"))
    ap.add_argument("--coverage", default=os.path.join(HERE, "coverage.md"))
    ap.add_argument("--days", type=int, default=3)
    ap.add_argument("--m3u-file")
    ap.add_argument("--provider-file")
    ap.add_argument("--free-file", action="append", default=None)
    ap.add_argument("--no-free", action="store_true")
    args = ap.parse_args(argv)
    # Mask before any network attempt, then scrub every later log line.
    emit_masks()
    install_scrubber()
    free_paths = [] if args.no_free else args.free_file
    build(
        m3u_path=args.m3u_file,
        out_path=args.out,
        coverage_path=args.coverage,
        provider_path=args.provider_file,
        free_paths=free_paths,
        days=args.days,
    )


if __name__ == "__main__":
    main()
