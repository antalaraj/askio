import React, { useState, useRef, useEffect } from 'react';
import {
  SquarePen,
  PanelLeftOpen,
  Menu,
  MapPin,
  Sun,
  Moon,
  Download,
  X
} from 'lucide-react';
import { AskioLogoIcon, AskioWordmark } from './AskioLogo';
import { LOCATION_SOURCE } from '../utils/location';

function formatConfidenceLabel(confidence) {
  switch (confidence) {
    case 'medium':
      return 'Medium (city-level IP)';
    case 'low':
      return 'Low (approximate IP)';
    case 'very_low':
      return 'Very low (broad regional IP)';
    default:
      return null;
  }
}

export default function ChatHeader({
  onToggleSidebar,
  isSidebarOpen,
  onNewChat,
  backendHealth,
  activeTitle,
  locationInfo,
  theme,
  onToggleTheme,
  hasMessages,
  onExportChat
}) {
  const isOnline = backendHealth?.status === 'healthy';
  const loc = locationInfo?.location || backendHealth?.location || null;
  const hasApproxLocation = Boolean(
    loc &&
      loc.source === LOCATION_SOURCE.IP_GEOLOCATION &&
      (loc.city || loc.state_or_region || loc.country)
  );
  const isCityLevel = Boolean(hasApproxLocation && loc?.city);
  const isVerifiedCity = Boolean(
    isCityLevel &&
      (loc?.confidence === 'medium' ||
        (typeof loc?.accuracy_radius_km === 'number' && loc.accuracy_radius_km <= 50))
  );
  const isAreaEstimate = Boolean(isCityLevel && !isVerifiedCity);
  const isRegionLevel = Boolean(hasApproxLocation && !loc?.city && loc?.state_or_region);
  const isCountryOnly = Boolean(
    hasApproxLocation && !loc?.city && !loc?.state_or_region && loc?.country
  );
  const pillText = isVerifiedCity
    ? loc?.state_or_region && loc.state_or_region.toLowerCase() !== loc.city.toLowerCase()
      ? `${loc.city}, ${loc.state_or_region}`
      : loc.city
    : isAreaEstimate
      ? `Near ${loc.city}`
      : isRegionLevel
        ? `${loc.state_or_region} region`
        : loc?.country || 'Location unavailable';
  const [isInfoOpen, setIsInfoOpen] = useState(false);
  const popoverRef = useRef(null);

  useEffect(() => {
    if (!isInfoOpen) return undefined;
    const handleOutside = (e) => {
      if (popoverRef.current && !popoverRef.current.contains(e.target)) {
        setIsInfoOpen(false);
      }
    };
    const handleEscape = (e) => {
      if (e.key === 'Escape') setIsInfoOpen(false);
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleEscape);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleEscape);
    };
  }, [isInfoOpen]);

  const hierarchyParts = isCountryOnly
    ? []
    : [
        loc?.district && loc.district.toLowerCase() !== (loc?.city || '').toLowerCase()
          ? `District: ${loc.district}`
          : null,
        loc?.state_or_region || loc?.country
          ? [loc.state_or_region, loc.country].filter(Boolean).join(', ')
          : null
      ].filter(Boolean);

  const levelBadgeText = !hasApproxLocation
    ? 'Location unavailable'
    : isCountryOnly
      ? 'Approximate country'
      : isRegionLevel
        ? 'Approximate region'
        : isAreaEstimate
          ? 'Approximate area'
          : 'Approximate city';

  const headingText = isVerifiedCity
    ? `Detected city: ${loc.city}`
    : isAreaEstimate
      ? `Near ${loc.city}`
      : isRegionLevel
        ? `Detected region: ${loc.state_or_region}`
        : isCountryOnly
          ? `Detected country: ${loc.country}`
          : pillText;

  const radiusStr =
    typeof loc?.accuracy_radius_km === 'number' && Number.isFinite(loc.accuracy_radius_km)
      ? `~±${Math.round(loc.accuracy_radius_km)} km approximate radius`
      : null;
  const confidenceStr = formatConfidenceLabel(loc?.confidence);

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

      {/* Right side: Unobtrusive Approximate IP Location Badge, Export, Theme & Quick New Chat */}
      <div className="flex items-center gap-1 sm:gap-2 shrink-0">
        <div className="relative" ref={popoverRef}>
          <button
            onClick={() => setIsInfoOpen((prev) => !prev)}
            type="button"
            aria-expanded={isInfoOpen}
            aria-label="Approximate location info"
            className={`inline-flex items-center gap-1.5 text-xs font-medium p-2 sm:px-2.5 sm:py-1.5 rounded-xl border transition-all cursor-pointer ${
              hasApproxLocation
                ? 'bg-slate-50 dark:bg-[#1E1F20] text-slate-700 dark:text-slate-200 border-slate-200/80 dark:border-slate-700/60 hover:bg-slate-100 dark:hover:bg-[#282A2C]'
                : 'bg-slate-50 dark:bg-[#1E1F20] text-slate-500 dark:text-slate-400 border-slate-200/70 dark:border-slate-700/50 hover:bg-slate-100 dark:hover:bg-[#282A2C]'
            }`}
            title={
              hasApproxLocation
                ? `Approximate location: ${pillText}${radiusStr ? ` (${radiusStr})` : ''}`
                : 'Location unavailable'
            }
          >
            <MapPin
              className={`w-4 h-4 sm:w-3.5 sm:h-3.5 ${
                hasApproxLocation ? 'text-emerald-600 dark:text-emerald-400' : 'text-slate-400'
              }`}
            />
            <span className="hidden sm:inline max-w-[125px] truncate">
              {hasApproxLocation ? pillText : 'Location unavailable'}
            </span>
          </button>

          {isInfoOpen && (
            <div
              role="dialog"
              aria-label="Approximate location details"
              className="absolute right-0 mt-2 w-72 max-w-[calc(100vw-1.25rem)] rounded-2xl bg-white dark:bg-[#1E1F20] border border-zinc-200 dark:border-zinc-700/80 shadow-xl p-3.5 z-50 text-left"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex items-center flex-wrap gap-1.5">
                    <span className="text-[11px] font-medium px-2 py-0.5 rounded-md bg-zinc-100 dark:bg-zinc-800 text-zinc-700 dark:text-zinc-200">
                      {levelBadgeText}
                    </span>
                  </div>

                  {hasApproxLocation ? (
                    <>
                      <p className="text-xs font-semibold text-zinc-900 dark:text-zinc-100 mt-1.5 break-words">
                        {headingText}
                      </p>
                      {hierarchyParts.length > 0 && (
                        <p className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-0.5 break-words">
                          {hierarchyParts.join(' · ')}
                        </p>
                      )}
                      {(radiusStr || confidenceStr) && (
                        <p className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-1">
                          {[radiusStr, confidenceStr].filter(Boolean).join(' · ')}
                        </p>
                      )}
                    </>
                  ) : (
                    <p className="text-xs text-zinc-600 dark:text-zinc-300 mt-1.5">
                      Automatic IP location is unavailable for this connection.
                    </p>
                  )}
                </div>

                <button
                  type="button"
                  onClick={() => setIsInfoOpen(false)}
                  className="p-1 rounded-lg text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200 cursor-pointer shrink-0"
                  aria-label="Close location details"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>

              <p className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-2.5 leading-relaxed">
                {isCountryOnly
                  ? 'Only country-level IP data is available for this connection (city could not be determined). Mention any city directly in your message to override it.'
                  : 'Askio estimates your approximate city automatically from your network connection without permission popups. Mention any city directly in your message to override it.'}
              </p>
              <p className="text-[10px] text-zinc-400 dark:text-zinc-500 mt-2 border-t border-zinc-100 dark:border-zinc-800 pt-2">
                Includes GeoLite2 data created by MaxMind (maxmind.com).
              </p>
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
