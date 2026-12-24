#!/usr/bin/env python3
"""Credential-safe unit tests for the EPG builder. Uses a fake playlist only."""
import datetime as dt
import gzip
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import build_epg as b

FAKE_SERVER = "http://playlist.invalid"
FAKE_USER = "demo-user"
FAKE_PASS = "s3cret-password"


def xmltv_time(when):
    return when.strftime("%Y%m%d%H%M%S") + " +0000"


def programme(channel, start, stop, title, desc="Hello", icon=None):
    icon_xml = f'<icon src="{icon}"/>' if icon else ""
    return (
        f'<programme start="{xmltv_time(start)}" stop="{xmltv_time(stop)}" channel="{channel}">'
        f"<title>{title}</title><desc>{desc}</desc>{icon_xml}"
        f'<url>http://playlist.invalid/live/demo-user/s3cret-password/1.ts</url>'
        f"</programme>"
    )


class KeyTests(unittest.TestCase):
    def keys(self, text, id_mode=False):
        return [k for _p, k in b.name_keys(text, id_mode=id_mode)]

    def test_espn_variants_meet(self):
        self.assertIn("espn", self.keys("US: ESPN HD"))
        self.assertIn("espn", self.keys("ESPN.HD.us2", id_mode=True))
        self.assertIn("espn", self.keys("ESPN FHD"))

    def test_espn2_stays_distinct(self):
        self.assertIn("espn2", self.keys("ESPN2 HD"))
        self.assertIn("espn2", self.keys("ESPN 2"))
        self.assertNotIn("espn", self.keys("ESPN2 HD"))
        self.assertIn("espn2", self.keys("ESPN2.HD.us2", id_mode=True))

    def test_fox_news_and_hbo_east(self):
        self.assertIn("foxnews", self.keys("Fox.News.Channel.HD.us2", id_mode=True))
        self.assertIn("foxnews", self.keys("Fox News"))
        self.assertIn("hboeast", self.keys("HBO East"))
        self.assertIn("hbo", self.keys("HBO East"))
        self.assertIn("hbo", self.keys("HBO.East.us2", id_mode=True))

    def test_aliases_and_callsign(self):
        self.assertIn("hgtv", self.keys("HGTV"))
        self.assertIn("hgtv", self.keys("Home.and.Garden.Television.HD.us2", id_mode=True))
        self.assertIn("aande", self.keys("A&E"))
        self.assertIn("aande", self.keys("A.and.E.HD.East.us2", id_mode=True))
        self.assertIn("bbc1", self.keys("BBC One HD"))
        self.assertIn("bbc1", self.keys("BBC.One.Lon.HD.uk", id_mode=True))
        self.assertIn("bbcamerica", self.keys("BBC America"))
        self.assertNotIn("bbc1", self.keys("BBC America"))
        self.assertIn("wabc", self.keys("WABC-DT.us_locals1", id_mode=True))
        self.assertIn("mtv", self.keys("MTV.-.Music.Television.HD.us2", id_mode=True))
        self.assertIn("investigationdiscovery", self.keys("ID"))
        self.assertIn("eentertainment", self.keys("E!"))
        self.assertIn("itv1", self.keys("ITV"))
        self.assertIn("channel4", self.keys("Channel 4"))
        self.assertIn("nationalgeographicwild", self.keys("Nat Geo Wild"))
        self.assertIn("5starplus1", self.keys("5STAR+1"))
        self.assertIn("5star", self.keys("5STAR"))
        self.assertNotIn("5star", self.keys("5STAR+1"))

    def test_country_hint_prefers_matching_feed(self):
        us = {"tvg_id": "", "tvg_name": "MTV", "name": "MTV", "group": "US Music"}
        uk = {"tvg_id": "", "tvg_name": "MTV", "name": "MTV", "group": "UK Music"}
        self.assertEqual(b.country_hint(us), "us")
        self.assertEqual(b.country_hint(uk), "uk")
        self.assertEqual(b.country_hint({"group": "Entertainment", "tvg_name": "MTV", "name": "MTV"}), "")
        index, _disp, hints = b.build_index([us])
        best = {}
        b.match_channel("MTV.HD.uk", ["MTV HD"], index, best, hints)
        b.match_channel("MTV.-.Music.Television.HD.us2", ["MTV HD"], index, best, hints)
        self.assertTrue(best["MTV"][2].endswith(".us2"))
        # A lone UK source is still used when nothing else matches.
        best = {}
        b.match_channel("MTV.HD.uk", ["MTV HD"], index, best, hints)
        self.assertEqual(best["MTV"][2], "MTV.HD.uk")

    def test_nyc_station_keys(self):
        self.assertEqual(b.station_keys("WCBS"), ["wcbs"])
        self.assertEqual(b.station_keys("WCBS.us"), ["wcbs"])
        self.assertEqual(b.station_keys("US: CBS (WCBS)"), ["wcbs"])
        self.assertEqual(b.station_keys("US: WNBC ᴿᴬᵂ"), ["wnbc"])
        self.assertEqual(b.station_keys("FOX 5"), ["wnyw"])
        self.assertEqual(b.station_keys("US: FOX 5 (WNYW) NEW YORK HD"), ["wnyw"])
        self.assertEqual(b.station_keys("ABC 7"), ["wabc"])
        self.assertEqual(b.station_keys("WABC"), ["wabc"])
        self.assertEqual(b.station_keys("TV: A3 NEW YORK 02 WCBS CBS ᴿᴬᵂ"), ["wcbs"])
        self.assertEqual(b.station_keys("TV: A3 NEW YORK 04 WNBC NBC ᴿᴬᵂ"), ["wnbc"])
        self.assertEqual(b.station_keys("TV: A3 NEW YORK 05 WNYW FOX ᴿᴬᵂ"), ["wnyw"])
        self.assertEqual(b.station_keys("TV: A3 NEW YORK 07 WABC ABC ᴿᴬᵂ"), ["wabc"])
        self.assertEqual(b.station_keys("TV: ABC7 NEW YORK ᴿᴬᵂ"), ["wabc"])
        self.assertEqual(b.station_keys("PRIME: FOX 5 NEW YORK ᴿᴬᵂ"), ["wnyw"])
        self.assertNotIn("wnyw", b.station_keys("AT&T: FOX 5 ATLANTA ᴿᴬᵂ"))
        self.assertEqual(b.station_keys("US: FOX 5 (WAGA) ATLANTA HD"), ["waga"])
        self.assertNotIn("wabc", b.station_keys("PRIME: ABC7 CHICAGO ᴿᴬᵂ"))
        self.assertEqual(b.station_keys("AT&T: FOX 5 NEW YORK ᴿᴬᵂ"), ["wnyw"])
        self.assertEqual(b.station_keys("AT&T: MS NOW ᴿᴬᵂ"), ["msnbc"])
        self.assertEqual(b.station_keys("US: NBC MS NOW ᴿᴬᵂ"), ["msnbc"])
        self.assertEqual(b.station_keys("RK: WLS ABC7 CHICAGO ᴿᴬᵂ"), ["wls"])
        self.assertEqual(b.station_keys("ABC 7 (WLS)"), ["wls"])
        self.assertEqual(b.station_keys("TV: SPORTSNET NEW YORK ᴿᴬᵂ"), ["sny"])
        self.assertEqual(b.station_keys("TV: MS NOW ᴿᴬᵂ"), ["msnbc"])
        self.assertEqual(b.station_keys("US: MSNBC HD"), ["msnbc"])
        self.assertEqual(b.station_keys("SNY"), ["sny"])
        self.assertEqual(b.station_keys("SNY.SportsNet.New.York.HD.us2"), ["sny"])
        self.assertEqual(b.station_keys("WNYW-DT.us_locals1"), ["wnyw"])
        self.assertIn("wnyw", [k for _pri, k in b.playlist_keys({"tvg_id": "", "tvg_name": "FOX 5", "name": "FOX 5"})])

    def test_copy_listings_onto_exact_name(self):
        now = dt.datetime(2026, 12, 5, 12, 0, tzinfo=dt.timezone.utc)
        soon_a, soon_b = now - dt.timedelta(minutes=10), now + dt.timedelta(hours=1)
        m3u = """#EXTM3U
#EXTINF:-1 tvg-id="US: WNBC ᴿᴬᵂ" tvg-name="US: WNBC ᴿᴬᵂ" group-title="US News",US: WNBC
http://playlist.invalid/live/demo-user/s3cret-password/1.ts
#EXTINF:-1 tvg-id="" tvg-name="WNBC" group-title="Sling",WNBC
http://playlist.invalid/live/demo-user/s3cret-password/2.ts
#EXTINF:-1 tvg-id="" tvg-name="FOX 5" group-title="Sling",FOX 5
http://playlist.invalid/live/demo-user/s3cret-password/3.ts
#EXTINF:-1 tvg-id="" tvg-name="ABC 7 (WLS)" group-title="US",ABC 7 Chicago
http://playlist.invalid/live/demo-user/s3cret-password/4.ts
"""
        provider = f"""<?xml version="1.0" encoding="UTF-8"?>
<tv>
<channel id="US: WNBC ᴿᴬᵂ"><display-name>US: WNBC</display-name></channel>
{programme("US: WNBC ᴿᴬᵂ", soon_a, soon_b, "Local News")}
</tv>
"""
        free = f"""<?xml version="1.0" encoding="UTF-8"?>
<tv>
<channel id="WNYW-DT.us_locals1"><display-name>WNYW</display-name></channel>
{programme("WNYW-DT.us_locals1", soon_a, soon_b, "Good Day")}
</tv>
"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            (td / "playlist.m3u").write_text(m3u, encoding="utf-8")
            (td / "provider.xml").write_text(provider, encoding="utf-8")
            (td / "free.xml").write_text(free, encoding="utf-8")
            out = td / "epg.xml.gz"
            stats = b.build(
                str(td / "playlist.m3u"), str(out), str(td / "coverage.md"),
                provider_path=str(td / "provider.xml"),
                free_paths=[str(td / "free.xml")],
                now=now, days=4, work=str(td / "work"),
            )
            blob = gzip.open(out, "rt", encoding="utf-8").read()
            self.assertIn('channel id="WNBC"', blob)
            self.assertIn(">Local News<", blob)
            self.assertNotIn('channel id="US: WNBC', blob)
            self.assertIn('channel id="FOX 5"', blob)
            self.assertIn(">Good Day<", blob)
            self.assertNotIn("WLS", blob)
            self.assertGreaterEqual(stats["published_channels"], 2)

    def test_long_new_york_name_copies_call_sign(self):
        now = dt.datetime(2026, 12, 5, 12, 0, tzinfo=dt.timezone.utc)
        soon_a, soon_b = now - dt.timedelta(minutes=10), now + dt.timedelta(hours=1)
        donor = "US: CBS 2 (WCBS) NEW YORK HD"
        sling = "TV: A3 NEW YORK 02 WCBS CBS ᴿᴬᵂ"
        m3u = f"""#EXTM3U
#EXTINF:-1 tvg-id="{donor}" tvg-name="{donor}" group-title="US",CBS 2
http://playlist.invalid/live/demo-user/s3cret-password/1.ts
#EXTINF:-1 tvg-id="" tvg-name="{sling}" group-title="US| TV",{sling}
http://playlist.invalid/live/demo-user/s3cret-password/2.ts
"""
        free = f"""<?xml version="1.0" encoding="UTF-8"?>
<tv>
<channel id="{donor}"><display-name>CBS 2 New York</display-name></channel>
{programme(donor, soon_a, soon_b, "CBS 2 News")}
</tv>
"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            (td / "playlist.m3u").write_text(m3u, encoding="utf-8")
            (td / "free.xml").write_text(free, encoding="utf-8")
            (td / "provider.xml").write_text("<tv></tv>", encoding="utf-8")
            out = td / "epg.xml.gz"
            b.build(
                str(td / "playlist.m3u"), str(out), str(td / "coverage.md"),
                provider_path=str(td / "provider.xml"),
                free_paths=[str(td / "free.xml")],
                now=now, days=4, work=str(td / "work"),
            )
            blob = gzip.open(out, "rt", encoding="utf-8").read()
            self.assertIn(f'channel id="{sling}"', blob)
            self.assertIn(">CBS 2 News<", blob)

    def test_source_rank_prefers_east_and_london(self):
        self.assertLess(b.source_rank("HBO.East.us2"), b.source_rank("HBO.West.us2"))
        self.assertLess(b.source_rank("TNT.HD.us2"), b.source_rank("TNT.HD.(Pacific).us2"))
        self.assertLess(b.source_rank("BBC.One.Lon.HD.uk"), b.source_rank("BBC.One.ScotHD.uk"))

    def test_live_detection(self):
        self.assertTrue(b.is_live("http://h/live/u/p/1.ts", "US | Sports"))
        self.assertTrue(b.is_live("http://h/live/u/p/1.ts", "Cinema"))
        self.assertFalse(b.is_live("http://h/movie/u/p/1.mp4", "VOD Movies"))
        self.assertFalse(b.is_live("http://h/series/u/p/1.mkv", "Series"))
        self.assertFalse(b.is_live("http://h/u/p/1.mp4", "Live"))
        self.assertFalse(b.is_live("http://h/u/p/9", "VOD MOVIES"))
        self.assertTrue(b.is_live("http://h/u/p/9.ts", "US News"))


class BuildTests(unittest.TestCase):
    def setUp(self):
        os.environ["STRONG8K_SERVER"] = FAKE_SERVER
        os.environ["STRONG8K_USERNAME"] = FAKE_USER
        os.environ["STRONG8K_PASSWORD"] = FAKE_PASS
        b.install_scrubber()

    def test_scrubber_hides_credentials(self):
        raw = "http://playlist.invalid/live/demo-user/s3cret-password/1.ts"
        cleaned = b.scrub(raw)
        self.assertNotIn("playlist.invalid", cleaned)
        self.assertNotIn("demo-user", cleaned)
        self.assertNotIn("s3cret-password", cleaned)
        self.assertNotIn(FAKE_PASS, b.scrub(f"password={FAKE_PASS}"))

    def test_candidates_are_http_and_not_logged(self):
        cands = b.candidate_targets(FAKE_SERVER, FAKE_USER, FAKE_PASS)
        self.assertGreaterEqual(len(cands), 3)
        bases = {base for base, _url in cands}
        self.assertIn("http://playlist.invalid", bases)
        self.assertIn("http://playlist.invalid:8080", bases)
        self.assertTrue(all(url.startswith("http://") for _b, url in cands))
        self.assertTrue(all("https://" not in url for _b, url in cands))
        # A server secret that already names a port is not expanded.
        fixed = b.candidate_targets("http://playlist.invalid:8080", FAKE_USER, FAKE_PASS)
        self.assertTrue(all(base == "http://playlist.invalid:8080" for base, _u in fixed))

    def test_end_to_end_merge_strips_secrets(self):
        now = dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.timezone.utc)
        soon_a, soon_b = now - dt.timedelta(minutes=20), now + dt.timedelta(hours=1)
        later_a, later_b = now + dt.timedelta(hours=36), now + dt.timedelta(hours=37)
        m3u = """#EXTM3U
#EXTINF:-1 tvg-id="ESPN.HD.us2" tvg-name="ESPN HD" group-title="US Sports",ESPN HD
http://playlist.invalid/live/demo-user/s3cret-password/1.ts
#EXTINF:-1 tvg-id="999" tvg-name="Food Network HD" group-title="US Entertainment",Food Network
http://playlist.invalid/live/demo-user/s3cret-password/2.ts
#EXTINF:-1 tvg-id="" tvg-name="HBO" group-title="US Movies",HBO
http://playlist.invalid/live/demo-user/s3cret-password/3.ts
#EXTINF:-1 tvg-id="CNN.HD.us2" tvg-name="CNN" group-title="US News",CNN
http://playlist.invalid/live/demo-user/s3cret-password/4.ts
#EXTINF:-1 tvg-id="nope" tvg-name="Totally Unknown" group-title="Odd",Totally Unknown
http://playlist.invalid/live/demo-user/s3cret-password/5.ts
#EXTINF:-1 tvg-id="vod1" tvg-name="Some Movie" group-title="VOD Movies",Some Movie
http://playlist.invalid/movie/demo-user/s3cret-password/9.mp4
#EXTINF:-1 tvg-id="cinema1" tvg-name="Cinema Live" group-title="Cinema",Cinema Live
http://playlist.invalid/live/demo-user/s3cret-password/6.ts
#EXTINF:-1 tvg-id="WABC-DT.us_locals1" tvg-name="WABC" group-title="US Locals",WABC
http://playlist.invalid/live/demo-user/s3cret-password/7.ts
"""
        provider = f"""<?xml version="1.0" encoding="UTF-8"?>
<tv>
<channel id="ESPN.HD.us2"><display-name>ESPN HD</display-name>
<icon src="http://playlist.invalid/demo-user/s3cret-password/logo.png"/></channel>
<channel id="CNN.HD.us2"><display-name>CNN</display-name></channel>
{programme("ESPN.HD.us2", soon_a, soon_b, "Game", desc="Watch now s3cret-password",
           icon="http://playlist.invalid/pic/s3cret-password.png")}
{programme("CNN.HD.us2", later_a, later_b, "Late CNN")}
</tv>
"""
        free = f"""<?xml version="1.0" encoding="UTF-8"?>
<tv>
<channel id="Food.Network.HD.us2"><display-name>Food Network</display-name></channel>
<channel id="HBO.East.us2"><display-name>HBO East</display-name></channel>
<channel id="HBO.West.us2"><display-name>HBO West</display-name></channel>
<channel id="CNN.HD.us2"><display-name>CNN HD</display-name></channel>
<channel id="WABC-DT.us_locals1"><display-name>WABC-DT</display-name></channel>
{programme("Food.Network.HD.us2", soon_a, soon_b, "Chopped")}
{programme("HBO.East.us2", soon_a, soon_b, "East Movie")}
{programme("HBO.West.us2", soon_a, soon_b, "West Movie")}
{programme("CNN.HD.us2", soon_a, soon_b, "CNN Now")}
{programme("WABC-DT.us_locals1", soon_a, soon_b, "Local News")}
</tv>
"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            (td / "playlist.m3u").write_text(m3u, encoding="utf-8")
            (td / "provider.xml").write_text(provider, encoding="utf-8")
            (td / "free.xml").write_text(free, encoding="utf-8")
            out = td / "epg.xml.gz"
            cov = td / "coverage.md"
            stats = b.build(
                str(td / "playlist.m3u"), str(out), str(cov),
                provider_path=str(td / "provider.xml"),
                free_paths=[str(td / "free.xml")],
                now=now, days=3, work=str(td / "work"),
            )
            # VOD row is skipped. Cinema with a /live/ URL stays. ESPN is the
            # only provider hit inside 24h; Food, HBO, CNN, and WABC come from
            # the public file. Unknown and Cinema Live stay uncovered.
            self.assertEqual(stats["live_total"], 7)
            self.assertEqual(stats["covered_by_provider"], 1)
            self.assertEqual(stats["newly_covered"], 4)
            self.assertEqual(stats["uncovered"], 2)
            blob = gzip.open(out, "rt", encoding="utf-8").read()
            for secret in ("playlist.invalid", "demo-user", "s3cret-password", "/live/"):
                self.assertNotIn(secret, blob)
                self.assertNotIn(secret, cov.read_text(encoding="utf-8"))
            self.assertNotIn("<icon", blob)
            self.assertNotIn("<url", blob)
            self.assertNotIn("<desc", blob)
            # Provider-covered ESPN stays on the provider guide, not in this file.
            self.assertNotIn('channel id="ESPN.HD.us2"', blob)
            self.assertNotIn(">Game<", blob)
            self.assertNotIn("s3cret-password", blob)
            self.assertEqual(stats["published_channels"], 4)
            self.assertIn('channel id="999"', blob)
            self.assertIn(">Chopped<", blob)
            self.assertIn('channel id="HBO"', blob)
            self.assertIn(">East Movie<", blob)
            self.assertNotIn("West Movie", blob)
            self.assertIn(">CNN Now<", blob)
            self.assertNotIn("Late CNN", blob)
            self.assertIn(">Local News<", blob)
            self.assertNotIn("Some Movie", blob)
            text = cov.read_text(encoding="utf-8")
            self.assertIn("Totally Unknown", text)
            self.assertIn("Cinema Live", text)
            self.assertIn("### Odd (1)", text)
            self.assertNotIn("ESPN", text.split("## Still uncovered")[1])

    def test_player_api_channels_drop_urls(self):
        categories = [{"category_id": "5", "category_name": "US Sports"}]
        streams = [
            {
                "name": "ESPN HD",
                "stream_type": "live",
                "stream_id": 7,
                "epg_channel_id": "ESPN.HD.us2",
                "category_id": "5",
                "stream_icon": "http://playlist.invalid/demo-user/s3cret-password/logo.png",
                "direct_source": "http://playlist.invalid/live/demo-user/s3cret-password/7.ts",
            },
            {"name": "Movie", "stream_type": "movie", "epg_channel_id": "x", "category_id": "5"},
            {"name": "No EPG", "stream_type": "live", "epg_channel_id": None, "category_id": "9"},
        ]
        rows = b.channels_from_api(categories, streams)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["tvg_id"], "ESPN.HD.us2")
        self.assertEqual(rows[0]["group"], "US Sports")
        blob = str(rows)
        self.assertNotIn("playlist.invalid", blob)
        self.assertNotIn("s3cret-password", blob)
        self.assertNotIn("stream_icon", blob)
        self.assertEqual(rows[1]["tvg_id"], "")
        auth = {"user_info": {"auth": 1, "status": "Active"}}
        import json, tempfile, pathlib
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "auth.json"
            path.write_text(json.dumps(auth), encoding="utf-8")
            self.assertTrue(b.api_is_authorized(str(path)))
            path.write_text(json.dumps({"user_info": {"auth": 0, "status": "Disabled"}}), encoding="utf-8")
            self.assertFalse(b.api_is_authorized(str(path)))

    def _dabl_override_build(self, provider_channel_id, provider_display):
        now = dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.timezone.utc)
        soon_a, soon_b = now - dt.timedelta(minutes=20), now + dt.timedelta(hours=1)
        m3u = """#EXTM3U
#EXTINF:-1 tvg-id="WKMGDT2.us" tvg-name="US: DABL" group-title="US Entertainment",US: DABL
http://playlist.invalid/live/demo-user/s3cret-password/1465505.ts
"""
        provider = f"""<?xml version="1.0" encoding="UTF-8"?>
<tv>
<channel id="{provider_channel_id}"><display-name>{provider_display}</display-name></channel>
{programme(provider_channel_id, soon_a, soon_b, "Dateline")}
{programme(provider_channel_id, soon_b, soon_b + dt.timedelta(hours=1), "Paid Programming")}
</tv>
"""
        # Dabl.us2 is the shorter, higher-ranked name match, but it is the Pacific feed.
        free = f"""<?xml version="1.0" encoding="UTF-8"?>
<tv>
<channel id="Dabl.us2"><display-name>Dabl</display-name></channel>
<channel id="Dabl.Network.LLC.us2"><display-name>Dabl Network LLC</display-name></channel>
<channel id="Dabl.Network.LLC.Pacific.us2"><display-name>Dabl Network LLC Pacific</display-name></channel>
{programme("Dabl.us2", soon_a, soon_b, "Pacific Dabl Show")}
{programme("Dabl.Network.LLC.us2", soon_a, soon_b, "Eastern Dabl Show")}
{programme("Dabl.Network.LLC.Pacific.us2", soon_a, soon_b, "Pacific LLC Show")}
</tv>
"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            (td / "playlist.m3u").write_text(m3u, encoding="utf-8")
            (td / "provider.xml").write_text(provider, encoding="utf-8")
            (td / "free.xml").write_text(free, encoding="utf-8")
            out = td / "epg.xml.gz"
            stats = b.build(
                str(td / "playlist.m3u"), str(out), str(td / "coverage.md"),
                provider_path=str(td / "provider.xml"),
                free_paths=[str(td / "free.xml")],
                now=now, days=3, work=str(td / "work"),
            )
            blob = gzip.open(out, "rt", encoding="utf-8").read()
        return stats, blob

    def test_override_free_replaces_wrong_provider_and_name_match(self):
        self.assertEqual(b.OVERRIDE_FREE.get("WKMGDT2.us"), "Dabl.Network.LLC.us2")
        self.assertLess(b.source_rank("Dabl.us2"), b.source_rank("Dabl.Network.LLC.us2"))

        # Exact playlist id with a full next-24h of wrong provider programmes.
        stats, blob = self._dabl_override_build("WKMGDT2.us", "US: DABL")
        self.assertEqual(stats["covered_by_provider"], 0)
        self.assertEqual(stats["newly_covered"], 1)
        self.assertIn('<channel id="WKMGDT2.us"><display-name>US: DABL</display-name></channel>', blob)
        self.assertIn(">Eastern Dabl Show<", blob)
        self.assertNotIn("Dateline", blob)
        self.assertNotIn("Paid Programming", blob)
        self.assertNotIn("Pacific Dabl Show", blob)
        self.assertNotIn("Pacific LLC Show", blob)
        self.assertNotIn("Dabl Network LLC", blob)

        # Name-matched provider coverage must also lose to the pinned free id.
        stats, blob = self._dabl_override_build("Wrong.Dabl.Feed.us", "US: DABL")
        self.assertEqual(stats["covered_by_provider"], 0)
        self.assertEqual(stats["newly_covered"], 1)
        self.assertIn('<channel id="WKMGDT2.us"><display-name>US: DABL</display-name></channel>', blob)
        self.assertIn(">Eastern Dabl Show<", blob)
        self.assertNotIn("Dateline", blob)
        self.assertNotIn("Pacific Dabl Show", blob)
        self.assertNotIn("Dabl Network LLC", blob)

    def test_secret_scan_rejects_a_leaky_file(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "leak.xml.gz"
            with gzip.open(path, "wt", encoding="utf-8") as f:
                f.write("<tv>http://playlist.invalid/x</tv>")
            self.assertTrue(b.file_has_secret(str(path)))

    def test_workflow_contract(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        yml = (root / ".github" / "workflows" / "epg.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "17 9 * * *"', yml)
        self.assertIn('cron: "17 13 * * *"', yml)
        self.assertIn('cron: "17 19 * * *"', yml)
        self.assertIn("72000", yml)
        self.assertIn("--days 4", yml)
        self.assertNotIn('cron: "0 9 * * *"', yml)
        self.assertIn("workflow_dispatch", yml)
        self.assertIn("contents: write", yml)
        self.assertIn("secrets.STRONG8K_SERVER", yml)
        self.assertIn("secrets.STRONG8K_USERNAME", yml)
        self.assertIn("secrets.STRONG8K_PASSWORD", yml)
        self.assertIn("mask_secrets.py", yml)
        self.assertIn("epg.xml.gz", yml)
        self.assertIn("coverage.md", yml)
        self.assertNotIn("set -x", yml)
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn("https://raw.githubusercontent.com/jcarrow12/tivimate-epg/main/epg.xml.gz", readme)


if __name__ == "__main__":
    unittest.main()
