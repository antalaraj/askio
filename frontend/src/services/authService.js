/**
 * Authentication, CSRF session header management, and safe LocalStorage migration service.
 * Session cookies are HttpOnly; only the CSRF token is held in JS memory (never LocalStorage).
 */

import { getApiBaseUrl } from './chatService';
import {
  CONVERSATIONS_STORAGE_KEY,
  createLocalBackupSnapshot,
  markLocalConversationsMigrated
} from '../utils/storage';

let inMemoryCsrfToken = null;

export function getCsrfToken() {
  return inMemoryCsrfToken;
}

export function setCsrfToken(token) {
  inMemoryCsrfToken = token || null;
}

export async function fetchAuthSession() {
  try {
    const resp = await fetch(`${getApiBaseUrl()}/api/auth/me`, {
      method: 'GET',
      credentials: 'include',
      headers: { Accept: 'application/json' }
    });
    if (!resp.ok) return { authenticated: false, user: null };
    const data = await resp.json();
    setCsrfToken(data.csrf_token || null);
    return {
      authenticated: Boolean(data.authenticated),
      user: data.user || null
    };
  } catch {
    return { authenticated: false, user: null };
  }
}

export async function loginUser({ email, password }) {
  const resp = await fetch(`${getApiBaseUrl()}/api/auth/login`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ email, password })
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || 'Failed to sign in.');
  }
  setCsrfToken(data.csrf_token || null);
  return data.user;
}

export async function registerUser({ email, password, name }) {
  const resp = await fetch(`${getApiBaseUrl()}/api/auth/register`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ email, password, name })
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || 'Failed to register.');
  }
  setCsrfToken(data.csrf_token || null);
  return data.user;
}

export async function logoutUser() {
  const headers = { Accept: 'application/json' };
  if (inMemoryCsrfToken) {
    headers['X-CSRF-Token'] = inMemoryCsrfToken;
  }
  await fetch(`${getApiBaseUrl()}/api/auth/logout`, {
    method: 'POST',
    credentials: 'include',
    headers
  });
  setCsrfToken(null);
}

/**
 * Backup-first atomic LocalStorage migration to server database.
 * NEVER deletes or clears local backup on failure or partial states.
 */
export async function syncLocalConversationsToCloud() {
  const raw = localStorage.getItem(CONVERSATIONS_STORAGE_KEY);
  if (!raw) return { imported_count: 0, skipped_count: 0, conversations: [] };

  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new Error('Local conversation data is corrupted and could not be parsed.');
  }

  const localList = Array.isArray(parsed?.conversations) ? parsed.conversations : [];
  // Step 1: Always preserve immutable local backup snapshot BEFORE touching server
  createLocalBackupSnapshot();

  const headers = {
    'Content-Type': 'application/json',
    Accept: 'application/json'
  };
  if (inMemoryCsrfToken) {
    headers['X-CSRF-Token'] = inMemoryCsrfToken;
  }

  const resp = await fetch(`${getApiBaseUrl()}/api/conversations/import`, {
    method: 'POST',
    credentials: 'include',
    headers,
    body: JSON.stringify({ conversations: localList })
  });

  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || 'Cloud sync failed; your local conversations remain safely backed up.');
  }

  // Step 2: Only mark synced AFTER 200 OK DB commit; keep local backup intact for recovery
  markLocalConversationsMigrated(data.imported_count || 0);
  return data;
}

export async function fetchCloudConversations() {
  const resp = await fetch(`${getApiBaseUrl()}/api/conversations`, {
    method: 'GET',
    credentials: 'include',
    headers: { Accept: 'application/json' }
  });
  if (!resp.ok) throw new Error('Failed to load saved conversations.');
  const data = await resp.json();
  return Array.isArray(data.conversations) ? data.conversations : [];
}

export async function deleteCloudConversation(convId) {
  const headers = { Accept: 'application/json' };
  if (inMemoryCsrfToken) headers['X-CSRF-Token'] = inMemoryCsrfToken;
  const resp = await fetch(`${getApiBaseUrl()}/api/conversations/${encodeURIComponent(convId)}`, {
    method: 'DELETE',
    credentials: 'include',
    headers
  });
  return resp.ok;
}

export async function renameCloudConversation(convId, title) {
  const headers = { 'Content-Type': 'application/json', Accept: 'application/json' };
  if (inMemoryCsrfToken) headers['X-CSRF-Token'] = inMemoryCsrfToken;
  const resp = await fetch(`${getApiBaseUrl()}/api/conversations/${encodeURIComponent(convId)}`, {
    method: 'PATCH',
    credentials: 'include',
    headers,
    body: JSON.stringify({ title })
  });
  return resp.ok;
}
