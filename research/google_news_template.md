# Google News RSS URL patterns (tested 2026-11-16)

All patterns returned HTTP 200 with up to 100 `<item>` entries using
`curl -sL -A "Mozilla/5.0 (X11; Linux x86_64) SITREP-reader"`.

Common query suffix (US English): `hl=en-US&gl=US&ceid=US:en`

## Rate limits
Google returns HTTP 429 when many requests come from one IP in a burst.
Space requests 4-10 s apart and retry on 429 after ~15-20 s. Same applies to Reddit .rss
(Reddit needed a Firefox-style UA and spacing; the SITREP-reader UA got 429/403 more often).

## 1. Top stories
    https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en

## 2. Topic sections (named)
    https://news.google.com/rss/headlines/section/topic/<TOPIC>?hl=en-US&gl=US&ceid=US:en
Tested TOPIC values: WORLD, NATION, BUSINESS, TECHNOLOGY, SCIENCE, HEALTH, SPORTS.
(ENTERTAINMENT is the other standard value, untested.)

Opaque topic IDs also work, e.g. Politics:
    https://news.google.com/rss/topics/CAAqIQgKIhtDQkFTRGdvSUwyMHZNRFZ4ZERBU0FtVnVLQUFQAQ?hl=en-US&gl=US&ceid=US:en

## 3. Geo (city) headlines
Template:
    https://news.google.com/rss/headlines/section/geo/<City>?hl=en-US&gl=US&ceid=US:en
URL-encode spaces as %20. Add your own city by swapping <City>.
Verified cities (all 200 with items): New York, Houston, Chicago, Los Angeles, Dallas, Atlanta,
Phoenix, Philadelphia, Seattle, Miami, Denver, Boston, San Francisco, Detroit, Minneapolis,
San Diego, Tampa, Las Vegas, Portland, Baltimore, Orlando, Austin, Charlotte, Nashville.
Examples:
    https://news.google.com/rss/headlines/section/geo/Seattle?hl=en-US&gl=US&ceid=US:en
    https://news.google.com/rss/headlines/section/geo/San%20Diego?hl=en-US&gl=US&ceid=US:en
Gotcha: "Washington" was rate-limited (429) on every attempt, items not verified; not included
in feeds_us.json. Ambiguous names (Portland) resolve to Google's default match, so check the
`<title>` of the feed ("Portland - Latest - Google News") before trusting it.

## 4. Search queries
    https://news.google.com/rss/search?q=<URL-ENCODED QUERY>&hl=en-US&gl=US&ceid=US:en
Operators that worked: `+` or %20 for space, `OR`, `when:1h` / `when:1d`, `site:domain`.
Examples (all verified):
    ...search?q=breaking+news&hl=en-US&gl=US&ceid=US:en
    ...search?q=breaking+when:1h&hl=en-US&gl=US&ceid=US:en
    ...search?q=military+OR+pentagon+when:1d&hl=en-US&gl=US&ceid=US:en
    ...search?q=cyberattack+OR+ransomware+when:1d&hl=en-US&gl=US&ceid=US:en
    ...search?q=earthquake+OR+tsunami+when:1d&hl=en-US&gl=US&ceid=US:en
    ...search?q=mass+shooting+OR+active+shooter+when:1d&hl=en-US&gl=US&ceid=US:en
    ...search?q=site:apnews.com+when:1d&hl=en-US&gl=US&ceid=US:en   (AP via Google, 100 items)
    ...search?q=site:reuters.com+when:1d&hl=en-US&gl=US&ceid=US:en

City-scoped search (alternative to geo, untested as a pattern but same endpoint): add the city name to q.

## 5. Other regions
Change the suffix: UK `hl=en-GB&gl=GB&ceid=GB:en`, Canada `hl=en-CA&gl=CA&ceid=CA:en`. Untested here.

## Notes
- Item links are news.google.com redirect URLs; titles end with " - Publisher".
- Bing News RSS works only as `https://www.bing.com/news/search?q=<query>&format=rss` (200 with items).
  `https://www.bing.com/news?format=rss` returned 200 with no items.
