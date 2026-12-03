# TiviMate EPG

Merged XMLTV guide for the Strong 8K playlist. Where the provider already has programmes in the next 24 hours, that guide is kept. Other live channels are filled from the public [epgshare01](https://epgshare01.online/epgshare01/) all-sources file, matched by `tvg-id` and then by channel name. VOD and series entries are left out. The file covers about three days.

The account is not in this repository. The server, username, and password are stored as Actions secrets (`STRONG8K_SERVER`, `STRONG8K_USERNAME`, `STRONG8K_PASSWORD`).

## Add the guide in TiviMate

1. Open **Settings → EPG → Add source** and choose an XMLTV URL.
2. Paste:

   https://raw.githubusercontent.com/jcarrow12/tivimate-epg/main/epg.xml.gz

3. Set the update interval to 24 hours.

The guide is rebuilt at 09:17, 13:17, and 19:17 UTC. The later runs skip the download if `epg.xml.gz` was already committed in the last 20 hours. Listings cover about four days. Channel ids match the playlist `tvg-id`. A live channel with no `tvg-id` is published under its channel name so TiviMate can match it by name.

[`coverage.md`](coverage.md) lists how many live channels have guide data and the names that are still uncovered, grouped by playlist group.
