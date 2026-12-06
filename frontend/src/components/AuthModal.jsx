import React, { useState, useEffect } from 'react';
import { X, Cloud, ShieldCheck, Loader2, LogOut, UploadCloud } from 'lucide-react';

export default function AuthModal({
  isOpen,
  onClose,
  user,
  onLogin,
  onRegister,
  onLogout,
  onSyncLocalToCloud
}) {
  const [mode, setMode] = useState('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [name, setName] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [statusMessage, setStatusMessage] = useState('');
  const [errorMessage, setErrorMessage] = useState('');

  useEffect(() => {
    if (!isOpen) return;
    const onEsc = (e) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onEsc);
    return () => window.removeEventListener('keydown', onEsc);
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  const handleSubmit = async (e) => {
    e.preventDefault();
    setErrorMessage('');
    setStatusMessage('');
    setSubmitting(true);
    try {
      if (mode === 'login') {
        await onLogin({ email, password });
        setStatusMessage('Signed in securely.');
      } else {
        await onRegister({ email, password, name });
        setStatusMessage('Account created and signed in.');
      }
      setPassword('');
    } catch (err) {
      setErrorMessage(err.message || 'Authentication failed.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleSync = async () => {
    setErrorMessage('');
    setStatusMessage('');
    setSyncing(true);
    try {
      const res = await onSyncLocalToCloud();
      setStatusMessage(
        `Backed up locally & synced ${res.imported_count || 0} conversation(s) (${res.skipped_count || 0} unchanged).`
      );
    } catch (err) {
      setErrorMessage(err.message || 'Cloud sync failed.');
    } finally {
      setSyncing(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-xs p-4 animate-fadeIn"
      role="dialog"
      aria-modal="true"
      aria-label="Account and Cloud Sync"
    >
      <div className="w-full max-w-md rounded-2xl bg-white dark:bg-[#1E1F20] border border-zinc-200 dark:border-zinc-700/70 shadow-2xl p-6">
        <div className="flex items-center justify-between mb-4">
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-5 h-5 text-zinc-700 dark:text-zinc-200" />
            <h2 className="text-base font-semibold text-zinc-900 dark:text-white">
              {user ? 'Askio Account & Sync' : mode === 'login' ? 'Sign in to Askio' : 'Create Askio Account'}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {errorMessage && (
          <div className="mb-3 px-3 py-2 rounded-xl bg-red-50 dark:bg-red-950/40 border border-red-200 dark:border-red-900 text-xs text-red-700 dark:text-red-300">
            {errorMessage}
          </div>
        )}
        {statusMessage && (
          <div className="mb-3 px-3 py-2 rounded-xl bg-emerald-50 dark:bg-emerald-950/40 border border-emerald-200 dark:border-emerald-900 text-xs text-emerald-700 dark:text-emerald-300">
            {statusMessage}
          </div>
        )}

        {user ? (
          <div className="space-y-4">
            <div className="p-3.5 rounded-xl bg-zinc-50 dark:bg-[#282A2C] border border-zinc-200/80 dark:border-zinc-700/60">
              <div className="text-xs text-zinc-500 dark:text-zinc-400">Signed in as</div>
              <div className="text-sm font-semibold text-zinc-900 dark:text-white mt-0.5">{user.name}</div>
              <div className="text-xs text-zinc-500 dark:text-zinc-400">{user.email}</div>
            </div>

            <button
              type="button"
              onClick={handleSync}
              disabled={syncing}
              className="w-full inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl bg-zinc-900 dark:bg-white text-white dark:text-zinc-900 text-xs font-semibold hover:bg-zinc-700 dark:hover:bg-zinc-200 transition-colors disabled:opacity-50 cursor-pointer"
            >
              {syncing ? <Loader2 className="w-4 h-4 animate-spin" /> : <UploadCloud className="w-4 h-4" />}
              <span>Backup & Sync Local Chats to Cloud</span>
            </button>

            <button
              type="button"
              onClick={async () => {
                await onLogout();
                onClose();
              }}
              className="w-full inline-flex items-center justify-center gap-2 px-4 py-2 rounded-xl border border-zinc-200 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 text-xs font-medium hover:bg-zinc-100 dark:hover:bg-zinc-800 cursor-pointer"
            >
              <LogOut className="w-3.5 h-3.5" />
              <span>Sign Out</span>
            </button>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-3">
            <p className="text-xs text-zinc-500 dark:text-zinc-400 leading-relaxed">
              Sign in with HttpOnly session cookies to persist conversations across devices and safely migrate your local history.
            </p>

            {mode === 'register' && (
              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">Name</label>
                <input
                  type="text"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Your name"
                  className="w-full px-3 py-2 rounded-xl bg-zinc-50 dark:bg-[#282A2C] border border-zinc-200 dark:border-zinc-700 text-sm text-zinc-900 dark:text-white focus:outline-hidden focus:border-zinc-400"
                />
              </div>
            )}

            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">Email</label>
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@example.com"
                className="w-full px-3 py-2 rounded-xl bg-zinc-50 dark:bg-[#282A2C] border border-zinc-200 dark:border-zinc-700 text-sm text-zinc-900 dark:text-white focus:outline-hidden focus:border-zinc-400"
              />
            </div>

            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                Password (min 8 characters)
              </label>
              <input
                type="password"
                required
                minLength={8}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="••••••••"
                className="w-full px-3 py-2 rounded-xl bg-zinc-50 dark:bg-[#282A2C] border border-zinc-200 dark:border-zinc-700 text-sm text-zinc-900 dark:text-white focus:outline-hidden focus:border-zinc-400"
              />
            </div>

            <button
              type="submit"
              disabled={submitting}
              className="w-full inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl bg-zinc-900 dark:bg-white text-white dark:text-zinc-900 text-xs font-semibold hover:bg-zinc-700 dark:hover:bg-zinc-200 transition-colors disabled:opacity-50 cursor-pointer"
            >
              {submitting ? <Loader2 className="w-4 h-4 animate-spin" /> : <Cloud className="w-4 h-4" />}
              <span>{mode === 'login' ? 'Sign In' : 'Create Account'}</span>
            </button>

            <div className="text-center pt-1">
              <button
                type="button"
                onClick={() => {
                  setMode(mode === 'login' ? 'register' : 'login');
                  setErrorMessage('');
                }}
                className="text-xs text-zinc-500 hover:text-zinc-800 dark:text-zinc-400 dark:hover:text-zinc-200 cursor-pointer"
              >
                {mode === 'login' ? "Don't have an account? Create one" : 'Already have an account? Sign in'}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
