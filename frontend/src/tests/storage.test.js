import { describe, it, expect, beforeEach } from 'vitest';
import {
  CONVERSATIONS_STORAGE_KEY,
  BACKUP_STORAGE_KEY,
  createLocalBackupSnapshot,
  loadConversationsData,
  saveConversationsData,
  restoreFromLocalBackup
} from '../utils/storage';

describe('LocalStorage backup & migration safety', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('creates an immutable backup snapshot and restores conversations cleanly', () => {
    const sample = {
      conversations: [
        {
          id: 'conv-1',
          title: 'Weather Query',
          createdAt: '2026-12-01T10:00:00Z',
          updatedAt: '2026-12-01T10:01:00Z',
          messages: [{ id: 'm1', role: 'user', content: 'Weather in Ahmedabad?' }]
        }
      ],
      activeConversationId: 'conv-1'
    };

    saveConversationsData(sample);
    const backedUp = createLocalBackupSnapshot();
    expect(backedUp).toBe(true);
    expect(localStorage.getItem(BACKUP_STORAGE_KEY)).toBeTruthy();

    // Corrupt active storage and verify recovery from backup
    localStorage.setItem(CONVERSATIONS_STORAGE_KEY, '{corrupted json');
    const restored = restoreFromLocalBackup();
    expect(restored).not.toBeNull();
    expect(restored.conversations).toHaveLength(1);
    expect(restored.conversations[0].messages[0].content).toBe('Weather in Ahmedabad?');

    const reloaded = loadConversationsData();
    expect(reloaded.conversations[0].id).toBe('conv-1');
  });
});
