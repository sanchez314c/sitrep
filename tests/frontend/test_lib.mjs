/**
 * SITREP — Frontend helper tests (Node 24 built-in test runner, no deps).
 * Run: node --test tests/frontend/test_lib.mjs
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';

import {
  relativeTime,
  isUrlSafe,
  labelText,
  labelClass,
  severityName,
  severityClass,
  filtersToHash,
  hashToFilters,
  defaultFilters,
  rankPillInfo,
  categoryDisplay,
} from '../../src/sitrep/static/lib.js';

/* ------------------------------------------------------------------ */
/*  relativeTime                                                       */
/* ------------------------------------------------------------------ */
describe('relativeTime', () => {
  const NOW = 1700000000;

  it('returns "just now" for < 60s', () => {
    assert.equal(relativeTime(NOW - 0, NOW), 'just now');
    assert.equal(relativeTime(NOW - 30, NOW), 'just now');
    assert.equal(relativeTime(NOW - 59, NOW), 'just now');
  });

  it('returns minutes for 60s..3599s', () => {
    assert.equal(relativeTime(NOW - 60, NOW), '1m ago');
    assert.equal(relativeTime(NOW - 120, NOW), '2m ago');
    assert.equal(relativeTime(NOW - 3599, NOW), '59m ago');
  });

  it('returns hours for 3600s..86399s', () => {
    assert.equal(relativeTime(NOW - 3600, NOW), '1h ago');
    assert.equal(relativeTime(NOW - 7200, NOW), '2h ago');
    assert.equal(relativeTime(NOW - 86399, NOW), '23h ago');
  });

  it('returns days for 86400s..604799s', () => {
    assert.equal(relativeTime(NOW - 86400, NOW), '1d ago');
    assert.equal(relativeTime(NOW - 172800, NOW), '2d ago');
    assert.equal(relativeTime(NOW - 604799, NOW), '6d ago');
  });

  it('returns weeks for >= 604800s', () => {
    assert.equal(relativeTime(NOW - 604800, NOW), '1w ago');
    assert.equal(relativeTime(NOW - 1209600, NOW), '2w ago');
  });

  it('handles future timestamps gracefully (clamps to 0)', () => {
    assert.equal(relativeTime(NOW + 100, NOW), 'just now');
  });

  it('uses Date.now() when nowSec omitted', () => {
    // Just verify it returns a string without throwing
    const result = relativeTime(Date.now() / 1000 - 120);
    assert.equal(typeof result, 'string');
    assert.ok(result.includes('ago') || result === 'just now');
  });
});

/* ------------------------------------------------------------------ */
/*  isUrlSafe                                                          */
/* ------------------------------------------------------------------ */
describe('isUrlSafe', () => {
  it('accepts http URLs', () => {
    assert.equal(isUrlSafe('http://example.com'), true);
    assert.equal(isUrlSafe('http://example.com/path?q=1'), true);
  });

  it('accepts https URLs', () => {
    assert.equal(isUrlSafe('https://news.bbc.co.uk/story'), true);
  });

  it('rejects javascript: URLs', () => {
    assert.equal(isUrlSafe('javascript:alert(1)'), false);
  });

  it('rejects data: URLs', () => {
    assert.equal(isUrlSafe('data:text/html,<script>alert(1)</script>'), false);
  });

  it('rejects ftp: URLs', () => {
    assert.equal(isUrlSafe('ftp://example.com/file'), false);
  });

  it('rejects empty/null/non-string', () => {
    assert.equal(isUrlSafe(''), false);
    assert.equal(isUrlSafe(null), false);
    assert.equal(isUrlSafe(undefined), false);
    assert.equal(isUrlSafe(42), false);
  });

  it('rejects malformed URLs', () => {
    assert.equal(isUrlSafe('not a url'), false);
    assert.equal(isUrlSafe('://missing-scheme'), false);
  });
});

/* ------------------------------------------------------------------ */
/*  labelText                                                          */
/* ------------------------------------------------------------------ */
describe('labelText', () => {
  it('maps all known labels', () => {
    assert.equal(labelText('OFFICIAL'), 'OFFICIAL');
    assert.equal(labelText('CONFIRMED'), 'CONFIRMED');
    assert.equal(labelText('DEVELOPING'), 'DEVELOPING');
    assert.equal(labelText('SINGLE_SOURCE'), 'SINGLE SOURCE — unconfirmed');
    assert.equal(labelText('STATE_MEDIA_ONLY'), 'STATE MEDIA ONLY');
    assert.equal(labelText('X_ONLY'), 'X ONLY — unverified');
  });

  it('returns input for unknown labels', () => {
    assert.equal(labelText('SOME_NEW_LABEL'), 'SOME_NEW_LABEL');
  });

  it('returns UNKNOWN for null/empty', () => {
    assert.equal(labelText(null), 'UNKNOWN');
    assert.equal(labelText(''), 'UNKNOWN');
    assert.equal(labelText(undefined), 'UNKNOWN');
  });
});

/* ------------------------------------------------------------------ */
/*  labelClass                                                         */
/* ------------------------------------------------------------------ */
describe('labelClass', () => {
  it('maps all known labels to CSS classes', () => {
    assert.equal(labelClass('OFFICIAL'), 'label-official');
    assert.equal(labelClass('CONFIRMED'), 'label-confirmed');
    assert.equal(labelClass('DEVELOPING'), 'label-developing');
    assert.equal(labelClass('SINGLE_SOURCE'), 'label-single');
    assert.equal(labelClass('STATE_MEDIA_ONLY'), 'label-state');
    assert.equal(labelClass('X_ONLY'), 'label-xonly');
  });

  it('returns label-unknown for unknown labels', () => {
    assert.equal(labelClass('BOGUS'), 'label-unknown');
    assert.equal(labelClass(null), 'label-unknown');
  });
});

/* ------------------------------------------------------------------ */
/*  severityName                                                       */
/* ------------------------------------------------------------------ */
describe('severityName', () => {
  it('maps all 5 levels', () => {
    assert.equal(severityName(1), 'Routine');
    assert.equal(severityName(2), 'Notable');
    assert.equal(severityName(3), 'Significant');
    assert.equal(severityName(4), 'Major');
    assert.equal(severityName(5), 'Extreme');
  });

  it('returns Unknown for out-of-range', () => {
    assert.equal(severityName(0), 'Unknown');
    assert.equal(severityName(6), 'Unknown');
    assert.equal(severityName(null), 'Unknown');
  });
});

/* ------------------------------------------------------------------ */
/*  severityClass                                                      */
/* ------------------------------------------------------------------ */
describe('severityClass', () => {
  it('maps valid levels to sev-N', () => {
    assert.equal(severityClass(1), 'sev-1');
    assert.equal(severityClass(2), 'sev-2');
    assert.equal(severityClass(3), 'sev-3');
    assert.equal(severityClass(4), 'sev-4');
    assert.equal(severityClass(5), 'sev-5');
  });

  it('defaults to sev-1 for invalid', () => {
    assert.equal(severityClass(0), 'sev-1');
    assert.equal(severityClass(99), 'sev-1');
    assert.equal(severityClass(null), 'sev-1');
    assert.equal(severityClass('abc'), 'sev-1');
  });

  it('handles string numbers', () => {
    assert.equal(severityClass('3'), 'sev-3');
  });
});

/* ------------------------------------------------------------------ */
/*  filtersToHash                                                      */
/* ------------------------------------------------------------------ */
describe('filtersToHash', () => {
  it('returns empty string for default filters', () => {
    assert.equal(filtersToHash(defaultFilters()), '');
  });

  it('serializes regions', () => {
    const f = defaultFilters();
    f.regions = ['NA', 'EU'];
    assert.equal(filtersToHash(f), '#region=NA,EU');
  });

  it('serializes category', () => {
    const f = defaultFilters();
    f.category = 'cyber';
    assert.equal(filtersToHash(f), '#category=cyber');
  });

  it('serializes minSources > 0', () => {
    const f = defaultFilters();
    f.minSources = 3;
    assert.equal(filtersToHash(f), '#min_sources=3');
  });

  it('serializes minSev > 1', () => {
    const f = defaultFilters();
    f.minSev = 3;
    assert.equal(filtersToHash(f), '#min_sev=3');
  });

  it('serializes boolean flags', () => {
    const f = defaultFilters();
    f.hideState = true;
    f.hideXOnly = true;
    const h = filtersToHash(f);
    assert.ok(h.includes('hide_state=1'));
    assert.ok(h.includes('hide_x=1'));
  });

  it('serializes non-default sort', () => {
    const f = defaultFilters();
    f.sort = 'severity';
    assert.equal(filtersToHash(f), '#sort=severity');
  });

  it('omits sort=rank (default)', () => {
    const f = defaultFilters();
    f.sort = 'rank';
    assert.equal(filtersToHash(f), '');
  });

  it('serializes search query with encoding', () => {
    const f = defaultFilters();
    f.q = 'earthquake peru';
    assert.equal(filtersToHash(f), '#q=earthquake%20peru');
  });

  it('combines multiple filters', () => {
    const f = defaultFilters();
    f.regions = ['MENA'];
    f.minSev = 2;
    f.hideState = true;
    const h = filtersToHash(f);
    assert.ok(h.startsWith('#'));
    assert.ok(h.includes('region=MENA'));
    assert.ok(h.includes('min_sev=2'));
    assert.ok(h.includes('hide_state=1'));
  });

  it('serializes view', () => {
    const f = defaultFilters();
    f.view = 'sources';
    assert.equal(filtersToHash(f), '#view=sources');
  });
});

/* ------------------------------------------------------------------ */
/*  hashToFilters                                                      */
/* ------------------------------------------------------------------ */
describe('hashToFilters', () => {
  it('returns defaults for empty hash', () => {
    const f = hashToFilters('');
    assert.deepEqual(f, defaultFilters());
  });

  it('returns defaults for bare #', () => {
    const f = hashToFilters('#');
    assert.deepEqual(f, defaultFilters());
  });

  it('parses view route #/sources', () => {
    const f = hashToFilters('#/sources');
    assert.equal(f.view, 'sources');
  });

  it('parses region', () => {
    const f = hashToFilters('#region=NA,EU,MENA');
    assert.deepEqual(f.regions, ['NA', 'EU', 'MENA']);
  });

  it('parses category', () => {
    const f = hashToFilters('#category=cyber');
    assert.equal(f.category, 'cyber');
  });

  it('parses min_sources', () => {
    const f = hashToFilters('#min_sources=5');
    assert.equal(f.minSources, 5);
  });

  it('parses min_sev', () => {
    const f = hashToFilters('#min_sev=3');
    assert.equal(f.minSev, 3);
  });

  it('parses hide flags', () => {
    const f = hashToFilters('#hide_state=1&hide_x=1');
    assert.equal(f.hideState, true);
    assert.equal(f.hideXOnly, true);
  });

  it('parses sort', () => {
    const f = hashToFilters('#sort=recent');
    assert.equal(f.sort, 'recent');
  });

  it('decodes search query', () => {
    const f = hashToFilters('#q=earthquake%20peru');
    assert.equal(f.q, 'earthquake peru');
  });

  it('handles combined filters', () => {
    const f = hashToFilters('#region=NA&min_sev=4&sort=severity&hide_state=1');
    assert.deepEqual(f.regions, ['NA']);
    assert.equal(f.minSev, 4);
    assert.equal(f.sort, 'severity');
    assert.equal(f.hideState, true);
    assert.equal(f.hideXOnly, false); // not present
  });

  it('round-trips through filtersToHash', () => {
    const original = defaultFilters();
    original.regions = ['EU', 'SASIA'];
    original.category = 'health';
    original.minSources = 2;
    original.minSev = 3;
    original.hideState = true;
    original.sort = 'recent';
    const hash = filtersToHash(original);
    const restored = hashToFilters(hash);
    assert.deepEqual(restored.regions, original.regions);
    assert.equal(restored.category, original.category);
    assert.equal(restored.minSources, original.minSources);
    assert.equal(restored.minSev, original.minSev);
    assert.equal(restored.hideState, original.hideState);
    assert.equal(restored.sort, original.sort);
  });

  it('ignores unknown keys', () => {
    const f = hashToFilters('#bogus=123&region=NA');
    assert.deepEqual(f.regions, ['NA']);
  });

  it('handles malformed numbers gracefully', () => {
    const f = hashToFilters('#min_sources=abc&min_sev=xyz');
    assert.equal(f.minSources, 0);
    assert.equal(f.minSev, 1);
  });

  it('handles empty region list', () => {
    const f = hashToFilters('#region=');
    assert.deepEqual(f.regions, []);
  });
});

/* ------------------------------------------------------------------ */
/*  rankPillInfo                                                       */
/* ------------------------------------------------------------------ */
describe('rankPillInfo', () => {
  it('returns text and class for a known label', () => {
    const info = rankPillInfo('CONFIRMED', false);
    assert.equal(info.text, 'CONFIRMED');
    assert.equal(info.cls, 'label-confirmed');
    assert.equal(info.badge, undefined);
  });

  it('adds unverified badge when flagged', () => {
    const info = rankPillInfo('DEVELOPING', true);
    assert.equal(info.text, 'DEVELOPING');
    assert.equal(info.badge, 'unverified, high-potential');
    assert.equal(info.badgeCls, 'badge-unverified-high');
  });

  it('handles null label', () => {
    const info = rankPillInfo(null, false);
    assert.equal(info.text, 'UNKNOWN');
    assert.equal(info.cls, 'label-unknown');
  });

  it('handles SINGLE_SOURCE with unverified badge', () => {
    const info = rankPillInfo('SINGLE_SOURCE', true);
    assert.equal(info.text, 'SINGLE SOURCE — unconfirmed');
    assert.equal(info.cls, 'label-single');
    assert.equal(info.badge, 'unverified, high-potential');
  });
});

/* ------------------------------------------------------------------ */
/*  categoryDisplay                                                    */
/* ------------------------------------------------------------------ */
describe('categoryDisplay', () => {
  it('formats snake_case to Title Case', () => {
    assert.equal(categoryDisplay('disaster_natural'), 'Disaster Natural');
    assert.equal(categoryDisplay('economy_markets'), 'Economy Markets');
  });

  it('capitalizes single word', () => {
    assert.equal(categoryDisplay('cyber'), 'Cyber');
    assert.equal(categoryDisplay('health'), 'Health');
  });

  it('returns empty for null/empty', () => {
    assert.equal(categoryDisplay(''), '');
    assert.equal(categoryDisplay(null), '');
    assert.equal(categoryDisplay(undefined), '');
  });
});
