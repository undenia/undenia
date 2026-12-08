// SPDX-License-Identifier: Apache-2.0
import { useMemo, useState, type ReactNode } from 'react';
import { useIntl } from 'react-intl';
import { useT } from '../i18n/useT';
import { cx } from '../utils/cx';
import { Button } from './Button';

export type SortDirection = 'ascending' | 'descending';
export type SortValue = string | number | Date | null | undefined;

export interface TableColumn<T> {
  id: string;
  /** Plain-text header; also used in the sort button's accessible name. */
  header: string;
  cell: (row: T) => ReactNode;
  /** Value used for sorting. A column is sortable only when this is set. */
  sortValue?: (row: T) => SortValue;
  align?: 'start' | 'end';
  /** Marks the cells of this column as row headers (`<th scope="row">`). */
  rowHeader?: boolean;
}

export interface TableSort {
  columnId: string;
  direction: SortDirection;
}

export interface TableProps<T> {
  /** Describes the table for assistive technology. */
  caption: ReactNode;
  /** Keeps the caption for screen readers only. */
  hideCaption?: boolean;
  columns: readonly TableColumn<T>[];
  rows: readonly T[];
  getRowId: (row: T) => string;
  /** Rows per page. `0` disables pagination. Defaults to 25. */
  pageSize?: number;
  initialSort?: TableSort;
  emptyMessage?: ReactNode;
  className?: string;
}

function compareValues(a: SortValue, b: SortValue, collator: Intl.Collator): number {
  if (a === b) return 0;
  if (a === null || a === undefined) return 1;
  if (b === null || b === undefined) return -1;
  if (a instanceof Date && b instanceof Date) return a.getTime() - b.getTime();
  if (typeof a === 'number' && typeof b === 'number') return a - b;
  return collator.compare(String(a), String(b));
}

/** Sorts rows without mutating the input. Exported for tests and server-side reuse. */
export function sortRows<T>(
  rows: readonly T[],
  column: TableColumn<T> | undefined,
  direction: SortDirection,
  locale: string,
): T[] {
  const list = [...rows];
  if (!column?.sortValue) return list;
  const collator = new Intl.Collator(locale, { numeric: true, sensitivity: 'base' });
  const get = column.sortValue;
  const factor = direction === 'ascending' ? 1 : -1;
  // Stable sort: equal values keep their original order.
  return list
    .map((row, index) => ({ row, index, value: get(row) }))
    .sort((x, y) => {
      const nullX = x.value === null || x.value === undefined;
      const nullY = y.value === null || y.value === undefined;
      if (nullX !== nullY) return nullX ? 1 : -1; // empty values always last
      return compareValues(x.value, y.value, collator) * factor || x.index - y.index;
    })
    .map((e) => e.row);
}

function SortIcon({ direction }: { direction: SortDirection | undefined }) {
  return (
    <svg
      className="ud-table__sort-icon"
      viewBox="0 0 12 12"
      width="12"
      height="12"
      aria-hidden="true"
      focusable="false"
    >
      <path d="M6 2l3 3.5H3z" fill="currentColor" opacity={direction === 'ascending' ? 1 : 0.35} />
      <path d="M6 10L3 6.5h6z" fill="currentColor" opacity={direction === 'descending' ? 1 : 0.35} />
    </svg>
  );
}

export function Table<T>({
  caption,
  hideCaption = false,
  columns,
  rows,
  getRowId,
  pageSize = 25,
  initialSort,
  emptyMessage,
  className,
}: TableProps<T>) {
  const t = useT();
  const intl = useIntl();
  const [sort, setSort] = useState<TableSort | undefined>(initialSort);
  const [page, setPage] = useState(1);

  const sorted = useMemo(
    () =>
      sort
        ? sortRows(
            rows,
            columns.find((c) => c.id === sort.columnId),
            sort.direction,
            intl.locale,
          )
        : [...rows],
    [rows, columns, sort, intl.locale],
  );

  const paginated = pageSize > 0;
  const pageCount = paginated ? Math.max(1, Math.ceil(sorted.length / pageSize)) : 1;
  const currentPage = Math.min(page, pageCount);
  const start = paginated ? (currentPage - 1) * pageSize : 0;
  const visible = paginated ? sorted.slice(start, start + pageSize) : sorted;

  const toggleSort = (columnId: string) => {
    setSort((current) =>
      current?.columnId === columnId
        ? { columnId, direction: current.direction === 'ascending' ? 'descending' : 'ascending' }
        : { columnId, direction: 'ascending' },
    );
    setPage(1);
  };

  return (
    <div className={cx('ud-table', className)}>
      <div className="ud-table__scroll">
        <table className="ud-table__table">
          <caption className={cx('ud-table__caption', hideCaption && 'ud-visually-hidden')}>{caption}</caption>
          <thead>
            <tr>
              {columns.map((column) => {
                const direction = sort?.columnId === column.id ? sort.direction : undefined;
                return (
                  <th
                    key={column.id}
                    scope="col"
                    aria-sort={column.sortValue ? (direction ?? 'none') : undefined}
                    className={cx('ud-table__th', column.align === 'end' && 'ud-table__cell--end')}
                  >
                    {column.sortValue ? (
                      <button type="button" className="ud-table__sort" onClick={() => toggleSort(column.id)}>
                        {column.header}
                        <SortIcon direction={direction} />
                      </button>
                    ) : (
                      column.header
                    )}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {visible.length === 0 ? (
              <tr>
                <td colSpan={columns.length} className="ud-table__empty">
                  {emptyMessage ?? t('ui.table.empty')}
                </td>
              </tr>
            ) : (
              visible.map((row) => (
                <tr key={getRowId(row)}>
                  {columns.map((column) => {
                    const cls = cx('ud-table__td', column.align === 'end' && 'ud-table__cell--end');
                    return column.rowHeader ? (
                      <th key={column.id} scope="row" className={cls}>
                        {column.cell(row)}
                      </th>
                    ) : (
                      <td key={column.id} className={cls}>
                        {column.cell(row)}
                      </td>
                    );
                  })}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
      {paginated && sorted.length > pageSize && (
        <nav className="ud-table__pagination" aria-label={t('ui.table.pagination')}>
          <p className="ud-table__range" aria-live="polite">
            {t('ui.table.rangeStatus', {
              from: start + 1,
              to: Math.min(start + pageSize, sorted.length),
              total: sorted.length,
            })}
            <span className="ud-visually-hidden">
              {', '}
              {t('ui.table.pageStatus', { page: currentPage, pageCount })}
            </span>
          </p>
          <div className="ud-table__pager">
            <Button size="sm" disabled={currentPage <= 1} onClick={() => setPage(currentPage - 1)}>
              {t('ui.table.previous')}
            </Button>
            <span className="ud-table__page" aria-hidden="true">
              {t('ui.table.pageStatus', { page: currentPage, pageCount })}
            </span>
            <Button size="sm" disabled={currentPage >= pageCount} onClick={() => setPage(currentPage + 1)}>
              {t('ui.table.next')}
            </Button>
          </div>
        </nav>
      )}
    </div>
  );
}
