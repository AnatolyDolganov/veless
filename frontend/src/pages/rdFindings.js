export function findingText(finding) {
  const { pos, message, payload, resolved, resolution_note: note } = finding;
  const decimal = (value) => String(value).replace('.', ',');
  const details = [];
  if (payload?.calculated != null && payload?.declared != null) {
    details.push(`По расчёту — ${decimal(payload.calculated)} кг, в чертеже — ${decimal(payload.declared)} кг.`);
  }
  if (payload?.differences) {
    const masses = Object.entries(payload.differences)
      .map(([diameter, value]) => `Ø${diameter}: ${decimal(value)} кг`).join(', ');
    if (masses) details.push(`Разница (масса в спецификации минус масса в ВРС): ${masses}.`);
  }
  if (resolved) details.push(note ? `Закрыто. Обоснование: ${note}` : 'Закрыто.');
  return [`${pos ? `Марка ${pos}: ` : ''}${message}`, ...details].join(' ');
}

export function findingLocation({ sheet_no: sheet, payload }) {
  if (payload?.page_index != null) return `Страница PDF ${payload.page_index + 1}`;
  if (sheet > 0) return `Лист ${sheet}`;
  if (sheet != null) return `Страница PDF ${1 - sheet}`;
  return 'Комплект';
}

export function findingParagraphs(findings) {
  const byLocation = new Map();
  const rank = (f) => f.sheet_no > 0 ? f.sheet_no : 0;
  for (const finding of [...findings].sort((a, b) => rank(a) - rank(b))) {
    const location = findingLocation(finding);
    if (!byLocation.has(location)) byLocation.set(location, []);
    byLocation.get(location).push(findingText(finding));
  }
  return [...byLocation].map(([location, texts]) => ({ location, text: texts.join(' ') }));
}
