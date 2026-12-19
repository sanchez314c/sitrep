/* SITREP — Pure helper functions (no DOM, testable under Node) */

const REGIONS = [
  'NA', 'LATAM', 'EU', 'MENA', 'AFR',
  'SASIA', 'EASIA', 'SEASIA', 'OCEANIA', 'RU-CIS',
];

const CATEGORIES = [
  'conflict', 'terror', 'disaster_natural', 'weather', 'accident',
  'crime', 'politics', 'economy_markets', 'health', 'cyber',
  'tech', 'science', 'other',
];

const SEVERITY_NAMES = {
  1: 'Routine',
  2: 'Notable',
  3: 'Significant',
  4: 'Major',
  5: 'Extreme',
};

const LABEL_TEXT = {
  OFFICIAL: 'OFFICIAL',
  CONFIRMED: 'CONFIRMED',
  DEVELOPING: 'DEVELOPING',
  SINGLE_SOURCE: 'SINGLE SOURCE — unconfirmed',
  STATE_MEDIA_ONLY: 'STATE MEDIA ONLY',
  X_ONLY: 'X ONLY — unverified',
};

const LABEL_CLASS = {
  OFFICIAL: 'label-official',
  CONFIRMED: 'label-confirmed',
  DEVELOPING: 'label-developing',
  SINGLE_SOURCE: 'label-single',
  STATE_MEDIA_ONLY: 'label-state',
  X_ONLY: 'label-xonly',
};

/** Relative time string from a Unix epoch (seconds). */
function relativeTime(epochSec, nowSec) {
  const now = typeof nowSec === 'number' ? nowSec : Date.now() / 1000;
  const diff = Math.max(0, Math.floor(now - epochSec));
  if (diff < 60) return 'just now';
  if (diff < 3600) {
    const m = Math.floor(diff / 60);
    return m + 'm ago';
  }
  if (diff < 86400) {
    const h = Math.floor(diff / 3600);
    return h + 'h ago';
  }
  if (diff < 604800) {
    const d = Math.floor(diff / 86400);
    return d + 'd ago';
  }
  const w = Math.floor(diff / 604800);
  return w + 'w ago';
}

/** Returns true only for http: or https: URLs. */
function isUrlSafe(url) {
  if (typeof url !== 'string' || url.length === 0) return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

/** Human-readable label text for a cluster confirmation label. */
function labelText(label) {
  return LABEL_TEXT[label] || label || 'UNKNOWN';
}

/** CSS class for a cluster confirmation label chip. */
function labelClass(label) {
  return LABEL_CLASS[label] || 'label-unknown';
}

/** Human-readable severity name. */
function severityName(sev) {
  return SEVERITY_NAMES[sev] || 'Unknown';
}

/** CSS class for a severity level. */
function severityClass(sev) {
  const n = Number(sev);
  if (n >= 1 && n <= 5) return 'sev-' + n;
  return 'sev-1';
}

/**
 * Serialize a filters object to a URL hash string.
 * Returns '' when all filters are at defaults.
 */
function filtersToHash(f) {
  const parts = [];
  if (f.view) parts.push('view=' + encodeURIComponent(f.view));
  if (f.regions && f.regions.length > 0) parts.push('region=' + f.regions.join(','));
  if (f.category) parts.push('category=' + encodeURIComponent(f.category));
  if (f.minSources > 0) parts.push('min_sources=' + f.minSources);
  if (f.minSev > 1) parts.push('min_sev=' + f.minSev);
  if (f.hideState) parts.push('hide_state=1');
  if (f.hideXOnly) parts.push('hide_x=1');
  if (f.sort && f.sort !== 'rank') parts.push('sort=' + f.sort);
  if (f.q) parts.push('q=' + encodeURIComponent(f.q));
  return parts.length > 0 ? '#' + parts.join('&') : '';
}

/** Default filters object. */
function defaultFilters() {
  return {
    view: '',
    regions: [],
    category: '',
    minSources: 0,
    minSev: 1,
    hideState: false,
    hideXOnly: false,
    sort: 'rank',
    q: '',
  };
}

/** Parse a URL hash string into a filters object. */
function hashToFilters(hash) {
  const f = defaultFilters();
  if (typeof hash !== 'string' || hash.length === 0 || hash === '#') return f;
  const str = hash.startsWith('#') ? hash.slice(1) : hash;
  if (str.startsWith('/')) {
    f.view = str.slice(1);
    return f;
  }
  for (const segment of str.split('&')) {
    const eqIdx = segment.indexOf('=');
    if (eqIdx < 0) continue;
    const key = segment.slice(0, eqIdx);
    const val = segment.slice(eqIdx + 1);
    switch (key) {
      case 'view':
        f.view = decodeURIComponent(val);
        break;
      case 'region':
        f.regions = val ? val.split(',').filter(Boolean) : [];
        break;
      case 'category':
        f.category = decodeURIComponent(val);
        break;
      case 'min_sources':
        f.minSources = parseInt(val, 10) || 0;
        break;
      case 'min_sev':
        f.minSev = parseInt(val, 10) || 1;
        break;
      case 'hide_state':
        f.hideState = val === '1';
        break;
      case 'hide_x':
        f.hideXOnly = val === '1';
        break;
      case 'sort':
        f.sort = val || 'rank';
        break;
      case 'q':
        f.q = decodeURIComponent(val);
        break;
    }
  }
  return f;
}

/**
 * Returns display info for a label pill.
 * @returns {{ text: string, cls: string, badge?: string, badgeCls?: string }}
 */
function rankPillInfo(label, unverifiedHigh) {
  const info = { text: labelText(label), cls: labelClass(label) };
  if (unverifiedHigh) {
    info.badge = 'unverified, high-potential';
    info.badgeCls = 'badge-unverified-high';
  }
  return info;
}

/** Format a category slug for display. */
function categoryDisplay(cat) {
  if (!cat) return '';
  return cat.replace(/_/g, ' ').replace(/\b\w/g, function (c) { return c.toUpperCase(); });
}

export {
  REGIONS,
  CATEGORIES,
  SEVERITY_NAMES,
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
};
