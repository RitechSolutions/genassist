import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { CSVAnalysisResult, CsvReadingReport } from '@/services/mlModels';
import { CsvReadingFields } from '@/views/AIAgents/Workflows/nodeDialogs/training/components/CsvReadingFields';
import {
  csvReadingForUpload,
  csvReadingRequest,
  currentCsvReading,
  describeCsvReading,
  DETECT_CSV_READING,
  hasCsvReading,
  NO_CSV_READING,
} from '@/views/AIAgents/Workflows/utils/csvReading';
import {
  applyTrainDataSourceType,
  hasTrainDataSourceConfigurationChanged,
} from '@/views/AIAgents/Workflows/utils/trainDataSource';

const report: CsvReadingReport = {
  encoding: 'windows-1252',
  encoding_detected: true,
  dates: [
    { name: 'opened', order: 'day_first', example: '15/04/2026', unclear: false },
    { name: 'closed', order: 'month_first', example: '03/04/2026', unclear: true },
    { name: 'iso', order: null, example: null, unclear: false },
  ],
  numbers: [{ name: 'price', sign: 'comma', example: '1,5' }],
  unclear_numbers: [{ name: 'total', example: '1,500' }],
  left_as_text: [{ name: 'due', kind: 'date', example: 'soon' }],
};

describe('CSV reading settings', () => {
  it('detects a new CSV only while the redesign is on', () => {
    expect(csvReadingForUpload('rows.CSV', true, null)).toEqual(DETECT_CSV_READING);
    expect(csvReadingForUpload('rows.csv', false, null)).toEqual(NO_CSV_READING);
    expect(csvReadingForUpload('book.xlsx', true, null)).toEqual(NO_CSV_READING);
  });

  it('keeps the reading of the CSV a new one replaces', () => {
    const chosen = { ...DETECT_CSV_READING, csvDateOrder: 'day_first' };
    expect(csvReadingForUpload('rows.csv', true, chosen)).toEqual(chosen);
    const before = currentCsvReading({ csvFileName: 'old.csv' });
    expect(csvReadingForUpload('rows.csv', true, before)).toEqual(NO_CSV_READING);
    expect(currentCsvReading({ csvDateOrder: 'day_first' })?.csvDateOrder).toBe('day_first'); // from a template
    expect(currentCsvReading({})).toBeNull();
    expect(currentCsvReading({ csvFileName: 'book.xlsx', csvDateOrder: 'auto' })).toBeNull();
    expect(csvReadingForUpload('book.xlsx', true, chosen)).toEqual(NO_CSV_READING);
  });

  it('sends nothing for a node without settings', () => {
    expect(hasCsvReading({})).toBe(false);
    expect(Object.values(csvReadingRequest('rows.csv', NO_CSV_READING)).filter(Boolean)).toEqual([]);
    expect(csvReadingRequest('rows.csv', DETECT_CSV_READING)).toEqual({
      csv_encoding: 'auto',
      csv_date_order: 'auto',
      csv_decimal_sign: 'auto',
    });
  });

  it('counts a changed setting as a changed source and drops it with the file type', () => {
    expect(hasTrainDataSourceConfigurationChanged({ sourceType: 'csv' }, { sourceType: 'csv', csvDateOrder: 'auto' })).toBe(
      true
    );
    const values = { name: 'n', sourceType: 'csv', ...DETECT_CSV_READING } as Parameters<typeof applyTrainDataSourceType>[0];
    expect(applyTrainDataSourceType(values, 'datasource')).toMatchObject(NO_CSV_READING);
  });

  it('says what was converted and what to check', () => {
    const notes = describeCsvReading(report);
    expect(notes.encoding).toBe('Windows-1252 (Western European)');
    expect(notes.converted).toEqual([
      'Read as dates, day first: "opened"',
      'Read as dates: "iso"',
      'Read as numbers, decimal comma: "price"',
    ]);
    expect(notes.warnings).toHaveLength(4);
    expect(notes.warnings[0]).toContain('The encoding is a best guess');
    expect(notes.warnings[1]).toContain('"closed" could be day first or month first (e.g. 03/04/2026)');
    expect(notes.warnings[2]).toContain('"total" has a comma that could mark decimals or thousands');
    expect(notes.warnings[3]).toContain('"due" stays text: soon');
  });

  it('does not call a point between digits text', () => {
    const { warnings } = describeCsvReading({
      encoding: 'utf-8',
      encoding_detected: true,
      unclear_numbers: [
        { name: 'weight', example: '1.500' },
        { name: 'phone', example: '123 456' },
      ],
    });
    expect(warnings).toEqual([
      expect.stringContaining('It is read as decimals'),
      expect.stringContaining('has spaces that could separate thousands'),
    ]);
  });

  it('shows the detected encoding, the warnings and that only the first rows were read', () => {
    const html = renderToStaticMarkup(
      createElement(CsvReadingFields, {
        settings: DETECT_CSV_READING,
        analysisResult: { csv_reading: report, rows_truncated: true, rows_analyzed: 500 } as CSVAnalysisResult,
        onChange: () => undefined,
      })
    );
    expect(html).toContain('Detected: Windows-1252 (Western European)');
    expect(html).toContain('role="status"');
    expect(html).toContain('Based on the first 500 rows');
  });
});
