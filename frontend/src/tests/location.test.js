import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
  LOCATION_STATUS,
  classifyGpsAccuracy,
  isValidCoordinates,
  resolveLocationFromBigDataCloud,
  setManualLocation,
  getStoredManualLocation,
  clearManualLocation,
  clearCachedLocation,
  requestBrowserLocation,
  initLocationIfGranted,
  resetToAutoLocation,
  getLocationPermissionStatus,
  getClientContext
} from '../utils/location';

describe('Precision-first location engine (accuracy, hierarchy, fallback, manual, concurrency)', () => {
  const originalGeolocation = navigator.geolocation;

  beforeEach(() => {
    localStorage.clear();
    clearManualLocation();
    clearCachedLocation();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: originalGeolocation
    });
  });

  it('classifies GPS accuracy tiers and validates coordinate bounds properly', () => {
    expect(classifyGpsAccuracy(12)).toBe('excellent');
    expect(classifyGpsAccuracy(80)).toBe('good');
    expect(classifyGpsAccuracy(250)).toBe('moderate');
    expect(classifyGpsAccuracy(1400)).toBe('low');
    expect(classifyGpsAccuracy(9500)).toBe('very_low');

    expect(isValidCoordinates(23.02, 72.57)).toBe(true);
    expect(isValidCoordinates(0, 0)).toBe(false);
    expect(isValidCoordinates(95, 72)).toBe(false);
    expect(isValidCoordinates(NaN, 72)).toBe(false);
    expect(setManualLocation({ latitude: 95, longitude: 72, city: 'Invalid' })).toBeNull();
  });

  it('keeps Daskroi locality and Ahmedabad district separate; distinguishes coarse vs high-accuracy outside city', () => {
    const bdcDaskroi = {
      city: 'Daskroi',
      locality: 'Daskroi',
      principalSubdivision: 'Gujarat',
      countryName: 'India',
      localityInfo: {
        administrative: [
          { name: 'Gujarat', adminLevel: 4, description: 'state of India' },
          { name: 'Ahmedabad district', adminLevel: 5, description: 'district of Gujarat' },
          { name: 'Daskroi', adminLevel: 6, description: 'Taluka in Ahmedabad district, Gujarat, India' }
        ]
      }
    };

    const coarse = resolveLocationFromBigDataCloud(bdcDaskroi, 22.96, 72.67, 15000, 'gps');
    expect(coarse.city).toBe('Ahmedabad');
    expect(coarse.locality).toBe('Daskroi');
    expect(coarse.district).toBe('Ahmedabad');
    expect(coarse.accuracy_quality).toBe('very_low');
    expect(coarse.confidence).toBe('low');
    expect(coarse.status).toBe(LOCATION_STATUS.AUTO_DETECTED);

    const preciseOutside = resolveLocationFromBigDataCloud(bdcDaskroi, 22.89, 72.6, 30, 'gps');
    expect(preciseOutside.locality).toBe('Daskroi');
    expect(preciseOutside.city).toBe('Daskroi');
    expect(preciseOutside.district).toBe('Ahmedabad');
    expect(preciseOutside.accuracy_quality).toBe('good');
  });

  it('runs controlled second refinement attempt when initial GPS accuracy is coarse (>500m)', async () => {
    const phases = [];
    const getCurrentPosition = vi
      .fn()
      .mockImplementationOnce((ok, _err, opts) => {
        expect(opts.enableHighAccuracy).toBe(true);
        expect(opts.maximumAge).toBe(0);
        ok({ coords: { latitude: 23.01, longitude: 72.55, accuracy: 1800 }, timestamp: Date.now() });
      })
      .mockImplementationOnce((ok, _err, opts) => {
        expect(opts.enableHighAccuracy).toBe(true);
        expect(opts.maximumAge).toBe(0);
        ok({ coords: { latitude: 23.0225, longitude: 72.5714, accuracy: 22 }, timestamp: Date.now() });
      });

    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: { getCurrentPosition }
    });

    global.fetch = vi.fn().mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        latitude: 23.0225,
        longitude: 72.5714,
        accuracy_m: 22,
        locality: 'Navrangpura',
        city: 'Ahmedabad',
        district: 'Ahmedabad',
        state: 'Gujarat',
        country: 'India',
        source: 'gps',
        geocoding_confidence: 'high'
      })
    });

    const result = await requestBrowserLocation({
      forceFresh: true,
      onStatusChange: (p) => phases.push(p)
    });

    expect(phases).toEqual(['detecting', 'refining']);
    expect(getCurrentPosition).toHaveBeenCalledTimes(2);
    expect(result.accuracy_m).toBe(22);
    expect(result.accuracy_quality).toBe('excellent');
    expect(result.city).toBe('Ahmedabad');
    expect(result.locality).toBe('Navrangpura');
  });

  it('preserves reliable GPS on timeout/failure instead of downgrading to IP; uses IP only when GPS unavailable', async () => {
    const mockFetch = vi.fn();
    global.fetch = mockFetch;

    const getCurrentPosition = vi.fn((ok) => {
      ok({ coords: { latitude: 23.0225, longitude: 72.5714, accuracy: 25 }, timestamp: Date.now() });
    });
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: { getCurrentPosition }
    });

    mockFetch.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        city: 'Ahmedabad',
        locality: 'Sabarmati',
        district: 'Ahmedabad',
        state: 'Gujarat',
        country: 'India',
        geocoding_confidence: 'high'
      })
    });

    await requestBrowserLocation({ forceFresh: true });

    // Timeout on next refresh preserves prior GPS as stale fallback without calling IP!
    getCurrentPosition.mockImplementationOnce((_ok, errCb) => errCb({ code: 3, message: 'Timeout' }));
    const fallback = await requestBrowserLocation({ forceFresh: true });
    expect(fallback.status).toBe(LOCATION_STATUS.AUTO_DETECTED);
    expect(fallback.is_stale_fallback).toBe(true);
    expect(fallback.city).toBe('Ahmedabad');
    expect(mockFetch).toHaveBeenCalledTimes(1);

    // Without GPS cache: permission denied sets denied status cleanly; IP fallback marks IP_ESTIMATED
    clearCachedLocation();
    getCurrentPosition.mockImplementationOnce((_ok, errCb) => errCb({ code: 1, message: 'User denied Geolocation' }));
    mockFetch.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        latitude: 23.0258,
        longitude: 72.5873,
        city: 'Ahmedabad',
        state: 'Gujarat',
        country: 'India',
        source: 'ip',
        status: LOCATION_STATUS.IP_ESTIMATED
      })
    });

    const ipEst = await requestBrowserLocation({ forceFresh: true });
    expect(getLocationPermissionStatus()).toBe('denied');
    expect(ipEst.status).toBe(LOCATION_STATUS.IP_ESTIMATED);
    expect(ipEst.confidence).toBe('low');
  });

  it('preserves manual selection across reloads and GPS refreshes until explicit Reset resumes auto-detect', async () => {
    setManualLocation({
      latitude: 23.0258,
      longitude: 72.5873,
      locality: 'Ahmedabad',
      city: 'Ahmedabad',
      district: 'Ahmedabad',
      state: 'Gujarat',
      country: 'India'
    });

    // Reload simulation: clear in-memory variables, keep localStorage
    clearCachedLocation();
    const afterReload = await initLocationIfGranted();
    expect(afterReload.status).toBe(LOCATION_STATUS.MANUALLY_SELECTED);
    expect(afterReload.city).toBe('Ahmedabad');

    // Refresh GPS while manual selection is active: manual MUST remain active!
    const getCurrentPosition = vi.fn((ok) => {
      ok({ coords: { latitude: 22.99, longitude: 72.38, accuracy: 20 }, timestamp: Date.now() });
    });
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: { getCurrentPosition }
    });
    global.fetch = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ city: 'Sanand', locality: 'Sanand', district: 'Ahmedabad', source: 'gps' })
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ city: 'Sanand', locality: 'Sanand', district: 'Ahmedabad', source: 'gps' })
      });

    const duringManual = await requestBrowserLocation({ forceFresh: true });
    expect(duringManual.status).toBe(LOCATION_STATUS.MANUALLY_SELECTED);
    expect(duringManual.city).toBe('Ahmedabad');
    expect(getClientContext().location.status).toBe(LOCATION_STATUS.MANUALLY_SELECTED);

    // Explicit Reset clears manual override and resumes live AUTO_DETECTED GPS
    const afterReset = await resetToAutoLocation();
    expect(getStoredManualLocation()).toBeNull();
    expect(afterReset.status).toBe(LOCATION_STATUS.AUTO_DETECTED);
    expect(afterReset.city).toBe('Sanand');
    expect(getClientContext().location.status).toBe(LOCATION_STATUS.AUTO_DETECTED);
  });

  it('prevents stale async GPS reverse-geocode from overwriting a newer manual selection', async () => {
    let resolveDelayedGps;
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ city: 'OtherTown', source: 'gps' })
    });
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: {
        getCurrentPosition: (ok) => {
          resolveDelayedGps = () =>
            ok({ coords: { latitude: 22.96, longitude: 72.67, accuracy: 20 }, timestamp: Date.now() });
        }
      }
    });

    const pendingGps = requestBrowserLocation({ forceFresh: true });
    // User selects Ahmedabad manually while older GPS request is still in-flight
    setManualLocation({ latitude: 23.0258, longitude: 72.5873, city: 'Ahmedabad', state: 'Gujarat', country: 'India' });

    resolveDelayedGps();
    const out = await pendingGps;
    expect(out.status).toBe(LOCATION_STATUS.MANUALLY_SELECTED);
    expect(out.city).toBe('Ahmedabad');
    expect(getClientContext().location.city).toBe('Ahmedabad');
  });

  it('prevents simultaneous refreshes or slow provider failures from overwriting newer fixes', async () => {
    let resolveSlowFirstFetch;
    let resolveDelayedFirstGps;
    global.fetch = vi.fn((url) => {
      if (String(url).includes('lat=22.96')) {
        return new Promise((resolve) => {
          resolveSlowFirstFetch = resolve;
        });
      }
      return Promise.resolve({
        ok: true,
        json: async () => ({
          city: 'Ahmedabad',
          locality: 'Navrangpura',
          district: 'Ahmedabad',
          state: 'Gujarat',
          country: 'India',
          source: 'gps',
          geocoding_confidence: 'high'
        })
      });
    });

    let callIdx = 0;
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: {
        getCurrentPosition: (ok) => {
          callIdx += 1;
          if (callIdx === 1) {
            resolveDelayedFirstGps = () =>
              ok({ coords: { latitude: 22.96, longitude: 72.67, accuracy: 40 }, timestamp: Date.now() });
          } else {
            ok({ coords: { latitude: 23.03, longitude: 72.56, accuracy: 18 }, timestamp: Date.now() });
          }
        }
      }
    });

    const slowFirstRefresh = requestBrowserLocation({ forceFresh: true });
    // Let slow first GPS enter its async reverse-geocode phase, or trigger second faster refresh
    resolveDelayedFirstGps();
    await Promise.resolve();

    const fastSecondRefresh = requestBrowserLocation({ forceFresh: true });
    const secondResult = await fastSecondRefresh;
    expect(secondResult.city).toBe('Ahmedabad');
    expect(secondResult.accuracy_m).toBe(18);

    // If slow first fetch now resolves with Daskroi, it MUST NOT overwrite secondResult
    if (resolveSlowFirstFetch) {
      resolveSlowFirstFetch({
        ok: true,
        json: async () => ({ city: 'Daskroi', locality: 'Daskroi', source: 'gps' })
      });
    }
    await slowFirstRefresh;
    expect(getClientContext().location.city).toBe('Ahmedabad');
    expect(getClientContext().location.accuracy_m).toBe(18);
  });
});
