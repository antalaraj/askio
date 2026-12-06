import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import WelcomeScreen from '../components/WelcomeScreen';
import ErrorMessage from '../components/ErrorMessage';
import ChatMessage from '../components/ChatMessage';

describe('Askio UI components', () => {
  it('renders WelcomeScreen suggested prompts and triggers selection', () => {
    const onSelect = vi.fn();
    render(<WelcomeScreen onSelectPrompt={onSelect} />);
    const btn = screen.getByText('Live Local Weather');
    fireEvent.click(btn);
    expect(onSelect).toHaveBeenCalledWith('What is the current weather right now?');
  });

  it('renders ErrorMessage with Retry and Dismiss controls', () => {
    const onRetry = vi.fn();
    const onDismiss = vi.fn();
    render(
      <ErrorMessage
        error={{ message: 'Groq quota exhausted', canRetry: true }}
        onRetry={onRetry}
        onDismiss={onDismiss}
      />
    );
    expect(screen.getByText('Groq quota exhausted')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Retry'));
    expect(onRetry).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTitle('Dismiss'));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it('renders assistant ChatMessage with Markdown, web sources, and RAG document citations', () => {
    render(
      <ChatMessage
        message={{
          id: 'm-1',
          role: 'assistant',
          content: 'Revenue grew **25%** per the report.',
          toolsUsed: ['web_search'],
          sources: [{ title: 'Askio Docs', url: 'https://example.com' }],
          documentCitations: [
            { filename: 'q3_report.pdf', page_number: 3, chunk_index: 2, score: 0.85, excerpt: 'Revenue grew 25%' }
          ],
          timestamp: '2026-12-06T12:00:00Z'
        }}
      />
    );

    expect(screen.getByText('25%')).toBeInTheDocument();
    expect(screen.getByText('q3_report.pdf (p.3)')).toBeInTheDocument();
    expect(screen.getByText('Askio Docs')).toBeInTheDocument();
  });
});
