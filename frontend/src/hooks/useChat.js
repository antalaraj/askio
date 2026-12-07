import { useState, useEffect, useCallback, useRef } from 'react';
import { streamChatMessage, checkBackendHealth, uploadDocument } from '../services/chatService';
import { getClientContext, setDetectedLocation } from '../utils/location';

const TOOL_STATUS_LABELS = {
  web_search: 'Searching the web...',
  get_weather: 'Checking live weather...',
  fetch_webpage: 'Reading webpage...',
  calculate: 'Calculating...',
  execute_python: 'Running Python sandbox...',
  get_current_datetime: 'Checking current time...'
};

function inferLoadingStatus(text, hasDoc) {
  if (hasDoc) return 'Searching document excerpts...';
  const lower = text.toLowerCase();
  if (/https?:\/\/\S+/.test(lower)) return 'Reading webpage...';
  if (/\b(weather|temperature|forecast|rain|climate)\b/.test(lower)) return 'Checking live weather...';
  if (/\b(latest|news|today|recent|2025|2026|who won|current|search)\b/.test(lower)) return 'Searching the web...';
  if (/\b(calculate|percent|%|sum|mean|sqrt|equation)\b/.test(lower)) return 'Calculating...';
  return 'Askio is thinking...';
}

export function useChat({ activeConversation, updateActiveMessages, authUser = null, onCloudConversationCreated }) {
  const [isLoading, setIsLoading] = useState(false);
  const [loadingStatus, setLoadingStatus] = useState('Askio is thinking...');
  const [streamingMessage, setStreamingMessage] = useState(null);
  const [isUploading, setIsUploading] = useState(false);
  const [attachedDocument, setAttachedDocument] = useState(null);
  const [error, setError] = useState(null);
  const [backendHealth, setBackendHealth] = useState({ status: 'checking', groq_configured: false });
  const [latestAnimatedId, setLatestAnimatedId] = useState(null);

  const lastFailedUserMessageRef = useRef(null);
  const activeConversationIdRef = useRef(activeConversation?.id);
  const abortControllerRef = useRef(null);

  useEffect(() => {
    if (activeConversationIdRef.current !== activeConversation?.id) {
      activeConversationIdRef.current = activeConversation?.id;
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
        abortControllerRef.current = null;
      }
      setIsLoading(false);
      setStreamingMessage(null);
      setError(null);
      setAttachedDocument(null);
      setLatestAnimatedId(null);
      lastFailedUserMessageRef.current = null;
    }
  }, [activeConversation?.id]);

  useEffect(() => {
    let mounted = true;
    checkBackendHealth().then((health) => {
      if (mounted) {
        if (health?.location) {
          setDetectedLocation(health.location);
        }
        setBackendHealth(health);
      }
    });
    return () => {
      mounted = false;
    };
  }, []);

  const messages = activeConversation?.messages || [];

  const handleFileUpload = useCallback(async (file) => {
    if (!file) return;
    setError(null);
    setIsUploading(true);
    try {
      const docData = await uploadDocument(file);
      setAttachedDocument(docData);
    } catch (err) {
      setError({
        message: err.message || 'Failed to upload document.',
        canRetry: false
      });
    } finally {
      setIsUploading(false);
    }
  }, []);

  const removeAttachedDocument = useCallback(() => {
    setAttachedDocument(null);
  }, []);

  const stopGeneration = useCallback(() => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    setIsLoading(false);
    setStreamingMessage(null);
  }, []);

  const runInference = useCallback(
    async (conversationSnapshot, lastUserText) => {
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
      }
      const controller = new AbortController();
      abortControllerRef.current = controller;

      setError(null);
      setStreamingMessage(null);
      setLoadingStatus(inferLoadingStatus(lastUserText, Boolean(attachedDocument)));
      setIsLoading(true);
      lastFailedUserMessageRef.current = lastUserText;

      const streamTools = [];
      let streamSources = [];
      let streamCitations = [];

      try {
        const clientContext = getClientContext();
        const isServerConvId =
          Boolean(authUser) &&
          typeof activeConversation?.id === 'string' &&
          !activeConversation.id.startsWith('conv-');

        const assistantResponse = await streamChatMessage(
          conversationSnapshot,
          clientContext,
          attachedDocument,
          controller.signal,
          {
            onToolStart: ({ tool }) => {
              if (tool && !streamTools.includes(tool)) streamTools.push(tool);
              setLoadingStatus(TOOL_STATUS_LABELS[tool] || `Running ${tool}...`);
            },
            onSource: ({ sources, document_citations }) => {
              if (Array.isArray(sources)) streamSources = sources;
              if (Array.isArray(document_citations)) streamCitations = document_citations;
            },
            onToken: (_delta, fullSoFar) => {
              setStreamingMessage({
                id: 'streaming-draft',
                role: 'assistant',
                content: fullSoFar,
                toolsUsed: [...streamTools],
                sources: streamSources,
                documentCitations: streamCitations,
                isTemporary: true,
                isLiveStreaming: true
              });
            }
          },
          isServerConvId ? activeConversation.id : null
        );

        if (
          authUser &&
          assistantResponse.conversationId &&
          activeConversation?.id &&
          assistantResponse.conversationId !== activeConversation.id &&
          onCloudConversationCreated
        ) {
          onCloudConversationCreated(activeConversation.id, assistantResponse.conversationId);
        }

        const assistantMessage = {
          id: `asst-${Date.now()}-${Math.random().toString(36).substring(2, 7)}`,
          role: 'assistant',
          content: assistantResponse.content,
          sources: assistantResponse.sources || [],
          documentCitations: assistantResponse.documentCitations || [],
          toolsUsed: assistantResponse.toolsUsed || [],
          timestamp: new Date().toISOString()
        };

        // Commit to history ONLY after full message_complete arrives
        setStreamingMessage(null);
        const finalConversation = [...conversationSnapshot, assistantMessage];
        setLatestAnimatedId(null);
        updateActiveMessages(finalConversation);

        lastFailedUserMessageRef.current = null;
        setError(null);
      } catch (err) {
        setStreamingMessage(null);
        if (err.isAborted) {
          return;
        }
        console.error('Chat error:', err);
        setError({
          message: err.message || 'An unexpected error occurred.',
          canRetry: err.canRetry !== false,
          lastUserMessage: lastUserText
        });
      } finally {
        if (abortControllerRef.current === controller) {
          abortControllerRef.current = null;
          setIsLoading(false);
        }
      }
    },
    [attachedDocument, updateActiveMessages, authUser, activeConversation?.id, onCloudConversationCreated]
  );

  const sendMessage = useCallback(
    async (userText) => {
      const trimmed = userText.trim();
      if (!trimmed || isLoading) return;

      const userMessage = {
        id: `user-${Date.now()}-${Math.random().toString(36).substring(2, 7)}`,
        role: 'user',
        content: trimmed,
        attachedFileName: attachedDocument?.filename || undefined,
        timestamp: new Date().toISOString()
      };

      const updatedConversation = [...messages, userMessage];
      updateActiveMessages(updatedConversation);

      await runInference(updatedConversation, trimmed);
    },
    [messages, isLoading, attachedDocument, updateActiveMessages, runInference]
  );

  const editUserMessage = useCallback(
    async (messageId, newContent) => {
      const trimmed = (newContent || '').trim();
      if (!trimmed || isLoading) return;

      const idx = messages.findIndex((m) => m.id === messageId && m.role === 'user');
      if (idx === -1) return;

      const updatedMsg = {
        ...messages[idx],
        content: trimmed,
        editedAt: new Date().toISOString()
      };

      const branchedConversation = [...messages.slice(0, idx), updatedMsg];
      updateActiveMessages(branchedConversation);

      await runInference(branchedConversation, trimmed);
    },
    [messages, isLoading, updateActiveMessages, runInference]
  );

  const regenerateResponse = useCallback(
    async (assistantMessageId) => {
      if (isLoading) return;

      const idx = messages.findIndex((m) => m.id === assistantMessageId && m.role === 'assistant');
      if (idx <= 0) return;

      const truncatedConversation = messages.slice(0, idx);
      const lastUserMsg = [...truncatedConversation].reverse().find((m) => m.role === 'user');
      if (!lastUserMsg) return;

      updateActiveMessages(truncatedConversation);
      await runInference(truncatedConversation, lastUserMsg.content);
    },
    [messages, isLoading, updateActiveMessages, runInference]
  );

  const retryLastMessage = useCallback(() => {
    const lastMsg = lastFailedUserMessageRef.current || (error && error.lastUserMessage);
    if (lastMsg && !isLoading) {
      runInference(messages, lastMsg);
    }
  }, [messages, isLoading, error, runInference]);

  const dismissError = useCallback(() => {
    setError(null);
  }, []);

  return {
    messages,
    streamingMessage,
    isLoading,
    loadingStatus,
    isUploading,
    attachedDocument,
    latestAnimatedId,
    error,
    backendHealth,
    sendMessage,
    stopGeneration,
    editUserMessage,
    regenerateResponse,
    retryLastMessage,
    dismissError,
    handleFileUpload,
    removeAttachedDocument
  };
}
