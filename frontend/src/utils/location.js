/**
 * Precision-First Browser Geolocation, Quality Assessment, and Manual Location Utility for Askio
 */

import { getApiBaseUrl } from '../services/chatService';

const LOCATION_GRANTED_KEY = 'askio_location_granted';
const MANUAL_LOCATION_KEY = 'askio_manual_location';
const COARSE_GPS_ACCURACY_M = 2000;
const REFINE_THRESHOLD_M = 500;
const REVERSE_CACHE_TTL_MS = 30 * 60 * 1000;

const SUBDISTRICT_DESC_RE = /\b(?:taluka|tehsil|tahsil|mandal|sub-?district|block|circle)\b/i;
const GENUINE_SETTLEMENT_DESC_RE = /\b(?:city|town|village|municipality|municipal corporation|metropolis|capital)\b/i;
const DISTRICT_SUFFIX_RE = /\s+(?:urban\s+|rural\s+|suburban\s+|metropolitan\s+)?district$/i;

export const LOCATION_STATUS = {
  AUTO_DETECTED: 'AUTO_DETECTED',
  MANUALLY_SELECTED: 'MANUALLY_SELECTED',
  IP_ESTIMATED: 'IP_ESTIMATED',
  LOCATION_UNAVAILABLE: 'LOCATION_UNAVAILABLE'
};

let latestGpsLocation = null;
let latestIpLocation = null;
let lastDeniedError = null;
let activeRequestSeq = 0;
let activeFetchController = null;

// Client-side label cache keyed by rounded coordinates (3 decimal places, ~110m)
const reverseLabelCache = new Map();

function stripDistrictSuffix(name) {
  return String(name || '')
    .trim()
    .replace(DISTRICT_SUFFIX_RE, '')
    .trim();
}

export function isValidCoordinates(lat, lon) {
  if (lat == null || lon == null) return false;
  const latN = Number(lat);
  const lonN = Number(lon);
  if (!Number.isFinite(latN) || !Number.isFinite(lonN)) return false;
  if (latN < -90 || latN > 90 || lonN < -180 || lonN > 180) return false;
  if (Math.abs(latN) < 1e-6 && Math.abs(lonN) < 1e-6) return false;
  return true;
}

export function classifyGpsAccuracy(accuracyM) {
  if (typeof accuracyM !== 'number' || !Number.isFinite(accuracyM) || accuracyM < 0) {
    return 'unknown';
  }
  if (accuracyM <= 25) return 'excellent';
  if (accuracyM <= 100) return 'good';
  if (accuracyM <= 500) return 'moderate';
  if (accuracyM <= 2000) return 'low';
  return 'very_low';
}

export function buildLocationRecord(fields = {}) {
  const source = ['gps', 'ip', 'manual'].includes(fields.source) ? fields.source : 'unavailable';
  const coordsValid = isValidCoordinates(fields.latitude, fields.longitude);
  const accuracyM =
    typeof fields.accuracy_m === 'number' && Number.isFinite(fields.accuracy_m) && fields.accuracy_m >= 0
      ? Math.round(fields.accuracy_m * 10) / 10
      : typeof fields.accuracy === 'number' && Number.isFinite(fields.accuracy) && fields.accuracy >= 0
        ? Math.round(fields.accuracy * 10) / 10
        : null;

  const geocodingConfidence = ['high', 'medium', 'low'].includes(fields.geocoding_confidence)
    ? fields.geocoding_confidence
    : 'medium';

  let status = LOCATION_STATUS.LOCATION_UNAVAILABLE;
  let accuracyQuality = 'unavailable';
  let confidence = 'low';

  if (source === 'manual' && coordsValid) {
    status = LOCATION_STATUS.MANUALLY_SELECTED;
    accuracyQuality = 'user_selected';
    confidence = 'medium';
  } else if (source === 'ip' && coordsValid) {
    status = LOCATION_STATUS.IP_ESTIMATED;
    accuracyQuality = 'approximate_ip';
    confidence = 'low';
  } else if (source === 'gps' && coordsValid) {
    status = LOCATION_STATUS.AUTO_DETECTED;
    accuracyQuality = classifyGpsAccuracy(accuracyM);
    if (accuracyQuality === 'very_low' || accuracyQuality === 'low' || accuracyQuality === 'unknown' || geocodingConfidence === 'low') {
      confidence = 'low';
    } else if (accuracyQuality === 'moderate' || geocodingConfidence === 'medium') {
      confidence = 'medium';
    } else {
      confidence = 'high';
    }
  }

  return {
    latitude: coordsValid ? Number(Number(fields.latitude).toFixed(6)) : null,
    longitude: coordsValid ? Number(Number(fields.longitude).toFixed(6)) : null,
    accuracy_m: accuracyM,
    altitude: typeof fields.altitude === 'number' && Number.isFinite(fields.altitude) ? fields.altitude : null,
    altitude_accuracy_m:
      typeof fields.altitude_accuracy_m === 'number' && Number.isFinite(fields.altitude_accuracy_m)
        ? fields.altitude_accuracy_m
        : null,
    heading: typeof fields.heading === 'number' && Number.isFinite(fields.heading) ? fields.heading : null,
    speed: typeof fields.speed === 'number' && Number.isFinite(fields.speed) ? fields.speed : null,
    locality: fields.locality ? String(fields.locality).trim() : null,
    neighbourhood: fields.neighbourhood ? String(fields.neighbourhood).trim() : null,
    subdistrict: fields.subdistrict ? String(fields.subdistrict).trim() : null,
    city: String(fields.city || '').trim(),
    district: fields.district ? stripDistrictSuffix(fields.district) || null : null,
    state: fields.state ? String(fields.state).trim() : null,
    country: fields.country ? String(fields.country).trim() : null,
    country_code: fields.country_code ? String(fields.country_code).trim().toUpperCase() : null,
    postal_code: fields.postal_code ? String(fields.postal_code).trim() : null,
    timezone: fields.timezone ? String(fields.timezone).trim() : null,
    source: status === LOCATION_STATUS.LOCATION_UNAVAILABLE ? 'unavailable' : source,
    status,
    accuracy_quality: accuracyQuality,
    geocoding_confidence: geocodingConfidence,
    confidence,
    timestamp: fields.timestamp || new Date().toISOString(),
    is_stale_fallback: Boolean(fields.is_stale_fallback)
  };
}

/**
 * Local BigDataCloud fallback parser (used only if backend /api/location/resolve is unreachable).
 */
export function resolveLocationFromBigDataCloud(
  data,
  latitude,
  longitude,
  accuracyM = null,
  source = 'gps'
) {
  if (!data || typeof data !== 'object') {
    return buildLocationRecord({ latitude, longitude, accuracy_m: accuracyM, source });
  }

  const adminItems = Array.isArray(data?.localityInfo?.administrative)
    ? data.localityInfo.administrative.filter((item) => item && typeof item === 'object')
    : [];

  const districtItem = adminItems.find(
    (item) =>
      item.adminLevel === 5 || String(item.description || '').toLowerCase().includes('district')
  );
  const district = stripDistrictSuffix(districtItem?.name || '') || null;

  const rawCity = String(data.city || '').trim();
  const rawLocality = String(data.locality || '').trim();
  const state = String(data.principalSubdivision || '').trim() || null;
  const country = String(data.countryName || '').trim() || null;

  const cityAdmins = adminItems.filter(
    (item) => String(item.name || '').trim().toLowerCase() === rawCity.toLowerCase()
  );
  const isGenuineSettlement =
    Boolean(rawCity) &&
    cityAdmins.some(
      (item) =>
        GENUINE_SETTLEMENT_DESC_RE.test(String(item.description || '')) &&
        !SUBDISTRICT_DESC_RE.test(String(item.description || ''))
    );
  const isSubdistrictLabel =
    Boolean(rawCity) &&
    !isGenuineSettlement &&
    (SUBDISTRICT_DESC_RE.test(rawCity) ||
      cityAdmins.some((item) => SUBDISTRICT_DESC_RE.test(String(item.description || ''))));

  const subdistrict =
    (isSubdistrictLabel ? rawCity : '') ||
    adminItems.find(
      (item) =>
        item.adminLevel === 6 && SUBDISTRICT_DESC_RE.test(String(item.description || ''))
    )?.name ||
    null;

  const locality = rawLocality || rawCity || null;
  const isCoarseGps =
    accuracyM == null ||
    (typeof accuracyM === 'number' && Number.isFinite(accuracyM) && accuracyM > COARSE_GPS_ACCURACY_M);

  let resolvedCity = '';
  let geocodingConfidence = 'medium';

  if (rawCity && !isSubdistrictLabel) {
    const hasLevel6Subdistrict = adminItems.some(
      (item) => item.adminLevel === 6 && SUBDISTRICT_DESC_RE.test(String(item.description || ''))
    );
    if (
      district &&
      rawLocality &&
      rawLocality.toLowerCase() === district.toLowerCase() &&
      rawCity.toLowerCase() !== district.toLowerCase() &&
      hasLevel6Subdistrict
    ) {
      resolvedCity = district;
      geocodingConfidence = 'medium';
    } else {
      resolvedCity = stripDistrictSuffix(rawCity) || rawCity;
      geocodingConfidence = 'high';
    }
  } else if (district && rawLocality && rawLocality.toLowerCase() === district.toLowerCase()) {
    resolvedCity = district;
    geocodingConfidence = 'medium';
  } else if (isSubdistrictLabel && district && isCoarseGps) {
    resolvedCity = district;
    geocodingConfidence = 'low';
  } else {
    resolvedCity = stripDistrictSuffix(rawCity) || rawLocality || district || state || '';
    geocodingConfidence = resolvedCity ? 'medium' : 'low';
  }

  return buildLocationRecord({
    latitude,
    longitude,
    accuracy_m: accuracyM,
    locality,
    subdistrict,
    city: resolvedCity,
    district,
    state,
    country,
    country_code: data.countryCode || null,
    postal_code: data.postcode || null,
    source,
    geocoding_confidence: geocodingConfidence
  });
}

export function getStoredManualLocation() {
  if (typeof window === 'undefined') return null;
  try {
    const raw = localStorage.getItem(MANUAL_LOCATION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    const record = buildLocationRecord({ ...parsed, source: 'manual', accuracy_m: null });
    if (record.status === LOCATION_STATUS.MANUALLY_SELECTED && record.city) {
      return record;
    }
  } catch {}
  return null;
}

export function setManualLocation(loc) {
  if (!loc || !isValidCoordinates(loc.latitude, loc.longitude) || !String(loc.city || '').trim()) {
    return null;
  }
  activeRequestSeq += 1;
  if (activeFetchController) {
    activeFetchController.abort();
    activeFetchController = null;
  }
  const entry = buildLocationRecord({
    latitude: loc.latitude,
    longitude: loc.longitude,
    locality: loc.locality || null,
    city: String(loc.city).trim(),
    district: loc.district || null,
    state: loc.state || loc.admin1 || null,
    country: loc.country || null,
    country_code: loc.country_code || null,
    timezone: loc.timezone || null,
    accuracy_m: null,
    source: 'manual',
    geocoding_confidence: 'high',
    timestamp: new Date().toISOString()
  });
  if (entry.status !== LOCATION_STATUS.MANUALLY_SELECTED) return null;
  try {
    localStorage.setItem(MANUAL_LOCATION_KEY, JSON.stringify(entry));
  } catch {}
  return entry;
}

export function clearManualLocation() {
  try {
    localStorage.removeItem(MANUAL_LOCATION_KEY);
  } catch {}
}

export function clearCachedLocation() {
  latestGpsLocation = null;
  latestIpLocation = null;
  lastDeniedError = null;
  reverseLabelCache.clear();
  activeRequestSeq += 1;
  if (activeFetchController) {
    activeFetchController.abort();
    activeFetchController = null;
  }
}

export function getLocationPermissionStatus() {
  if (lastDeniedError) return 'denied';
  try {
    if (typeof window !== 'undefined' && localStorage.getItem(LOCATION_GRANTED_KEY) === 'false') {
      return 'denied';
    }
  } catch {}
  return 'prompt';
}

export async function searchCities(query) {
  const q = String(query || '').trim();
  if (q.length < 2) return [];
  const resp = await fetch(`${getApiBaseUrl()}/api/location/search?q=${encodeURIComponent(q)}`, {
    method: 'GET',
    headers: { Accept: 'application/json' }
  });
  if (!resp.ok) {
    throw new Error('Could not search cities right now.');
  }
  const data = await resp.json();
  return Array.isArray(data?.results) ? data.results : [];
}

function nextAbortSignal() {
  if (activeFetchController) {
    activeFetchController.abort();
  }
  activeFetchController = new AbortController();
  return activeFetchController.signal;
}

async function resolveCoordsToLocation(pos, signal) {
  const { latitude, longitude, accuracy, altitude, altitudeAccuracy, heading, speed } = pos.coords;
  const accuracyM = typeof accuracy === 'number' && Number.isFinite(accuracy) ? accuracy : null;
  const timestampIso =
    typeof pos.timestamp === 'number' && Number.isFinite(pos.timestamp)
      ? new Date(pos.timestamp).toISOString()
      : new Date().toISOString();

  const cacheKey = `${latitude.toFixed(3)},${longitude.toFixed(3)}`;
  const cachedEntry = reverseLabelCache.get(cacheKey);
  if (cachedEntry && Date.now() - cachedEntry.cachedAt < REVERSE_CACHE_TTL_MS) {
    return buildLocationRecord({
      ...cachedEntry.data,
      latitude,
      longitude,
      accuracy_m: accuracyM,
      altitude,
      altitude_accuracy_m: altitudeAccuracy,
      heading,
      speed,
      source: 'gps',
      timestamp: timestampIso
    });
  }

  let resolved = null;
  try {
    const params = new URLSearchParams({
      lat: String(latitude),
      lon: String(longitude)
    });
    if (accuracyM != null) params.set('accuracy_m', String(accuracyM));
    const backendResp = await fetch(`${getApiBaseUrl()}/api/location/resolve?${params.toString()}`, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      signal
    });
    if (backendResp.ok) {
      const data = await backendResp.json();
      if (data && data.city) {
        resolved = buildLocationRecord({
          ...data,
          latitude,
          longitude,
          accuracy_m: accuracyM,
          altitude,
          altitude_accuracy_m: altitudeAccuracy,
          heading,
          speed,
          source: 'gps',
          timestamp: timestampIso
        });
      }
    }
  } catch (err) {
    if (err?.name === 'AbortError') throw err;
  }

  if (!resolved || !resolved.city) {
    try {
      const bdcResp = await fetch(
        `https://api.bigdatacloud.net/data/reverse-geocode-client?latitude=${latitude}&longitude=${longitude}&localityLanguage=en`,
        { signal }
      );
      if (bdcResp.ok) {
        const bdcJson = await bdcResp.json();
        resolved = resolveLocationFromBigDataCloud(bdcJson, latitude, longitude, accuracyM, 'gps');
        resolved.altitude = altitude ?? null;
        resolved.altitude_accuracy_m = altitudeAccuracy ?? null;
        resolved.heading = heading ?? null;
        resolved.speed = speed ?? null;
        resolved.timestamp = timestampIso;
      }
    } catch (err) {
      if (err?.name === 'AbortError') throw err;
    }
  }

  if (!resolved) {
    resolved = buildLocationRecord({
      latitude,
      longitude,
      accuracy_m: accuracyM,
      altitude,
      altitude_accuracy_m: altitudeAccuracy,
      heading,
      speed,
      city: '',
      source: 'gps',
      geocoding_confidence: 'low',
      timestamp: timestampIso
    });
  }

  if (resolved.city) {
    reverseLabelCache.set(cacheKey, { cachedAt: Date.now(), data: resolved });
  }
  return resolved;
}

async function resolveIpEstimate(signal) {
  try {
    const resp = await fetch(`${getApiBaseUrl()}/api/location/resolve`, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      signal
    });
    if (!resp.ok) return null;
    const data = await resp.json();
    if (data && isValidCoordinates(data.latitude, data.longitude) && data.source === 'ip') {
      return buildLocationRecord({ ...data, source: 'ip' });
    }
  } catch (err) {
    if (err?.name === 'AbortError') throw err;
  }
  return null;
}

function getCurrentPositionOnce(options) {
  return new Promise((resolve, reject) => {
    navigator.geolocation.getCurrentPosition(resolve, reject, options);
  });
}

function hasReliableGpsReading(loc) {
  return Boolean(
    loc &&
      loc.source === 'gps' &&
      isValidCoordinates(loc.latitude, loc.longitude) &&
      (loc.accuracy_m == null || loc.accuracy_m <= COARSE_GPS_ACCURACY_M)
  );
}

/**
 * Controlled precision-first GPS acquisition:
 * - Uses enableHighAccuracy: true and maximumAge: 0 during explicit refresh.
 * - Performs at most ONE controlled second refinement attempt if initial accuracy > 500 m.
 * - Preserves last reliable GPS without downgrading silently to IP.
 * - Never overwrites an active manual selection (updates sensor reading cleanly in background).
 */
export async function requestBrowserLocation(options = {}) {
  const { forceFresh = false, timeoutMs = 8000, onStatusChange } = options || {};
  const mySeq = ++activeRequestSeq;
  const signal = nextAbortSignal();

  if (typeof window === 'undefined' || !navigator.geolocation) {
    if (forceFresh && !getStoredManualLocation() && !hasReliableGpsReading(latestGpsLocation)) {
      const ipEst = await resolveIpEstimate(signal).catch(() => null);
      if (mySeq === activeRequestSeq && ipEst) {
        latestIpLocation = ipEst;
        return getStoredManualLocation() || ipEst;
      }
    }
    return getStoredManualLocation() || getActiveDetectedLocation() || null;
  }

  onStatusChange?.('detecting');

  try {
    const firstPos = await getCurrentPositionOnce({
      enableHighAccuracy: true,
      timeout: timeoutMs,
      maximumAge: forceFresh ? 0 : 120000
    });
    if (mySeq !== activeRequestSeq) return getClientContext().location;

    let bestPos = firstPos;
    const firstAcc = firstPos?.coords?.accuracy;

    // Limited second refinement attempt only when explicit refresh returned coarse accuracy (> 500 m)
    if (forceFresh && typeof firstAcc === 'number' && firstAcc > REFINE_THRESHOLD_M) {
      onStatusChange?.('refining');
      try {
        const secondPos = await getCurrentPositionOnce({
          enableHighAccuracy: true,
          timeout: Math.min(6000, timeoutMs),
          maximumAge: 0
        });
        if (mySeq !== activeRequestSeq) return getClientContext().location;
        const secondAcc = secondPos?.coords?.accuracy;
        if (typeof secondAcc === 'number' && secondAcc < firstAcc) {
          bestPos = secondPos;
        }
      } catch {
        // Keep first valid GPS fix if refinement times out
      }
    }

    const resolvedGps = await resolveCoordsToLocation(bestPos, signal);
    if (mySeq !== activeRequestSeq) return getClientContext().location;

    lastDeniedError = null;
    latestGpsLocation = resolvedGps;
    try {
      localStorage.setItem(LOCATION_GRANTED_KEY, 'true');
    } catch {}

    // Manual override remains authoritative if active until explicitly reset
    return getStoredManualLocation() || resolvedGps;
  } catch (err) {
    if (mySeq !== activeRequestSeq) return getClientContext().location;
    console.warn('Browser location access denied or unavailable:', err?.message || err);

    if (err?.code === 1) {
      lastDeniedError = err;
      try {
        localStorage.setItem(LOCATION_GRANTED_KEY, 'false');
      } catch {}
    }

    // Preserve last reliable GPS reading cleanly as stale fallback instead of overwriting with IP
    if (hasReliableGpsReading(latestGpsLocation)) {
      latestGpsLocation = { ...latestGpsLocation, is_stale_fallback: true };
      return getStoredManualLocation() || latestGpsLocation;
    }

    // Only attempt IP-based estimate when manual override isn't set and GPS truly failed/unavailable
    if (!getStoredManualLocation() && (forceFresh || err?.code !== 1)) {
      const ipEst = await resolveIpEstimate(signal).catch(() => null);
      if (mySeq === activeRequestSeq && ipEst) {
        latestIpLocation = ipEst;
        return ipEst;
      }
    }

    return getStoredManualLocation() || null;
  }
}

export function getActiveDetectedLocation() {
  if (latestGpsLocation) return latestGpsLocation;
  if (latestIpLocation) return latestIpLocation;
  return null;
}

/**
 * Restores manual city override cleanly across reloads; otherwise silently refreshes
 * GPS only if permission was already granted previously.
 */
export function initLocationIfGranted() {
  const manual = getStoredManualLocation();
  if (manual) {
    return Promise.resolve(manual);
  }
  try {
    if (typeof window !== 'undefined' && localStorage.getItem(LOCATION_GRANTED_KEY) === 'true') {
      return requestBrowserLocation({ forceFresh: false });
    }
  } catch {}
  return Promise.resolve(null);
}

/**
 * Clears manual selection and resumes automatic GPS detection (preferring fresh GPS).
 */
export async function resetToAutoLocation(options = {}) {
  clearManualLocation();
  // If we already refreshed GPS in the background while manual was active, promote fresh GPS
  // or run a fresh GPS detection cycle cleanly.
  return requestBrowserLocation({ forceFresh: true, ...options });
}

/**
 * Assembles one centralized real-time client metadata context consumed across UI, chat, and tools.
 */
export function getClientContext() {
  const now = new Date();
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const local_time = now.toLocaleString('en-US', {
    weekday: 'long',
    year: 'numeric',
    month: 'long',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    hour12: true
  });

  const activeLocation = getStoredManualLocation() || latestGpsLocation || latestIpLocation || null;

  return {
    location: activeLocation,
    timezone,
    local_time,
    language: typeof navigator !== 'undefined' ? navigator.language : 'en-US'
  };
}

export function isLocationEnabled() {
  return Boolean(getStoredManualLocation() || latestGpsLocation || latestIpLocation);
}
