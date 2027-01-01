/** The data files every import control accepts. */
export const DATA_FILE_ACCEPT = ".csv,.xlsx,.xls,.parquet,.pq,.sqlite,.sqlite3,.db,.sav,.zsav,.dta";

/** SQLite holds named tables; a workbook holds sheets. */
export const isDatabaseFile = (filename: string): boolean => /\.(sqlite3?|db)$/i.test(filename);

/** Parquet and SQLite columns already have names and types, so the server refuses to transpose them. */
export const hasTypedColumns = (filename: string): boolean => isDatabaseFile(filename) || /\.(parquet|pq)$/i.test(filename);

export const tableLabel = (filename: string): "Table" | "Sheet" => isDatabaseFile(filename) ? "Table" : "Sheet";

/** A workbook or a database may hold several tables; every other format holds one. */
export const mayHoldTables = (filename: string): boolean => isDatabaseFile(filename) || /\.xlsx?$/i.test(filename);
