import type { CSVAnalysisResult, CsvReadingReport } from '@/services/mlModels';

/**
 * How Train Data Source reads an uploaded CSV (backend: csv_reading.py). Each
 * setting covers the whole file; null keeps the reading nodes had before the
 * settings existed: UTF-8 only, dates and comma numbers left as text.
 */
export interface CsvReadingSettings {
  csvEncoding: string | null;
  csvDateOrder: string | null;
  csvDecimalSign: string | null;
}

export const NO_CSV_READING: CsvReadingSettings = {
  csvEncoding: null,
  csvDateOrder: null,
  csvDecimalSign: null,
};

export const DETECT_CSV_READING: CsvReadingSettings = {
  csvEncoding: 'auto',
  csvDateOrder: 'auto',
  csvDecimalSign: 'auto',
};

/** Stands for null in a select, whose items can't have an empty value. */
export const KEEP_AS_TEXT = 'text';

export const CSV_ENCODING_OPTIONS = [
  { value: 'auto', label: 'Detect' },
  { value: 'utf-8', label: 'UTF-8' },
  { value: 'utf-16', label: 'UTF-16' },
  { value: 'windows-1252', label: 'Windows-1252 (Western European)' },
  { value: 'windows-1250', label: 'Windows-1250 (Central European)' },
  { value: 'windows-1251', label: 'Windows-1251 (Cyrillic)' },
  { value: 'windows-1254', label: 'Windows-1254 (Turkish)' },
];

export const CSV_DATE_ORDER_OPTIONS = [
  { value: 'auto', label: 'Detect' },
  { value: 'day_first', label: 'Day first (31/12/2026)' },
  { value: 'month_first', label: 'Month first (12/31/2026)' },
  { value: KEEP_AS_TEXT, label: 'Leave as text' },
];

export const CSV_DECIMAL_SIGN_OPTIONS = [
  { value: 'auto', label: 'Detect' },
  { value: 'comma', label: 'Comma (1.234,5)' },
  { value: 'point', label: 'Point (1,234.5)' },
  { value: KEEP_AS_TEXT, label: 'Leave as text' },
];

export function isCsvFile(fileName?: string | null): boolean {
  return /\.csv$/i.test(fileName ?? '');
}

/** The reading a node has now, also when it came without a file (a template); null when it has none. */
export function currentCsvReading(
  data: Partial<CsvReadingSettings> & { csvFileName?: string | null }
): CsvReadingSettings | null {
  if (data.csvFileName ? !isCsvFile(data.csvFileName) : !hasCsvReading(data)) return null;
  return {
    csvEncoding: data.csvEncoding ?? null,
    csvDateOrder: data.csvDateOrder ?? null,
    csvDecimalSign: data.csvDecimalSign ?? null,
  };
}

export function hasCsvReading(settings: Partial<CsvReadingSettings>): boolean {
  return Boolean(settings.csvEncoding || settings.csvDateOrder || settings.csvDecimalSign);
}

/**
 * How a newly uploaded file is read. A CSV that replaces one keeps that one's
 * reading, chosen or not, so refreshing the data doesn't change column types;
 * a node's first CSV is detected while the ML redesign is on.
 */
export function csvReadingForUpload(
  fileName: string,
  mlRedesign: boolean,
  replaced: CsvReadingSettings | null
): CsvReadingSettings {
  if (!isCsvFile(fileName)) return NO_CSV_READING;
  return replaced ?? (mlRedesign ? DETECT_CSV_READING : NO_CSV_READING);
}

export function csvReadingRequest(fileName: string | null | undefined, settings: Partial<CsvReadingSettings>) {
  if (!isCsvFile(fileName)) return {};
  return {
    csv_encoding: settings.csvEncoding || undefined,
    csv_date_order: settings.csvDateOrder || undefined,
    csv_decimal_sign: settings.csvDecimalSign || undefined,
  };
}

/**
 * Whether the uploaded CSV itself holds what the node gives the next one, so a
 * later node can be previewed from the upload before the source has run. Not
 * so once an encoding, date or number is converted, or may be past the preview.
 */
export function uploadMatchesOutput(
  settings: Partial<CsvReadingSettings>,
  analysis?: Pick<CSVAnalysisResult, 'csv_reading' | 'rows_truncated'> | null
): boolean {
  if (!hasCsvReading(settings)) return true;
  const report = analysis?.csv_reading;
  if (!report || analysis?.rows_truncated) return false;
  return report.encoding === 'utf-8' && !report.dates?.length && !report.numbers?.length;
}

const quoted = (names: string[]): string => names.map((name) => `"${name}"`).join(', ');

export interface CsvReadingNotes {
  encoding?: string;
  /** What was converted. */
  converted: string[];
  /** What the user should check. */
  warnings: string[];
}

/** The report of a preview as the lines shown under the settings. */
export function describeCsvReading(report: CsvReadingReport): CsvReadingNotes {
  const converted: string[] = [];
  const warnings: string[] = [];
  const dates = report.dates ?? [];
  const numbers = report.numbers ?? [];

  const dateGroups: Array<[string, typeof dates]> = [
    ['day first', dates.filter((d) => d.order === 'day_first')],
    ['month first', dates.filter((d) => d.order === 'month_first' && !d.unclear)],
    ['', dates.filter((d) => !d.order)],
  ];
  for (const [order, group] of dateGroups) {
    if (group.length === 0) continue;
    converted.push(`Read as dates${order && `, ${order}`}: ${quoted(group.map((d) => d.name))}`);
  }
  for (const sign of ['comma', 'point'] as const) {
    const group = numbers.filter((n) => n.sign === sign);
    if (group.length === 0) continue;
    converted.push(`Read as numbers, decimal ${sign}: ${quoted(group.map((n) => n.name))}`);
  }

  if (report.encoding_detected && report.encoding === 'windows-1252') {
    // Every single-byte encoding reads as this one, some with wrong letters.
    warnings.push(
      "The encoding is a best guess. Check the letters in the preview, and choose the file's encoding if they look wrong."
    );
  }
  for (const date of dates.filter((d) => d.unclear)) {
    warnings.push(
      `"${date.name}" could be day first or month first (e.g. ${date.example}). It is read month first; choose a date format to confirm or change it.`
    );
  }
  for (const number of report.unclear_numbers ?? []) {
    if (/\s/.test(number.example)) {
      warnings.push(
        `"${number.name}" has spaces that could separate thousands (e.g. ${number.example}), so it stays text. Remove them in the file to read it as numbers.`
      );
      continue;
    }
    warnings.push(
      number.example.includes(',')
        ? `"${number.name}" has a comma that could mark decimals or thousands (e.g. ${number.example}), so it stays text. Choose a decimal sign to read it as numbers.`
        : `"${number.name}" has a point that could mark decimals or thousands (e.g. ${number.example}). It is read as decimals; choose a decimal sign if that is wrong.`
    );
  }
  for (const column of report.left_as_text ?? []) {
    warnings.push(
      `"${column.name}" stays text: ${column.example} can't be read as a ${column.kind} like the rest of the column.`
    );
  }

  const encoding = report.encoding_detected
    ? CSV_ENCODING_OPTIONS.find((option) => option.value === report.encoding)?.label
    : undefined;
  return { encoding, converted, warnings };
}
