"use client";

import { useId, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { ChevronDown, ChevronLeft, ChevronRight, ChevronUp, ChevronsUpDown } from "lucide-react";

export type DataTableColumn<Row> = {
  id: string;
  header: string;
  className?: string;
  sortValue?: (row: Row) => string | number | null | undefined;
  cell: (row: Row) => ReactNode;
};

type DataTableProps<Row> = {
  rows: Row[];
  columns: DataTableColumn<Row>[];
  getRowId: (row: Row) => string;
  rowClassName?: (row: Row) => string;
  tableClassName: string;
  wrapperClassName: string;
  ariaLabel: string;
  pageSize?: number;
  pageSizeOptions?: number[];
  emptyLabel?: string;
};

const DEFAULT_PAGE_SIZES = [10, 25, 50];

export function DataTable<Row>({
  rows,
  columns,
  getRowId,
  rowClassName,
  tableClassName,
  wrapperClassName,
  ariaLabel,
  pageSize = 10,
  pageSizeOptions = DEFAULT_PAGE_SIZES,
  emptyLabel = "No records to display."
}: DataTableProps<Row>) {
  const selectId = useId();
  const [sort, setSort] = useState<{ id: string; direction: "ascending" | "descending" } | null>(null);
  const [page, setPage] = useState(1);
  const [rowsPerPage, setRowsPerPage] = useState(pageSize);

  const sortedRows = useMemo(() => {
    if (!sort) return rows;
    const column = columns.find((item) => item.id === sort.id);
    if (!column?.sortValue) return rows;

    return [...rows].sort((left, right) => {
      const leftValue = column.sortValue?.(left);
      const rightValue = column.sortValue?.(right);
      const leftMissing = leftValue === null || leftValue === undefined || leftValue === "";
      const rightMissing = rightValue === null || rightValue === undefined || rightValue === "";
      if (leftMissing || rightMissing) {
        if (leftMissing && rightMissing) return 0;
        return leftMissing ? 1 : -1;
      }
      const comparison = typeof leftValue === "number" && typeof rightValue === "number"
        ? leftValue - rightValue
        : String(leftValue).localeCompare(String(rightValue), undefined, {
            numeric: true,
            sensitivity: "base"
          });
      return sort.direction === "ascending" ? comparison : -comparison;
    });
  }, [columns, rows, sort]);

  const pageCount = Math.max(1, Math.ceil(sortedRows.length / rowsPerPage));
  const currentPage = Math.min(page, pageCount);
  const startIndex = (currentPage - 1) * rowsPerPage;
  const visibleRows = sortedRows.slice(startIndex, startIndex + rowsPerPage);
  const firstVisible = sortedRows.length === 0 ? 0 : startIndex + 1;
  const lastVisible = Math.min(startIndex + rowsPerPage, sortedRows.length);

  const changeSort = (column: DataTableColumn<Row>) => {
    if (!column.sortValue) return;
    setPage(1);
    setSort((current) => ({
      id: column.id,
      direction: current?.id === column.id && current.direction === "ascending"
        ? "descending"
        : "ascending"
    }));
  };

  return (
    <div className="atlas-data-table">
      <div className={wrapperClassName}>
        <table className={tableClassName} aria-label={ariaLabel}>
          <thead>
            <tr>
              {columns.map((column) => {
                const active = sort?.id === column.id;
                const direction = active ? sort.direction : undefined;
                return (
                  <th key={column.id} scope="col" className={column.className} aria-sort={direction}>
                    {column.sortValue ? (
                      <button
                        type="button"
                        className="atlas-data-table-sort"
                        onClick={() => changeSort(column)}
                        aria-label={`Sort by ${column.header}`}
                      >
                        {column.header}
                        {active
                          ? direction === "ascending"
                            ? <ChevronUp size={13} aria-hidden="true" />
                            : <ChevronDown size={13} aria-hidden="true" />
                          : <ChevronsUpDown size={13} aria-hidden="true" />}
                      </button>
                    ) : column.header}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {visibleRows.map((row) => (
              <tr key={getRowId(row)} className={rowClassName?.(row)}>
                {columns.map((column) => (
                  <td key={column.id} className={column.className}>{column.cell(row)}</td>
                ))}
              </tr>
            ))}
            {visibleRows.length === 0 ? <tr><td colSpan={columns.length}>{emptyLabel}</td></tr> : null}
          </tbody>
        </table>
      </div>
      <div className="atlas-data-table-footer">
        <label className="atlas-data-table-page-size" htmlFor={selectId}>
          <span>Rows per page</span>
          <select
            id={selectId}
            value={rowsPerPage}
            onChange={(event) => {
              setRowsPerPage(Number(event.target.value));
              setPage(1);
            }}
          >
            {[...new Set([...pageSizeOptions, pageSize])].sort((left, right) => left - right).map((size) => (
              <option key={size} value={size}>{size}</option>
            ))}
          </select>
        </label>
        <span className="atlas-data-table-range" role="status" aria-live="polite">
          {firstVisible}–{lastVisible} of {sortedRows.length} records
        </span>
        <div className="atlas-data-table-pagination" aria-label="Table pagination">
          <span>Page {currentPage} of {pageCount}</span>
          <button
            type="button"
            onClick={() => setPage((value) => Math.max(1, value - 1))}
            disabled={currentPage <= 1}
            aria-label="Previous page"
          >
            <ChevronLeft size={14} aria-hidden="true" />
          </button>
          <button
            type="button"
            onClick={() => setPage((value) => Math.min(pageCount, value + 1))}
            disabled={currentPage >= pageCount}
            aria-label="Next page"
          >
            <ChevronRight size={14} aria-hidden="true" />
          </button>
        </div>
      </div>
    </div>
  );
}
