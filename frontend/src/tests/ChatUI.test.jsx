import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import WelcomeScreen from '../components/WelcomeScreen';
import ErrorMessage from '../components/ErrorMessage';
import ChatMessage from '../components/ChatMessage';
import ChatHeader from '../components/ChatHeader';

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

  it('renders ChatHeader unobtrusive approximate IP location badge and unavailable fallback without GPS prompts', () => {
    const { rerender } = render(
      <ChatHeader
        onToggleSidebar={vi.fn()}
        isSidebarOpen={false}
        onNewChat={vi.fn()}
        backendHealth={{ status: 'healthy' }}
        activeTitle="Weather Check"
        locationInfo={{
          location: {
            country: 'India',
            country_code: 'IN',
            state_or_region: 'Gujarat',
            district: null,
            city: 'Ahmedabad',
            latitude: 23.0258,
            longitude: 72.5873,
            timezone: 'Asia/Kolkata',
            accuracy_radius_km: 20,
            source: 'ip_geolocation',
            confidence: 'medium',
            detected_at: '2026-12-07T07:30:00Z'
          }
        }}
        theme="dark"
        onToggleTheme={vi.fn()}
        hasMessages={false}
      />
    );

    const badgeBtn = screen.getByRole('button', { name: 'Approximate location info' });
    expect(badgeBtn).toHaveTextContent('Ahmedabad, Gujarat');
    fireEvent.click(badgeBtn);
    expect(screen.getByText('Approximate city')).toBeInTheDocument();
    expect(screen.getByText('Detected city: Ahmedabad')).toBeInTheDocument();
    expect(screen.getByText(/~±20 km approximate radius/)).toBeInTheDocument();
    expect(screen.getByText(/GeoLite2 data created by MaxMind/)).toBeInTheDocument();
    expect(screen.queryByText(/Auto-detect my location/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/exact location/i)).not.toBeInTheDocument();

    // Broad area-level estimate -> Near Ahmedabad
    rerender(
      <ChatHeader
        onToggleSidebar={vi.fn()}
        isSidebarOpen={false}
        onNewChat={vi.fn()}
        backendHealth={{ status: 'healthy' }}
        activeTitle="Weather Check"
        locationInfo={{
          location: {
            country: 'India',
            country_code: 'IN',
            state_or_region: 'Gujarat',
            city: 'Ahmedabad',
            accuracy_radius_km: 200,
            source: 'ip_geolocation',
            confidence: 'low'
          }
        }}
        theme="dark"
        onToggleTheme={vi.fn()}
        hasMessages={false}
      />
    );
    expect(badgeBtn).toHaveTextContent('Near Ahmedabad');
    expect(screen.getByText('Approximate area')).toBeInTheDocument();

    // Region-only -> Gujarat region
    rerender(
      <ChatHeader
        onToggleSidebar={vi.fn()}
        isSidebarOpen={false}
        onNewChat={vi.fn()}
        backendHealth={{ status: 'healthy' }}
        activeTitle="Weather Check"
        locationInfo={{
          location: {
            country: 'India',
            country_code: 'IN',
            state_or_region: 'Gujarat',
            city: null,
            accuracy_radius_km: 300,
            source: 'ip_geolocation',
            confidence: 'low'
          }
        }}
        theme="dark"
        onToggleTheme={vi.fn()}
        hasMessages={false}
      />
    );
    expect(badgeBtn).toHaveTextContent('Gujarat region');
    expect(screen.getByText('Approximate region')).toBeInTheDocument();

    rerender(
      <ChatHeader
        onToggleSidebar={vi.fn()}
        isSidebarOpen={false}
        onNewChat={vi.fn()}
        backendHealth={{ status: 'healthy' }}
        activeTitle="Weather Check"
        locationInfo={{
          location: {
            country: 'India',
            country_code: 'IN',
            state_or_region: null,
            district: null,
            city: null,
            latitude: 21.9974,
            longitude: 79.0011,
            timezone: 'Asia/Kolkata',
            accuracy_radius_km: 1000,
            source: 'ip_geolocation',
            confidence: 'low',
            detected_at: '2026-12-07T07:30:00Z'
          }
        }}
        theme="dark"
        onToggleTheme={vi.fn()}
        hasMessages={false}
      />
    );
    expect(screen.getByText('Approximate country')).toBeInTheDocument();
    expect(screen.getByText('Detected country: India')).toBeInTheDocument();
    expect(screen.getByText(/Only country-level IP data is available/i)).toBeInTheDocument();
    expect(screen.queryByText(/Detected city:/)).not.toBeInTheDocument();

    rerender(
      <ChatHeader
        onToggleSidebar={vi.fn()}
        isSidebarOpen={false}
        onNewChat={vi.fn()}
        backendHealth={{ status: 'healthy', location: { source: 'unavailable', city: null } }}
        activeTitle="Weather Check"
        locationInfo={{ location: { source: 'unavailable', city: null } }}
        theme="dark"
        onToggleTheme={vi.fn()}
        hasMessages={false}
      />
    );

    expect(screen.getAllByText('Location unavailable').length).toBeGreaterThanOrEqual(1);
  });
});
