export const PAGE_SIZES = [12, 24, 48] as const;
export const DEFAULT_PAGE_SIZE = PAGE_SIZES[0];

export interface PageRange {
  start: number;
  end: number;
  page: number;
  totalPages: number;
  hasPrevious: boolean;
  hasNext: boolean;
}

/** Keep `offset` on a valid page boundary when items are deleted out from under the current page. */
export const clampPageOffset = (offset: number, total: number, pageSize: number): number => {
  if (total <= 0 || offset <= 0 || pageSize <= 0) return 0;
  if (offset < total) return offset;
  return Math.floor((total - 1) / pageSize) * pageSize;
};

/** Compute 1-based item range, page numbers, and Previous/Next availability for a paged list. */
export const getPageRange = (offset: number, itemCount: number, total: number, pageSize: number): PageRange => {
  const safePageSize = pageSize > 0 ? pageSize : DEFAULT_PAGE_SIZE;
  const safeOffset = Math.max(0, offset);
  const start = total === 0 || itemCount === 0 ? 0 : safeOffset + 1;
  const end = total === 0 || itemCount === 0 ? 0 : Math.min(safeOffset + itemCount, total);
  const page = Math.floor(safeOffset / safePageSize) + 1;
  const totalPages = Math.max(1, Math.ceil(total / safePageSize));

  return {
    start,
    end,
    page,
    totalPages,
    hasPrevious: safeOffset > 0,
    hasNext: safeOffset + itemCount < total,
  };
};

/** Remove undefined and empty-string query values before sending list params. */
export const cleanListParams = (params?: object): Record<string, string | number> | undefined => {
  if (!params) return undefined;
  const entries = Object.entries(params).filter(([, value]) => value !== undefined && value !== '');
  return entries.length > 0 ? (Object.fromEntries(entries) as Record<string, string | number>) : undefined;
};
