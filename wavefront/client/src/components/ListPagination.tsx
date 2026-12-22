import { Button } from '@wavefront/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@wavefront/ui/select';
import { PAGE_SIZES, getPageRange } from '@app/lib/pagination';
import React from 'react';

interface ListPaginationProps {
  offset: number;
  pageSize: number;
  itemCount: number;
  total: number;
  isFetching?: boolean;
  pageSizeLabel?: string;
  onPageSizeChange: (pageSize: number) => void;
  onOffsetChange: (offset: number) => void;
}

const ListPagination: React.FC<ListPaginationProps> = ({
  offset,
  pageSize,
  itemCount,
  total,
  isFetching = false,
  pageSizeLabel = 'Items per page',
  onPageSizeChange,
  onOffsetChange,
}) => {
  const range = getPageRange(offset, itemCount, total, pageSize);

  return (
    <div className="frost-text-muted flex shrink-0 flex-wrap items-center justify-between gap-3 pt-4 text-sm max-sm:pb-16">
      <span className="tabular-nums">
        {range.start}–{range.end} of {total}
        {range.totalPages > 1 ? ` · Page ${range.page} of ${range.totalPages}` : ''}
      </span>
      <div className="flex items-center gap-2">
        <Select value={String(pageSize)} onValueChange={(value) => onPageSizeChange(Number(value))}>
          <SelectTrigger aria-label={pageSizeLabel} className="h-8 w-auto gap-1.5 text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {PAGE_SIZES.map((size) => (
              <SelectItem key={size} value={String(size)}>
                {size} per page
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button
          variant="outline"
          size="sm"
          disabled={!range.hasPrevious || isFetching}
          onClick={() => onOffsetChange(Math.max(0, offset - pageSize))}
        >
          Previous
        </Button>
        <Button
          variant="outline"
          size="sm"
          disabled={!range.hasNext || isFetching}
          onClick={() => onOffsetChange(offset + pageSize)}
        >
          Next
        </Button>
      </div>
    </div>
  );
};

export default ListPagination;
