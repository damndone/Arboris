import type { ColumnPreview, ExcludedColumn } from "../api";
import { formatCount, formatEstimate } from "../format/numbers";

function previewNumber(value: string | number | undefined): string {
  if (typeof value === "string") return value;
  if (value == null || (value !== 0 && Math.abs(value) < .005)) return formatEstimate(value);
  return value.toFixed(2);
}

export function formatColumnMeta(column: ColumnPreview): string {
  const base = `${column.dtype} · ${column.uniqueCount} unique`;
  if (column.mean !== undefined) {
    return `${base} · mean ${previewNumber(column.mean)} / std ${previewNumber(column.std)}`;
  }
  return `${base} · ${(column.missingRate * 100).toFixed(0)}% missing`;
}

export function ColumnRolePicker({
  columns,
  excludedColumns,
  sampleRows,
  totalRows,
  y,
  xColumns,
  onY,
  onX,
}: {
  columns: ColumnPreview[];
  excludedColumns?: ExcludedColumn[];
  sampleRows?: number;
  totalRows?: number;
  y: string;
  xColumns: string[];
  onY: (column: string) => void;
  onX: (column: string, checked: boolean) => void;
}) {
  if (columns.length === 0) return null;
  return (
    <section className="column-role-picker" aria-label="column selector">
      {sampleRows !== undefined && totalRows !== undefined && sampleRows < totalRows && (
        <span className="column-meta">First {sampleRows.toLocaleString("en-US")} of {totalRows.toLocaleString("en-US")} rows</span>
      )}
      <div className="column-role-picker__list">
        {columns.map((column) => (
          <div key={column.name} className="column-option">
            <div>
              <strong>{column.name}</strong>
              <span className="column-meta">{formatColumnMeta(column)}</span>
            </div>
            <label className="inline-choice">
              <input
                type="radio"
                name="dependent-column"
                checked={y === column.name}
                onChange={() => onY(column.name)}
              />
              y
            </label>
            <label className="inline-choice">
              <input
                data-testid={`column-x-${column.name}`}
                type="checkbox"
                checked={xColumns.includes(column.name)}
                disabled={y === column.name}
                onChange={(event) => onX(column.name, event.target.checked)}
              />
              x
            </label>
          </div>
        ))}
      </div>
      {excludedColumns && excludedColumns.length > 0 && (
        <details className="excluded-columns">
          <summary>
            {excludedColumns.length} {excludedColumns.length === 1 ? "column" : "columns"} excluded from auto-suggest
          </summary>
          <ul>
            {excludedColumns.map((col) => (
              <li key={col.name}>
                <span className="excluded-name">{col.name}</span>
                <span className="excluded-reason"> — {col.reason}</span>
                <button
                  type="button"
                  className="add-back-btn"
                  onClick={() => onX(col.name, true)}
                >
                  + add to X
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
