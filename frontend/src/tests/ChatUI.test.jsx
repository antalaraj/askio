import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import WelcomeScreen from '../components/WelcomeScreen';
import ErrorMessage from '../components/ErrorMessage';
import ChatMessage from '../components/ChatMessage';
import ChatHeader from '../components/ChatHeader';
import * as locationUtils from '../utils/location';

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

  it('renders ChatHeader location popover, city search confirm, and manual reset controls', async () => {
    const onRequestLocation = vi.fn().mockResolvedValue({ status: 'AUTO_DETECTED', city: 'Ahmedabad' });
    const onSetManualLocation = vi.fn();
    const onClearManualLocation = vi.fn();

    vi.spyOn(locationUtils, 'searchCities').mockResolvedValueOnce([
      {
        name: 'Ahmedabad',
        city: 'Ahmedabad',
        district: 'Ahmedabad',
        state: 'Gujarat',
        country: 'India',
        label: 'Ahmedabad, Gujarat, India',
        latitude: 23.0258,
        longitude: 72.5873
      }
    ]);

    render(
      <ChatHeader
        onToggleSidebar={vi.fn()}
        isSidebarOpen={false}
        onNewChat={vi.fn()}
        backendHealth={{ status: 'healthy' }}
        activeTitle="Weather Check"
        locationInfo={{
          location: {
            latitude: 23.0258,
            longitude: 72.5873,
            city: 'Ahmedabad',
            locality: 'Navrangpura',
            state: 'Gujarat',
            country: 'India',
            accuracy_m: 35,
            accuracy_quality: 'good',
            source: 'manual',
            status: 'MANUALLY_SELECTED',
            timestamp: '2026-12-06T12:00:00Z'
          }
        }}
        onRequestLocation={onRequestLocation}
        onSetManualLocation={onSetManualLocation}
        onClearManualLocation={onClearManualLocation}
        theme="dark"
        onToggleTheme={vi.fn()}
        hasMessages={false}
      />
    );

    fireEvent.click(screen.getByRole('button', { name: 'Manage location' }));
    expect(screen.getByText('Manually selected')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Reset/i })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Search city'), { target: { value: 'Ahmedabad' } });
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));

    const resultBtn = await screen.findByText('Ahmedabad, Gujarat, India');
    fireEvent.click(resultBtn);
    fireEvent.click(screen.getByRole('button', { name: /Confirm Ahmedabad/i }));
    expect(onSetManualLocation).toHaveBeenCalledWith(
      expect.objectContaining({ city: 'Ahmedabad', latitude: 23.0258, longitude: 72.5873 })
    );
  });
});
