import { describe, it, expect, vi, beforeEach } from 'vitest';
import { streamChatMessage, ChatApiError } from '../services/chatService';

function createSseStream(chunks) {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const c of chunks) {
        controller.enqueue(encoder.encode(c));
      }
      controller.close();
    }
  });
}

describe('streamChatMessage SSE client', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('streams tokens, tool updates, and citations before completing', async () => {
    const sseBody = createSseStream([
      'event: message_start\ndata: {"model":"qwen/qwen3.8-27b"}\n\n',
      'event: tool_start\ndata: {"tool":"web_search","iteration":1}\n\n',
      'event: source\ndata: {"sources":[{"title":"Askio Docs","url":"https://example.com"}],"document_citations":[]}\n\n',
      'event: token\ndata: {"delta":"Hello "}\n\n',
      'event: token\ndata: {"delta":"Askio!"}\n\n',
      'event: message_complete\ndata: {"content":"Hello Askio!","tools_used":["web_search"],"sources":[{"title":"Askio Docs","url":"https://example.com"}],"document_citations":[],"usage":{"total_tokens":22}}\n\n'
    ]);

    globalThis.fetch = vi.fn().mockResolvedValue({
      ok: true,
      body: sseBody
    });

    const tokens = [];
    const tools = [];
    const result = await streamChatMessage(
      [{ role: 'user', content: 'Hi' }],
      null,
      null,
      null,
      {
        onToolStart: (ev) => tools.push(ev.tool),
        onToken: (_delta, full) => tokens.push(full)
      }
    );

    expect(tools).toEqual(['web_search']);
    expect(tokens).toEqual(['Hello ', 'Hello Askio!']);
    expect(result.content).toBe('Hello Askio!');
    expect(result.toolsUsed).toEqual(['web_search']);
    expect(result.sources).toHaveLength(1);
  });

  it('rejects incomplete stream on error event and preserves partialContent separately', async () => {
    const sseBody = createSseStream([
      'event: message_start\ndata: {"model":"qwen/qwen3.8-27b"}\n\n',
      'event: token\ndata: {"delta":"Partial text "}\n\n',
      'event: error\ndata: {"error":"Groq quota exceeded","code":"groq_quota_exhausted","partial_discarded":true}\n\n'
    ]);

    globalThis.fetch = vi.fn().mockResolvedValue({
      ok: true,
      body: sseBody
    });

    await expect(
      streamChatMessage([{ role: 'user', content: 'Hi' }])
    ).rejects.toMatchObject({
      name: 'ChatApiError',
      message: 'Groq quota exceeded',
      partialContent: 'Partial text '
    });
  });

  it('rejects aborted requests cleanly without returning partial output as completed', async () => {
    const controller = new AbortController();
    controller.abort();
    await expect(
      streamChatMessage([{ role: 'user', content: 'Hi' }], null, null, controller.signal)
    ).rejects.toBeInstanceOf(ChatApiError);
  });
});
