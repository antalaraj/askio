import React, { useState, useRef, useEffect } from 'react';
import {
  SquarePen,
  PanelLeftOpen,
  Menu,
  MapPin,
  Sun,
  Moon,
  Download,
  Crosshair,
  RefreshCw,
  Search,
  Check,
  RotateCcw,
  X
} from 'lucide-react';
import { AskioLogoIcon, AskioWordmark } from './AskioLogo';
import { LOCATION_STATUS, getLocationPermissionStatus, searchCities } from '../utils/location';

function formatAccuracy(accuracyM) {
  if (typeof accuracyM !== 'number' || !Number.isFinite(accuracyM)) return null;
  return accuracyM >= 1000 ? `±${(accuracyM / 1000).toFixed(1)} km` : `±${Math.round(accuracyM)} m`;
}

function formatQualityLabel(quality) {
  switch (quality) {
    case 'excellent':
      return 'Excellent';
    case 'good':
      return 'Good';
    case 'moderate':
      return 'Moderate';
    case 'low':
      return 'Low';
    case 'very_low':
      return 'Very low';
    case 'approximate_ip':
      return 'Approximate IP';
    case 'user_selected':
      return 'User-selected';
    default:
      return null;
  }
}

function formatUpdatedAt(isoTimestamp) {
  if (!isoTimestamp) return null;
  try {
    const dt = new Date(isoTimestamp);
    if (Number.isNaN(dt.getTime())) return null;
    return dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  } catch {
    return null;
  }
}

function getLocationStatusPresentation(loc) {
  if (!loc || loc.status === LOCATION_STATUS.LOCATION_UNAVAILABLE) {
    return {
      label: 'Location unavailable',
      tone: 'bg-zinc-100 dark:bg-zinc-800 text-zinc-600 dark:text-zinc-300'
    };
  }
  if (loc.status === LOCATION_STATUS.MANUALLY_SELECTED) {
    return {
      label: 'Manually selected',
      tone: 'bg-sky-50 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300'
    };
  }
  if (loc.status === LOCATION_STATUS.IP_ESTIMATED) {
    return {
      label: 'IP-based estimate',
      tone: 'bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300'
    };
  }
  const accM = loc.accuracy_m;
  if (loc.is_stale_fallback || (typeof accM === 'number' && accM > 500) || loc.accuracy_quality === 'low' || loc.accuracy_quality === 'very_low') {
    return {
      label: 'Approximate browser location',
      tone: 'bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300'
    };
  }
  return {
    label: 'Browser location',
    tone: 'bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
  };
}

export default function ChatHeader({
  onToggleSidebar,
  isSidebarOpen,
  onNewChat,
  backendHealth,
  activeTitle,
  locationInfo,
  onRequestLocation,
  onSetManualLocation,
  onClearManualLocation,
  theme,
  onToggleTheme,
  hasMessages,
  onExportChat
}) {
  const isOnline = backendHealth?.status === 'healthy';
  const loc = locationInfo?.location || null;
  const hasLocation = Boolean(loc && loc.status !== LOCATION_STATUS.LOCATION_UNAVAILABLE);
  const locationText = loc?.city || loc?.locality || (hasLocation ? 'Location On' : 'Location');

  const [isLocOpen, setIsLocOpen] = useState(false);
  const [cityQuery, setCityQuery] = useState('');
  const [cityResults, setCityResults] = useState([]);
  const [pendingSelection, setPendingSelection] = useState(null);
  const [isSearching, setIsSearching] = useState(false);
  const [detectPhase, setDetectPhase] = useState(''); // '', 'detecting', 'refining'
  const [locError, setLocError] = useState('');
  const popoverRef = useRef(null);

  useEffect(() => {
    if (!isLocOpen) return undefined;
    const handleOutside = (e) => {
      if (popoverRef.current && !popoverRef.current.contains(e.target)) {
        setIsLocOpen(false);
      }
    };
    const handleEscape = (e) => {
      if (e.key === 'Escape') setIsLocOpen(false);
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleEscape);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleEscape);
    };
  }, [isLocOpen]);

  const statusMeta = getLocationStatusPresentation(loc);
  const accuracyStr = formatAccuracy(loc?.accuracy_m);
  const qualityStr = formatQualityLabel(loc?.accuracy_quality);
  const updatedStr = formatUpdatedAt(loc?.timestamp);
  const isDetecting = Boolean(detectPhase);
  const isManualActive = loc?.status === LOCATION_STATUS.MANUALLY_SELECTED;
  const permissionDenied = getLocationPermissionStatus() === 'denied';

  const handleAutoDetect = async () => {
    setLocError('');
    setDetectPhase('detecting');
    try {
      const detected = await onRequestLocation?.({
        forceFresh: true,
        onStatusChange: (phase) => setDetectPhase(phase)
      });
      if (!detected || detected.status === LOCATION_STATUS.LOCATION_UNAVAILABLE) {
        setLocError('Location detection failed or was denied. Please search and select your city below.');
      }
    } finally {
      setDetectPhase('');
    }
  };

  const handleResetManual = async () => {
    setLocError('');
    setPendingSelection(null);
    setDetectPhase('detecting');
    try {
      const res = await onClearManualLocation?.({
        onStatusChange: (phase) => setDetectPhase(phase)
      });
      if (!res || res.status === LOCATION_STATUS.LOCATION_UNAVAILABLE) {
        setLocError('Manual selection cleared. Automatic detection unavailable — search your city below if needed.');
      }
    } finally {
      setDetectPhase('');
    }
  };

  const handleCitySearch = async (e) => {
    e.preventDefault();
    const q = cityQuery.trim();
    if (q.length < 2) {
      setLocError('Enter at least 2 characters (e.g. Ahmedabad).');
      return;
    }
    setLocError('');
    setPendingSelection(null);
    setIsSearching(true);
    try {
      const results = await searchCities(q);
      setCityResults(results);
      if (results.length === 0) {
        setLocError(`No matching cities found for "${q}".`);
      }
    } catch {
      setLocError('City lookup failed. Check backend connection.');
    } finally {
      setIsSearching(false);
    }
  };

  const handleConfirmCity = () => {
    if (!pendingSelection) return;
    onSetManualLocation?.({
      latitude: pendingSelection.latitude,
      longitude: pendingSelection.longitude,
      locality: pendingSelection.name,
      city: pendingSelection.city || pendingSelection.name,
      district: pendingSelection.district || null,
      state: pendingSelection.state || pendingSelection.admin1 || null,
      country: pendingSelection.country || null,
      country_code: pendingSelection.country_code || null,
      timezone: pendingSelection.timezone || null
    });
    setCityQuery('');
    setCityResults([]);
    setPendingSelection(null);
    setLocError('');
    setIsLocOpen(false);
  };

  const hierarchyParts = [
    loc?.locality && loc.locality.toLowerCase() !== locationText.toLowerCase()
      ? `Locality: ${loc.locality}`
      : null,
    loc?.district && loc.district.toLowerCase() !== locationText.toLowerCase()
      ? `District: ${loc.district}`
      : null,
    loc?.state || loc?.country ? [loc.state, loc.country].filter(Boolean).join(', ') : null
  ].filter(Boolean);

  return (
    <header className="sticky top-0 z-30 h-14 bg-white/85 dark:bg-[#131314]/90 backdrop-blur-md border-b border-slate-100 dark:border-slate-800/70 px-2.5 sm:px-5 flex items-center justify-between gap-1.5 transition-colors">
      {/* Left side: Sidebar Toggle & Model/Chat Title Pill */}
      <div className="flex items-center gap-1.5 sm:gap-2 min-w-0 flex-1">
        {!isSidebarOpen && (
          <button
            onClick={onToggleSidebar}
            type="button"
            className="p-2 rounded-xl text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-[#282A2C] transition-colors cursor-pointer"
            title="Open sidebar"
          >
            <Menu className="w-5 h-5 md:hidden" />
            <PanelLeftOpen className="w-5 h-5 hidden md:block" />
          </button>
        )}

        {isSidebarOpen && (
          <button
            onClick={onToggleSidebar}
            type="button"
            className="p-2 rounded-xl text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-[#282A2C] transition-colors cursor-pointer md:hidden"
            title="Toggle sidebar"
          >
            <Menu className="w-5 h-5" />
          </button>
        )}

        <div className="flex items-center gap-2 min-w-0 px-1 py-1 rounded-xl">
          <AskioLogoIcon className="w-6 h-6 shrink-0 rounded-md shadow-2xs" />
          {activeTitle && activeTitle !== 'New Conversation' ? (
            <h1 className="text-sm sm:text-base font-semibold text-slate-800 dark:text-slate-100 tracking-tight truncate max-w-[130px] sm:max-w-xs md:max-w-md">
              {activeTitle}
            </h1>
          ) : (
            <AskioWordmark className="text-base sm:text-lg" />
          )}

          <span
            className="relative flex h-2 w-2 shrink-0 ml-1"
            title={isOnline ? 'Askio AI Online' : 'Connecting to backend...'}
          >
            {isOnline && (
              <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75"></span>
            )}
            <span
              className={`relative inline-flex rounded-full h-2 w-2 ${
                isOnline ? 'bg-emerald-500' : 'bg-amber-400'
              }`}
            ></span>
          </span>
        </div>
      </div>

      {/* Right side: Precision Location Control, Export, Theme Toggle & Quick New Chat */}
      <div className="flex items-center gap-1 sm:gap-2 shrink-0">
        <div className="relative" ref={popoverRef}>
          <button
            onClick={() => {
              setIsLocOpen((prev) => !prev);
              setLocError('');
            }}
            type="button"
            aria-expanded={isLocOpen}
            aria-label="Manage location"
            className={`inline-flex items-center gap-1.5 text-xs font-medium p-2 sm:px-2.5 sm:py-1.5 rounded-xl border transition-all cursor-pointer ${
              hasLocation
                ? 'bg-emerald-50 dark:bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 border-emerald-200/80 dark:border-emerald-500/30'
                : 'bg-slate-50 dark:bg-[#1E1F20] text-slate-600 dark:text-slate-300 border-slate-200/80 dark:border-slate-700/60 hover:bg-slate-100 dark:hover:bg-[#282A2C]'
            }`}
            title={
              hasLocation
                ? `${locationText} — ${statusMeta.label}${accuracyStr ? ` (${accuracyStr})` : ''}`
                : 'Location unavailable — click to detect or select city'
            }
          >
            <MapPin
              className={`w-4 h-4 sm:w-3.5 sm:h-3.5 ${
                hasLocation ? 'text-emerald-600 dark:text-emerald-400' : 'text-slate-400'
              }`}
            />
            <span className="hidden sm:inline max-w-[115px] truncate">{locationText}</span>
          </button>

          {isLocOpen && (
            <div
              role="dialog"
              aria-label="Location settings"
              className="absolute right-0 mt-2 w-80 max-w-[calc(100vw-1.25rem)] rounded-2xl bg-white dark:bg-[#1E1F20] border border-zinc-200 dark:border-zinc-700/80 shadow-xl p-3.5 z-50 text-left"
            >
              <div className="flex items-start justify-between gap-2 mb-2.5">
                <div className="min-w-0">
                  <div className="flex items-center flex-wrap gap-1.5">
                    <p className="text-xs font-semibold text-zinc-900 dark:text-zinc-100 truncate">
                      {hasLocation ? locationText : 'Location not set'}
                    </p>
                    <span className={`text-[10px] font-medium px-1.5 py-0.5 rounded-md ${statusMeta.tone}`}>
                      {statusMeta.label}
                    </span>
                  </div>

                  {hierarchyParts.length > 0 && (
                    <p className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-0.5 break-words">
                      {hierarchyParts.join(' · ')}
                    </p>
                  )}

                  <p className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-0.5">
                    {accuracyStr
                      ? `Estimated uncertainty radius: ${accuracyStr}${qualityStr ? ` (${qualityStr})` : ''}`
                      : loc?.status === LOCATION_STATUS.IP_ESTIMATED
                        ? 'Estimated from network IP (city-level approximate)'
                        : loc?.status === LOCATION_STATUS.MANUALLY_SELECTED
                          ? 'City coordinates pinned by you'
                          : 'Used only for local weather and regional queries'}
                    {updatedStr ? ` · Updated ${updatedStr}` : ''}
                  </p>
                </div>

                <button
                  type="button"
                  onClick={() => setIsLocOpen(false)}
                  className="p-1 rounded-lg text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200 cursor-pointer shrink-0"
                  aria-label="Close location settings"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>

              {isManualActive && (
                <p className="text-[11px] text-sky-700 dark:text-sky-300 bg-sky-50/80 dark:bg-sky-500/10 rounded-xl px-2.5 py-1.5 mb-2.5">
                  Manual city stays active across reloads until you reset it.
                </p>
              )}

              {!hasLocation && permissionDenied && (
                <p className="text-[11px] text-amber-700 dark:text-amber-300 bg-amber-50/80 dark:bg-amber-500/10 rounded-xl px-2.5 py-1.5 mb-2.5">
                  Browser location permission is blocked. You can search and confirm your city below.
                </p>
              )}

              <div className="flex flex-wrap gap-1.5 mb-2.5">
                <button
                  type="button"
                  onClick={handleAutoDetect}
                  disabled={isDetecting}
                  className="flex-1 min-w-[125px] inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 rounded-xl text-xs font-medium bg-zinc-100 dark:bg-[#282A2C] hover:bg-zinc-200/80 dark:hover:bg-[#333537] text-zinc-800 dark:text-zinc-100 transition-colors cursor-pointer disabled:opacity-50"
                >
                  {hasLocation && loc?.source === 'gps' ? (
                    <RefreshCw className={`w-3.5 h-3.5 ${isDetecting ? 'animate-spin' : ''}`} />
                  ) : (
                    <Crosshair className="w-3.5 h-3.5" />
                  )}
                  <span>
                    {detectPhase === 'refining'
                      ? 'Refining location...'
                      : detectPhase === 'detecting'
                        ? 'Detecting location...'
                        : hasLocation && loc?.source === 'gps'
                          ? 'Refresh location'
                          : 'Auto-detect my location'}
                  </span>
                </button>

                {isManualActive && onClearManualLocation && (
                  <button
                    type="button"
                    onClick={handleResetManual}
                    disabled={isDetecting}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl text-xs font-medium text-zinc-700 dark:text-zinc-200 bg-zinc-50 dark:bg-[#131314] border border-zinc-200 dark:border-zinc-700 hover:bg-zinc-100 dark:hover:bg-[#282A2C] transition-colors cursor-pointer disabled:opacity-50"
                  >
                    <RotateCcw className="w-3 h-3" />
                    <span>Reset</span>
                  </button>
                )}
              </div>

              <form onSubmit={handleCitySearch} className="flex gap-1.5">
                <div className="relative flex-1 min-w-0">
                  <Search className="w-3.5 h-3.5 text-zinc-400 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                  <input
                    type="text"
                    value={cityQuery}
                    onChange={(e) => setCityQuery(e.target.value)}
                    placeholder="Search city (e.g. Ahmedabad)"
                    aria-label="Search city"
                    className="w-full pl-8 pr-2.5 py-1.5 rounded-xl text-xs bg-zinc-50 dark:bg-[#131314] border border-zinc-200 dark:border-zinc-700 text-zinc-900 dark:text-zinc-100 placeholder:text-zinc-400 focus:outline-hidden focus:ring-2 focus:ring-zinc-400/40"
                  />
                </div>
                <button
                  type="submit"
                  disabled={isSearching}
                  className="px-2.5 py-1.5 rounded-xl text-xs font-medium bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-900 hover:opacity-90 transition-opacity cursor-pointer disabled:opacity-50 shrink-0"
                >
                  {isSearching ? '...' : 'Search'}
                </button>
              </form>

              {locError && (
                <p role="alert" className="mt-2 text-[11px] text-rose-600 dark:text-rose-400">
                  {locError}
                </p>
              )}

              {cityResults.length > 0 && (
                <div className="mt-2">
                  <ul className="max-h-36 overflow-y-auto divide-y divide-zinc-100 dark:divide-zinc-800 rounded-xl border border-zinc-200 dark:border-zinc-700/80">
                    {cityResults.map((item) => {
                      const isSelected =
                        pendingSelection &&
                        pendingSelection.latitude === item.latitude &&
                        pendingSelection.longitude === item.longitude &&
                        pendingSelection.label === item.label;
                      return (
                        <li key={`${item.label}-${item.latitude}-${item.longitude}`}>
                          <button
                            type="button"
                            onClick={() => setPendingSelection(item)}
                            className={`w-full text-left px-2.5 py-1.5 text-xs flex items-center justify-between gap-2 transition-colors cursor-pointer ${
                              isSelected
                                ? 'bg-zinc-100 dark:bg-[#282A2C] font-medium text-zinc-900 dark:text-white'
                                : 'hover:bg-zinc-50 dark:hover:bg-[#282A2C]/60 text-zinc-700 dark:text-zinc-200'
                            }`}
                          >
                            <span className="truncate">{item.label}</span>
                            {isSelected && <Check className="w-3.5 h-3.5 text-emerald-600 shrink-0" />}
                          </button>
                        </li>
                      );
                    })}
                  </ul>

                  {pendingSelection && (
                    <button
                      type="button"
                      onClick={handleConfirmCity}
                      className="mt-2 w-full inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-900 hover:opacity-90 transition-opacity cursor-pointer"
                    >
                      <Check className="w-3.5 h-3.5" />
                      <span>Confirm {pendingSelection.name}</span>
                    </button>
                  )}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Export Conversation Button */}
        {hasMessages && onExportChat && (
          <button
            onClick={onExportChat}
            type="button"
            className="p-2 rounded-xl text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-[#282A2C] transition-colors cursor-pointer"
            title="Export conversation as Markdown"
          >
            <Download className="w-4 h-4" />
          </button>
        )}

        {/* Theme Toggle Button */}
        <button
          onClick={onToggleTheme}
          type="button"
          className="p-2 rounded-xl text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-[#282A2C] transition-colors cursor-pointer"
          title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
        >
          {theme === 'dark' ? <Sun className="w-4 h-4 text-amber-400" /> : <Moon className="w-4 h-4" />}
        </button>

        {/* Quick New Chat Button */}
        {!isSidebarOpen && (
          <button
            onClick={onNewChat}
            type="button"
            className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-700 dark:text-slate-200 bg-slate-100 dark:bg-[#282A2C] hover:bg-slate-200/70 dark:hover:bg-[#333537] p-2 sm:px-2.5 sm:py-1.5 rounded-xl transition-colors cursor-pointer"
            title="New chat"
          >
            <SquarePen className="w-4 h-4 sm:w-3.5 sm:h-3.5 text-zinc-700 dark:text-zinc-200" />
            <span className="hidden sm:inline">New chat</span>
          </button>
        )}
      </div>
    </header>
  );
}
