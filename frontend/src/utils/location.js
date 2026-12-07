/**
 * Automatic Server-Resolved Approximate IP Location Utility for Askio.
 *
 * Uses the canonical location payload resolved server-side from the visitor's trusted IP
 * (MaxMind GeoLite2 City) during normal app initialization — never requests browser GPS
 * permissions or stores precise client coordinates.
 */

export const LOCATION_SOURCE = {
  IP_GEOLOCATION: 'ip_geolocation',
  USER_QUERY: 'user_query',
  UNAVAILABLE: 'unavailable'
};

let currentDetectedLocation = null;

export function normalizeCanonicalLocation(raw) {
  if (!raw || typeof raw !== 'object') {
    return buildUnavailableLocation();
  }
  const source = Object.values(LOCATION_SOURCE).includes(raw.source)
    ? raw.source
    : LOCATION_SOURCE.UNAVAILABLE;

  return {
    country: raw.country ? String(raw.country).trim() : null,
    country_code: raw.country_code ? String(raw.country_code).trim().toUpperCase() : null,
    state_or_region: raw.state_or_region ? String(raw.state_or_region).trim() : null,
    district: raw.district ? String(raw.district).trim() : null,
    city: raw.city ? String(raw.city).trim() : null,
    latitude: typeof raw.latitude === 'number' && Number.isFinite(raw.latitude) ? raw.latitude : null,
    longitude: typeof raw.longitude === 'number' && Number.isFinite(raw.longitude) ? raw.longitude : null,
    timezone: raw.timezone ? String(raw.timezone).trim() : null,
    accuracy_radius_km:
      typeof raw.accuracy_radius_km === 'number' && Number.isFinite(raw.accuracy_radius_km)
        ? raw.accuracy_radius_km
        : null,
    source,
    confidence: raw.confidence ? String(raw.confidence).trim() : 'unavailable',
    detected_at: raw.detected_at || new Date().toISOString()
  };
}

export function buildUnavailableLocation() {
  return {
    country: null,
    country_code: null,
    state_or_region: null,
    district: null,
    city: null,
    latitude: null,
    longitude: null,
    timezone: null,
    accuracy_radius_km: null,
    source: LOCATION_SOURCE.UNAVAILABLE,
    confidence: 'unavailable',
    detected_at: new Date().toISOString()
  };
}

export function setDetectedLocation(rawLocation) {
  if (!rawLocation || typeof rawLocation !== 'object') {
    currentDetectedLocation = buildUnavailableLocation();
    return currentDetectedLocation;
  }
  currentDetectedLocation = normalizeCanonicalLocation(rawLocation);
  return currentDetectedLocation;
}

export function getDetectedLocation() {
  return currentDetectedLocation;
}

export function clearCachedLocation() {
  currentDetectedLocation = null;
}

/**
 * Assemble lightweight real-time client metadata (timezone, local time, language) and attach
 * current approximate IP-derived location when available.
 */
export function getClientContext() {
  const now = new Date();
  const browserTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const timezone = currentDetectedLocation?.timezone || browserTimezone;
  const local_time = now.toLocaleString('en-US', {
    weekday: 'long',
    year: 'numeric',
    month: 'long',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    hour12: true
  });

  return {
    location: currentDetectedLocation,
    timezone,
    local_time,
    language: typeof navigator !== 'undefined' ? navigator.language : 'en-US'
  };
}
