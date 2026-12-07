import { describe, it, expect, beforeEach } from 'vitest';
import {
  LOCATION_SOURCE,
  buildUnavailableLocation,
  setDetectedLocation,
  getDetectedLocation,
  clearCachedLocation,
  getClientContext
} from '../utils/location';
import locationSourceCode from '../utils/location.js?raw';

describe('Automatic approximate IP location client context', () => {
  beforeEach(() => {
    clearCachedLocation();
  });

  it('never invokes navigator.geolocation.getCurrentPosition or watchPosition', () => {
    expect(locationSourceCode).not.toMatch(/navigator\.geolocation/);
    expect(locationSourceCode).not.toMatch(/getCurrentPosition|watchPosition/);
  });

  it('stores server-resolved canonical GeoLite2 location without popups or manual configuration', () => {
    const stored = setDetectedLocation({
      country: 'India',
      country_code: 'in',
      state_or_region: 'Gujarat',
      district: null,
      city: 'Ahmedabad',
      latitude: 23.0258,
      longitude: 72.5873,
      timezone: 'Asia/Kolkata',
      accuracy_radius_km: 20,
      source: 'ip_geolocation',
      confidence: 'medium',
      detected_at: '2026-12-07T07:30:00Z'
    });

    expect(stored.country_code).toBe('IN');
    expect(stored.city).toBe('Ahmedabad');
    expect(stored.state_or_region).toBe('Gujarat');
    expect(stored.district).toBeNull();
    expect(stored.source).toBe(LOCATION_SOURCE.IP_GEOLOCATION);

    const ctx = getClientContext();
    expect(ctx.location).toEqual(getDetectedLocation());
    expect(ctx.timezone).toBe('Asia/Kolkata');
  });

  it('normalizes unavailable or malformed backend location payloads safely', () => {
    const fallback = setDetectedLocation(null);
    expect(fallback.source).toBe(LOCATION_SOURCE.UNAVAILABLE);
    expect(fallback.city).toBeNull();

    const empty = buildUnavailableLocation();
    expect(empty.source).toBe(LOCATION_SOURCE.UNAVAILABLE);
    expect(empty.confidence).toBe('unavailable');
  });
});
