import { describe, expect, it } from 'vitest';
import type { FieldSchema } from '@/interfaces/dynamicFormSchemas.interface';
import { connectionDefaults } from '@/views/LlmProviders/helpers/llmProviderFormDefaults';

const field = (name: string, extra: Partial<FieldSchema> = {}): FieldSchema => ({
  name,
  type: 'text',
  label: name,
  required: false,
  ...extra,
});

const OPENAI_FIELDS: FieldSchema[] = [
  field('api_key', { type: 'password', required: true }),
  field('model', { type: 'select', required: true, default: 'gpt-3.5-turbo' }),
  field('temperature', { type: 'number', default: 0.7 }),
  field('max_tokens', { type: 'number', default: 4096 }),
];

const AZURE_FIELDS: FieldSchema[] = [
  field('api_key', { type: 'password', required: true }),
  field('deployment_name', { required: true }),
  field('api_version', { default: '2024-02-15-preview' }),
];

describe('connectionDefaults', () => {
  it('fills the model from the saved llm_model, not the form default', () => {
    // A seeded provider: model only in llm_model, not in connection_data.
    const defaults = connectionDefaults(OPENAI_FIELDS, { api_key: 'enc' }, 'gpt-6.1-terra');
    expect(defaults).toEqual({ model: 'gpt-6.1-terra', temperature: 0.7, max_tokens: 4096 });
  });

  it('uses the form default for the model when creating', () => {
    expect(connectionDefaults(OPENAI_FIELDS, {}).model).toBe('gpt-3.5-turbo');
    expect(connectionDefaults(OPENAI_FIELDS, {}, '').model).toBe('gpt-3.5-turbo');
    expect(connectionDefaults(OPENAI_FIELDS, {}, null).model).toBe('gpt-3.5-turbo');
  });

  it('keeps a model already stored in connection_data', () => {
    const defaults = connectionDefaults(OPENAI_FIELDS, { model: 'gpt-4o' }, 'gpt-6.1-terra');
    expect(defaults).not.toHaveProperty('model');
  });

  it('leaves saved zeros and cleared (null) fields alone', () => {
    const defaults = connectionDefaults(
      OPENAI_FIELDS,
      { model: 'gpt-4o', temperature: 0, max_tokens: null },
      'gpt-4o'
    );
    expect(defaults).toEqual({});
  });

  it('adds no model key to a provider whose form has no model field', () => {
    const defaults = connectionDefaults(AZURE_FIELDS, { api_key: 'enc' }, 'my-deployment');
    expect(defaults).toEqual({ api_version: '2024-02-15-preview' });
  });

  it('fills the saved model even when the model field has no default', () => {
    const fields = [field('model', { type: 'select', required: true })];
    expect(connectionDefaults(fields, {}, 'gpt-oss:20b')).toEqual({ model: 'gpt-oss:20b' });
  });
});
