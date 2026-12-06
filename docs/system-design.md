# Askio System Design

## Request Lifecycle & SSE Streaming Sequence

```mermaid
sequenceDiagram
    participant C as React Client
    participant F as Flask (/api/chat/stream)
    participant A as Auth & CSRF + RateLimit
    participant R as BM25 RAG Service
    participant G as Groq API
    participant DB as SQLAlchemy DB

    C->>F: POST /api/chat/stream (messages, client_info, document_id, X-CSRF-Token)
    F->>A: Validate Origin, RateLimit, Cookie Session, CSRF & Ownership
    A-->>F: Validated User & Context
    opt document_id or inline text
        F->>R: Retrieve top-K (K=5, score>=0.15) excerpts
        R-->>F: Ranked Excerpts + Page Citations
    end
    F-->>C: SSE event: message_start
    loop Up to 5 Tool Iterations
        F->>G: chat.completions.create(stream=False, tools=active_tools)
        alt Tool Call Requested
            F-->>C: SSE event: tool_start
            F->>F: Execute validated tool (Search/Weather/Calc/URL)
            F-->>C: SSE event: tool_result
        else Direct Final Answer
            F-->>C: SSE event: source (web + RAG citations)
        end
    end
    F-->>C: SSE event: token (delta chunks)
    F-->>C: SSE event: usage
    Note over F,DB: Persists turns ONLY on clean completion
    F->>DB: Commit user + assistant(status="complete") + ProviderUsage
    F-->>C: SSE event: message_complete
```

## Reliability Patterns & Limitations

- **Timeout Governance:** `httpx`/Groq client timeout defaults to `35s`; total SSE stream deadline is `75s` (safely under Gunicorn's `90s` worker timeout).
- **Incomplete Stream Guard:** During streaming, tokens are buffered transiently. If a disconnect (`GeneratorExit`), timeout, `AbortController` cancel, or Groq quota error occurs mid-stream, Askio never writes the partial draft as a completed assistant message in the database or `localStorage`.
- **In-Memory Rate Limiter Caveat:** `SlidingWindowRateLimiter` in `backend/core/rate_limiter.py` operates per Gunicorn worker process (bounded to `10,000` IP buckets). Because Askio runs without mandatory paid Redis under the ₹0 budget, limits are per-worker rather than globally synchronized across multi-node clusters.
- **Process Cold Starts:** Render free-tier web services sleep after 15 minutes of inactivity (~30–60s cold start). Frontend `ErrorMessage` exposes a one-click **Retry** without duplicating user turns.
