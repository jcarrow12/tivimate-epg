# TiviMate EPG

A small extra guide for live channels the Strong 8K provider XMLTV does not already cover. Those channels are filled from the public [epgshare01](https://epgshare01.online/epgshare01/) all-sources file, matched by `tvg-id` and then by channel name. The file lists only channels that received programmes, for about four days. VOD and series entries are left out.

Keep the provider guide in TiviMate. This URL is a second source. TiviMate merges them. Channel ids match the playlist `tvg-id`, or the channel name when the playlist has no `tvg-id`. Another copy of the same station, such as a Sling row named WCBS next to WCBS.us, gets the same listings under that exact name.

The account is not in this repository. The server, username, and password are stored as Actions secrets (`STRONG8K_SERVER`, `STRONG8K_USERNAME`, `STRONG8K_PASSWORD`).

## Add the guide in TiviMate

1. Leave the provider XMLTV source in place.
2. Open **Settings → EPG → Add source** and choose an XMLTV URL.
3. Paste:

   https://raw.githubusercontent.com/jcarrow12/tivimate-epg/main/epg.xml.gz

4. Set the update interval to 24 hours.

The file is rebuilt at 09:17, 13:17, and 19:17 UTC. A later run skips the download when `epg.xml.gz` was committed in the last 20 hours.

[`coverage.md`](coverage.md) lists how many live channels the provider covers, how many this file adds, and the names that are still uncovered, grouped by playlist group.
