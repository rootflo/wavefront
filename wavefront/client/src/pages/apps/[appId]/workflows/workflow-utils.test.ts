import { describe, expect, it } from 'vitest';
import {
  DEFAULT_WORKFLOW_PAGE_SIZE,
  WORKFLOW_PAGE_SIZES,
  clampWorkflowOffset,
  getWorkflowPageRange,
} from './workflow-utils';

describe('workflow paging helpers', () => {
  it('exposes the expected page sizes', () => {
    expect(WORKFLOW_PAGE_SIZES).toEqual([12, 24, 48]);
    expect(DEFAULT_WORKFLOW_PAGE_SIZE).toBe(12);
  });

  it('computes range and page metadata across boundaries', () => {
    expect(getWorkflowPageRange(0, 0, 0, 12)).toEqual({
      start: 0,
      end: 0,
      page: 1,
      totalPages: 1,
      hasPrevious: false,
      hasNext: false,
    });

    expect(getWorkflowPageRange(0, 12, 30, 12)).toEqual({
      start: 1,
      end: 12,
      page: 1,
      totalPages: 3,
      hasPrevious: false,
      hasNext: true,
    });

    expect(getWorkflowPageRange(12, 12, 30, 12)).toEqual({
      start: 13,
      end: 24,
      page: 2,
      totalPages: 3,
      hasPrevious: true,
      hasNext: true,
    });

    expect(getWorkflowPageRange(24, 6, 30, 12)).toEqual({
      start: 25,
      end: 30,
      page: 3,
      totalPages: 3,
      hasPrevious: true,
      hasNext: false,
    });
  });

  it('clamps out-of-range offsets back to the last valid page', () => {
    expect(clampWorkflowOffset(0, 12, 12)).toBe(0);
    expect(clampWorkflowOffset(12, 13, 12)).toBe(12);
    expect(clampWorkflowOffset(12, 12, 12)).toBe(0);
    expect(clampWorkflowOffset(24, 15, 12)).toBe(12);
    expect(clampWorkflowOffset(12, 0, 12)).toBe(0);
  });
});
