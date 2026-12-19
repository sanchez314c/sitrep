"""Tests for fetch/alerts.py parsers."""
import json
from xml.etree import ElementTree

from sitrep.fetch.alerts import (
    parse_cisa_kev, parse_eonet_events, parse_gdacs_rss, parse_gdelt_artlist,
    parse_ioda_events, parse_nws_alerts, parse_statuspage_rss,
    parse_swpc_alerts, parse_swpc_scales, parse_tsunami_atom,
    parse_usgs_geojson, parse_usgs_volcano, parse_who_don,
    ALERT_PARSERS,
)


class TestUSGS:
    def test_parse_basic(self):
        data = {
            "features": [{
                "id": "us123",
                "properties": {
                    "mag": 6.5, "place": "Turkey", "alert": "orange",
                    "time": 1700000000000, "url": "https://usgs.gov/eq/1",
                    "tsunami": 0, "sig": 400, "title": "M 6.5 - Turkey",
                },
                "geometry": {"coordinates": [32.0, 38.0, 10.0]},
            }],
        }
        events = parse_usgs_geojson(data)
        assert len(events) == 1
        assert events[0]["type"] == "quake"
        assert events[0]["severity"] == 3
        assert events[0]["fields"]["mag"] == 6.5
        assert events[0]["fields"]["lat"] == 38.0

    def test_empty(self):
        assert parse_usgs_geojson({}) == []
        assert parse_usgs_geojson({"features": []}) == []


class TestNWS:
    def test_parse(self):
        data = {
            "features": [{
                "properties": {
                    "@id": "nws1", "event": "Tornado Warning",
                    "headline": "Tornado Warning for County X",
                    "severity": "Extreme", "urgency": "Immediate",
                    "certainty": "Observed", "areaDesc": "County X",
                },
            }],
        }
        events = parse_nws_alerts(data)
        assert len(events) == 1
        assert events[0]["type"] == "nws"
        assert events[0]["severity"] == 3  # Extreme normal


class TestGDACS:
    def test_parse_rss(self):
        xml = b"""<?xml version="1.0"?>
        <rss version="2.0" xmlns:gdacs="http://www.gdacs.org">
        <channel><item>
            <title>Flood in Bangladesh</title>
            <link>https://gdacs.org/event/1</link>
            <gdacs:alertlevel>Orange</gdacs:alertlevel>
            <gdacs:eventtype>FL</gdacs:eventtype>
            <gdacs:country>BGD</gdacs:country>
        </item></channel></rss>"""
        events = parse_gdacs_rss(xml)
        assert len(events) == 1
        assert events[0]["type"] == "gdacs"
        assert events[0]["severity"] == 3

    def test_parse_error(self):
        assert parse_gdacs_rss(b"not xml") == []


class TestCISA:
    def test_parse(self):
        data = {
            "vulnerabilities": [
                {
                    "cveID": "CVE-2024-0001",
                    "vulnerabilityName": "Bad thing",
                    "knownRansomwareCampaignUse": "Known",
                    "vendorProject": "ExampleCorp",
                    "product": "Widget",
                    "dueDate": "2024-01-15",
                    "dateAdded": "2024-01-01",
                },
                {
                    "cveID": "CVE-2024-0002",
                    "vulnerabilityName": "Less bad",
                },
            ],
        }
        events = parse_cisa_kev(data)
        assert len(events) == 2
        assert events[0]["severity"] == 3  # ransomware known
        assert events[1]["severity"] == 2

    def test_known_cves_filtered(self):
        data = {
            "vulnerabilities": [
                {"cveID": "CVE-2024-0001", "vulnerabilityName": "Known"},
                {"cveID": "CVE-2024-0002", "vulnerabilityName": "New"},
            ],
        }
        events = parse_cisa_kev(data, known_cves={"CVE-2024-0001"})
        assert len(events) == 1
        assert events[0]["alert_id"] == "CVE-2024-0002"


class TestTsunami:
    def test_parse(self):
        xml = b"""<?xml version="1.0"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
        <entry>
            <title>Tsunami WARNING for Alaska</title>
            <link href="https://tsunami.gov/1"/>
            <updated>2024-01-01T00:00:00Z</updated>
            <summary>Large earthquake triggered warning</summary>
        </entry>
        </feed>"""
        events = parse_tsunami_atom(xml)
        assert len(events) == 1
        assert events[0]["severity"] == 4  # WARNING in title
        assert events[0]["type"] == "tsunami"


class TestSWPC:
    def test_alerts(self):
        data = [
            {"product_id": "A1", "message": "Kp = 7 geomagnetic storm", "issue_datetime": ""},
        ]
        events = parse_swpc_alerts(data)
        assert len(events) == 1
        assert events[0]["severity"] == 3

    def test_scales(self):
        data = {
            "0": {"G": {"Scale": "4", "Text": "Severe storm"}, "R": {"Scale": "1"}, "S": {"Scale": "0"}},
        }
        events = parse_swpc_scales(data)
        assert len(events) == 1  # only G >= 3
        assert events[0]["severity"] == 4


class TestWHO:
    def test_parse(self):
        data = {
            "value": [{
                "Title": "Ebola outbreak",
                "DonId": "DON-123",
                "UrlName": "ebola-drc",
                "Summary": "An Ebola outbreak...",
            }],
        }
        events = parse_who_don(data)
        assert len(events) == 1
        assert events[0]["type"] == "health"


class TestGDELT:
    def test_parse(self):
        data = {
            "articles": [
                {"url": "https://example.com/1", "title": "Big event", "domain": "example.com"},
            ],
        }
        arts = parse_gdelt_artlist(data)
        assert len(arts) == 1
        assert arts[0]["url"] == "https://example.com/1"


class TestStatuspage:
    def test_parse(self):
        rss = b"""<?xml version="1.0"?>
        <rss version="2.0"><channel>
        <item><title>Major outage on API</title><link>https://status.example.com/1</link>
        <description>Services down</description></item>
        <item><title>All systems operational</title><link>https://status.example.com/2</link>
        <description>OK</description></item>
        </channel></rss>"""
        events = parse_statuspage_rss(rss)
        assert len(events) == 2
        assert events[0]["severity"] == 3  # "outage" in title
        assert events[1]["severity"] == 1


class TestIODA:
    def test_parse(self):
        data = {
            "data": [
                {"location": "country/IR", "location_name": "Iran", "score": 90, "start": 1700000000},
                {"location": "country/US", "location_name": "USA", "score": 20, "start": 0},  # low score
                {"location": "asn/12345", "location_name": "ASN", "score": 95, "start": 0},  # not country
            ],
        }
        events = parse_ioda_events(data)
        assert len(events) == 1
        assert events[0]["severity"] == 3


class TestEONET:
    def test_parse(self):
        data = {
            "events": [{
                "id": "EONET_001",
                "title": "Wildfire in California",
                "link": "https://eonet.example.com/1",
                "categories": [{"id": "wildfires"}],
            }],
        }
        events = parse_eonet_events(data)
        assert len(events) == 1
        assert events[0]["type"] == "gdacs"

    def test_volcano_and_quake_categories_map(self):
        data = {
            "events": [
                {"id": "E1", "title": "Volcano", "link": "",
                 "categories": [{"id": "volcanoes"}]},
                {"id": "E2", "title": "Quake", "link": "",
                 "categories": [{"id": "earthquakes"}]},
                {"id": "E3", "title": "Storm", "link": "",
                 "categories": [{"id": "severeStorms"}]},
            ],
        }
        types = [e["type"] for e in parse_eonet_events(data)]
        assert types == ["volcano", "quake", "gdacs"]


class TestVolcano:
    def test_parse(self):
        data = [{
            "volcano_name": "Kilauea",
            "color_code": "RED",
            "alert_level": "WARNING",
            "notice_url": "https://volcano.usgs.gov/1",
            "sent_unixtime": 1700000000,
        }]
        events = parse_usgs_volcano(data)
        assert len(events) == 1
        assert events[0]["severity"] == 4
        assert events[0]["type"] == "volcano"


class TestDispatch:
    def test_all_parsers_registered(self):
        expected = {
            "usgs_geojson", "nws_geojson", "gdacs_rss", "cisa_kev",
            "tsunami_atom", "swpc_alerts", "swpc_scales", "who_don",
            "gdelt_artlist", "statuspage_rss", "faa_xml", "ioda_json",
            "eonet_json", "usgs_volcano",
        }
        assert expected == set(ALERT_PARSERS.keys())
