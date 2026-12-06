/**
 * Chat service for backend communication with Flask API & Groq (SSE streaming + JSON fallback).
 */

import { getCsrfToken } from './authService';

export function getApiBaseUrl() {
  const raw = (import.meta.env.VITE_API_URL || '').trim();
  if (!raw) return 'http://localhost:5000';
  const withProtocol = /^https?:\/\//i.test(raw) ? raw : `https://${raw}`;
  return withProtocol.replace(/\/+$/, '');
}

const API_BASE_URL = getApiBaseUrl();
const DEFAULT_TIMEOUT_MS = 65000;

export class ChatApiError extends Error {
  constructor(message, status = 500, canRetry = true, isAborted = false, partialContent = '') {
    super(message);
    this.name = 'ChatApiError';
    this.status = status;
    this.canRetry = canRetry;
    this.isAborted = isAborted;
    this.partialContent = partialContent;
  }
}

export async function checkBackendHealth() {
  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 5000);

    const response = await fetch(`${API_BASE_URL}/api/health`, {
      method: 'GET',
      credentials: 'include',
      headers: { Accept: 'application/json' },
      signal: controller.signal
    });
    clearTimeout(timeoutId);

    if (!response.ok) {
      throw new Error(`Health check returned status ${response.status}`);
    }
    return await response.json();
  } catch (err) {
    console.warn('Backend health check error:', err.message);
    return { status: 'offline', groq_configured: false };
  }
}

function buildAuthHeaders(extra = {}) {
  const headers = { ...extra };
  const csrf = getCsrfToken();
  if (csrf) {
    headers['X-CSRF-Token'] = csrf;
  }
  return headers;
}

/**
 * Parse SSE stream blocks cleanly and invoke callbacks for tokens, tool updates, sources, and completion.
 * Guarantees incomplete streams are NEVER returned as valid completed answers.
 */
export async function streamChatMessage(
  messages,
  clientInfo = null,
  documentContext = null,
  externalSignal = null,
  handlers = {},
  conversationId = null
) {
  const controller = new AbortController();
  let timedOut = false;
  const timeoutId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, DEFAULT_TIMEOUT_MS);

  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      clearTimeout(timeoutId);
      throw new ChatApiError('Generation stopped by user.', 499, false, true);
    }
    externalSignal.addEventListener('abort', onExternalAbort, { once: true });
  }

  let accumulatedText = '';

  try {
    const sanitizedMessages = messages.map(({ role, content }) => ({
      role,
      content: content.trim()
    }));

    const payload = {
      messages: sanitizedMessages,
      client_info: clientInfo
    };
    if (conversationId) {
      payload.conversation_id = conversationId;
    }
    if (documentContext?.document_id) {
      payload.document_id = documentContext.document_id;
    }
    if (documentContext?.text) {
      payload.document_context = {
        filename: documentContext.filename,
        text: documentContext.text,
        document_id: documentContext.document_id || undefined
      };
    }

    const response = await fetch(`${API_BASE_URL}/api/chat/stream`, {
      method: 'POST',
      credentials: 'include',
      headers: buildAuthHeaders({
        'Content-Type': 'application/json',
        Accept: 'text/event-stream'
      }),
      body: JSON.stringify(payload),
      signal: controller.signal
    });

    if (!response.ok) {
      clearTimeout(timeoutId);
      let errData = null;
      try {
        errData = await response.json();
      } catch {}
      const msg = errData?.error || getDefaultErrorMessage(response.status);
      throw new ChatApiError(msg, response.status, response.status !== 400 && response.status !== 401);
    }

    if (!response.body) {
      throw new ChatApiError('Streaming is unsupported in this browser response.', 502, true);
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    let completedPayload = null;

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      const blocks = buffer.split('\n\n');
      buffer = blocks.pop() || '';

      for (const block of blocks) {
        if (!block.trim()) continue;
        let eventName = 'message';
        let dataLine = '';
        for (const line of block.split('\n')) {
          if (line.startsWith('event:')) {
            eventName = line.slice(6).trim();
          } else if (line.startsWith('data:')) {
            dataLine += line.slice(5).trim();
          }
        }
        if (!dataLine) continue;

        let parsed;
        try {
          parsed = JSON.parse(dataLine);
        } catch {
          continue;
        }

        if (eventName === 'message_start') {
          handlers.onStart?.(parsed);
        } else if (eventName === 'tool_start') {
          handlers.onToolStart?.(parsed);
        } else if (eventName === 'tool_result') {
          handlers.onToolResult?.(parsed);
        } else if (eventName === 'source') {
          handlers.onSource?.(parsed);
        } else if (eventName === 'token') {
          const delta = parsed.delta || '';
          accumulatedText += delta;
          handlers.onToken?.(delta, accumulatedText);
        } else if (eventName === 'error') {
          throw new ChatApiError(
            parsed.error || 'Stream interrupted before completion.',
            502,
            true,
            false,
            accumulatedText
          );
        } else if (eventName === 'message_complete') {
          completedPayload = parsed;
        }
      }
    }

    clearTimeout(timeoutId);
    if (externalSignal) externalSignal.removeEventListener('abort', onExternalAbort);

    if (!completedPayload || !completedPayload.content) {
      throw new ChatApiError(
        'Response stream ended unexpectedly before completion. Please retry.',
        502,
        true,
        false,
        accumulatedText
      );
    }

    return {
      role: 'assistant',
      content: completedPayload.content,
      sources: Array.isArray(completedPayload.sources) ? completedPayload.sources : [],
      documentCitations: Array.isArray(completedPayload.document_citations)
        ? completedPayload.document_citations
        : [],
      toolsUsed: Array.isArray(completedPayload.tools_used) ? completedPayload.tools_used : [],
      usage: completedPayload.usage || {},
      conversationId: completedPayload.conversation_id || conversationId || null
    };
  } catch (err) {
    clearTimeout(timeoutId);
    if (externalSignal) externalSignal.removeEventListener('abort', onExternalAbort);

    if (err instanceof ChatApiError) throw err;

    if (err.name === 'AbortError') {
      if (!timedOut && externalSignal?.aborted) {
        throw new ChatApiError('Generation stopped by user.', 499, false, true, accumulatedText);
      }
      throw new ChatApiError(
        'The response is taking longer than expected. Please try again.',
        504,
        true,
        false,
        accumulatedText
      );
    }

    throw new ChatApiError(
      'Unable to connect. Please check your internet connection or backend server status.',
      503,
      true,
      false,
      accumulatedText
    );
  }
}

export async function sendChatMessage(
  messages,
  clientInfo = null,
  documentContext = null,
  externalSignal = null
) {
  return streamChatMessage(messages, clientInfo, documentContext, externalSignal);
}

function getDefaultErrorMessage(status) {
  switch (status) {
    case 400:
      return 'Invalid request format or empty message.';
    case 401:
      return 'Backend authentication failed. Please check the Groq API key or session configuration.';
    case 403:
      return 'Security validation failed (CSRF). Please refresh and try again.';
    case 429:
      return 'Groq API rate limit or free quota reached. Please wait a moment and try again.';
    case 503:
    case 504:
      return 'The AI service is temporarily unavailable. Please try again.';
    default:
      return 'Sorry, something went wrong while generating your response.';
  }
}

export async function uploadDocument(file) {
  const formData = new FormData();
  formData.append('file', file);

  const response = await fetch(`${API_BASE_URL}/api/upload`, {
    method: 'POST',
    credentials: 'include',
    headers: buildAuthHeaders(),
    body: formData
  });

  let data;
  try {
    data = await response.json();
  } catch {
    data = null;
  }

  if (!response.ok) {
    throw new ChatApiError(data?.error || 'Failed to process uploaded document.', response.status, false);
  }

  return data;
}
