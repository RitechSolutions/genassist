import React from 'react';
import { Label } from '@/components/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/select';
import type { CSVAnalysisResult } from '@/services/mlModels';
import { AlertTriangle } from 'lucide-react';
import {
  CSV_DATE_ORDER_OPTIONS,
  CSV_DECIMAL_SIGN_OPTIONS,
  CSV_ENCODING_OPTIONS,
  CsvReadingSettings,
  describeCsvReading,
  KEEP_AS_TEXT,
} from '../../../utils/csvReading';

interface CsvReadingFieldsProps {
  settings: CsvReadingSettings;
  analysisResult: CSVAnalysisResult | null | undefined;
  onChange: (settings: CsvReadingSettings) => void;
}

/** How the uploaded CSV is read, and what that did to its columns. */
export const CsvReadingFields: React.FC<CsvReadingFieldsProps> = ({ settings, analysisResult, onChange }) => {
  const report = analysisResult?.csv_reading;
  const notes = report ? describeCsvReading(report) : null;

  const fields = [
    {
      key: 'csvEncoding' as const,
      label: 'Encoding',
      options: CSV_ENCODING_OPTIONS,
      value: settings.csvEncoding ?? 'utf-8',
      hint: notes?.encoding && `Detected: ${notes.encoding}`,
    },
    {
      key: 'csvDateOrder' as const,
      label: 'Date Format',
      options: CSV_DATE_ORDER_OPTIONS,
      value: settings.csvDateOrder ?? KEEP_AS_TEXT,
    },
    {
      key: 'csvDecimalSign' as const,
      label: 'Decimal Sign',
      options: CSV_DECIMAL_SIGN_OPTIONS,
      value: settings.csvDecimalSign ?? KEEP_AS_TEXT,
    },
  ];

  return (
    <div className="space-y-3" data-testid="csv-reading">
      {fields.map(({ key, label, options, value, hint }) => (
        <div className="space-y-2" key={key}>
          <Label htmlFor={key}>{label}</Label>
          <Select
            value={value}
            onValueChange={(next) => onChange({ ...settings, [key]: next === KEEP_AS_TEXT ? null : next })}
          >
            <SelectTrigger id={key} className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {options.map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {option.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
        </div>
      ))}
      {notes && notes.converted.length > 0 && (
        <ul className="space-y-1 text-xs text-muted-foreground">
          {notes.converted.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
      {notes && notes.warnings.length > 0 && (
        <ul className="space-y-1 rounded border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900" role="status">
          {notes.warnings.map((line) => (
            <li key={line} className="flex gap-2">
              <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
              <span>{line}</span>
            </li>
          ))}
        </ul>
      )}
      {notes && analysisResult?.rows_truncated && analysisResult.rows_analyzed != null && (
        <p className="text-xs text-muted-foreground">
          Based on the first {analysisResult.rows_analyzed.toLocaleString()} rows. A run checks the whole file.
        </p>
      )}
    </div>
  );
};
