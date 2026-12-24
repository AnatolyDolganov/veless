// Source columns remain in saved layouts, but are shown only in row details.
export const SUMMARY_SOURCES = ['name', 'plan', 'total', 'balance'];
export const summaryColumns = (columns) => columns.filter((column) => SUMMARY_SOURCES.includes(column.source));

export function saveSummaryColumns(columns, original) {
  return [...columns, ...original.filter((column) => !SUMMARY_SOURCES.includes(column.source))];
}

export function sourceValues(row, history, pdf) {
  if (pdf || row.web_only) {
    return { excel: row.excel, overlap: row.overlap, web: row.web, unplanned: row.unplanned };
  }
  return {
    excel: history[row.id], overlap: history[`${row.id}_overlap`],
    web: history[`${row.id}_web`], unplanned: history[`${row.id}_without_plan`],
  };
}
