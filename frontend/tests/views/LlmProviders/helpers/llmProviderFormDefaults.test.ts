import { describe, expect, it } from 'vitest';
import type { FieldSchema } from '@/interfaces/dynamicFormSchemas.interface';
import type { LLMProvider } from '@/interfaces/llmProvider.interface';
import {
  connectionDefaults,
  fillConnectionData,
  pendingFillFor,
} from '@/views/LlmProviders/helpers/llmProviderFormDefaults';

const field = (name: string, extra: Partial<FieldSchema> = {}): FieldSchema => ({
  name,
  type: 'text',
  label: name,
  required: false,
  ...extra,
});

const options = (...values: string[]) => values.map((value) => ({ value, label: value }));

const OPENAI_FIELDS: FieldSchema[] = [
  field('api_key', { type: 'password', required: true }),
  field('model', {
    type: 'select',
    required: true,
    default: 'gpt-3.5-turbo',
    options: options('gpt-3.5-turbo', 'gpt-4o', 'gpt-6.1-terra'),
  }),
  field('temperature', { type: 'number', default: 0.7 }),
  field('max_tokens', { type: 'number', default: 4096 }),
];

const AZURE_FIELDS: FieldSchema[] = [
  field('api_key', { type: 'password', required: true }),
  field('deployment_name', { required: true }),
  field('api_version', { default: '2024-02-15-preview' }),
];

const OLLAMA_FIELDS: FieldSchema[] = [
  field('base_url', { default: 'http://localhost:11434' }),
  field('model', { type: 'text', required: true, default: 'llama2' }),
];

// Options are api_url:::path values; llm_model holds only the path's last part.
const VLLM_FINE_TUNED_FIELDS: FieldSchema[] = [
  field('model', {
    type: 'select',
    required: true,
    options: options('http://10.0.0.5:8000:::/outputs/llama-3.1-8b-tool-calling/merged'),
  }),
];

const SCHEMAS: Record<string, FieldSchema[]> = {
  openai: OPENAI_FIELDS,
  azure_openai: AZURE_FIELDS,
  ollama: OLLAMA_FIELDS,
  vllm_fine_tuned: VLLM_FINE_TUNED_FIELDS,
};

const provider = (over: Partial<LLMProvider>): LLMProvider => ({
  id: 'p1',
  name: 'provider',
  llm_model_provider: 'openai',
  llm_model: 'gpt-4o',
  connection_data: { api_key: 'enc' },
  is_active: 1,
  created_at: '',
  updated_at: '',
  ...over,
});

/**
 * What the dialog does between opening a provider and Save: request a fill for
 * the provider's type, run it on the provider's connection data, and send the
 * filled model (or the unchanged llm_model) as llm_model.
 */
function openAndSave(p: LLMProvider) {
  const fill = pendingFillFor(p.llm_model_provider, p);
  const filled = fillConnectionData(p.connection_data, SCHEMAS[fill.type], fill.savedModel);
  return {
    connection_data: filled.connectionData,
    llm_model: filled.model ?? p.llm_model,
  };
}

describe('opening a provider and saving it', () => {
  it('keeps the seeded GenAgent provider on gpt-6.1-terra', () => {
    const saved = openAndSave(
      provider({ name: 'openai dev gpt-6.1-terra', llm_model: 'gpt-6.1-terra' }),
    );
    expect(saved.llm_model).toBe('gpt-6.1-terra');
    expect(saved.connection_data.model).toBe('gpt-6.1-terra');
  });

  it('keeps the seeded default provider on gpt-4o', () => {
    const saved = openAndSave(provider({ name: 'openai dev 1.0', llm_model: 'gpt-4o' }));
    expect(saved.llm_model).toBe('gpt-4o');
    expect(saved.connection_data.model).toBe('gpt-4o');
  });

  it('keeps a model already stored in connection_data', () => {
    const saved = openAndSave(
      provider({ llm_model: 'gpt-4o', connection_data: { api_key: 'enc', model: 'gpt-4o' } }),
    );
    expect(saved.llm_model).toBe('gpt-4o');
  });

  it('keeps a seeded Ollama provider on its model, not llama2', () => {
    const saved = openAndSave(
      provider({
        llm_model_provider: 'ollama',
        llm_model: 'gpt-oss:20b',
        connection_data: { base_url: 'http://192.168.10.231:11434/' },
      }),
    );
    expect(saved.llm_model).toBe('gpt-oss:20b');
    expect(saved.connection_data.model).toBe('gpt-oss:20b');
  });

  it('leaves a vLLM fine-tuned model empty instead of filling its display name', () => {
    // Saving the display name would run the model with no base URL; an empty
    // required field makes the dialog ask for a deployment instead.
    const saved = openAndSave(
      provider({ llm_model_provider: 'vllm_fine_tuned', llm_model: 'merged', connection_data: {} }),
    );
    expect(saved.connection_data).not.toHaveProperty('model');
  });

  it('keeps a stored vLLM fine-tuned deployment', () => {
    const value = 'http://10.0.0.5:8000:::/outputs/llama-3.1-8b-tool-calling/merged';
    const saved = openAndSave(
      provider({ llm_model_provider: 'vllm_fine_tuned', llm_model: 'merged', connection_data: { model: value } }),
    );
    expect(saved.connection_data.model).toBe(value);
    expect(saved.llm_model).toBe('merged');
  });

  it('adds no model key to an Azure provider', () => {
    const saved = openAndSave(
      provider({ llm_model_provider: 'azure_openai', llm_model: 'my-deployment' }),
    );
    expect(saved.connection_data).not.toHaveProperty('model');
    expect(saved.llm_model).toBe('my-deployment');
  });
});

describe('pendingFillFor', () => {
  it('carries the saved model for the provider’s own type', () => {
    const p = provider({ llm_model: 'gpt-6.1-terra' });
    expect(pendingFillFor('openai', p)).toEqual({ type: 'openai', savedModel: 'gpt-6.1-terra' });
  });

  it('drops the saved model after switching to another type', () => {
    expect(pendingFillFor('ollama', provider({ llm_model: 'gpt-6.1-terra' }))).toEqual({ type: 'ollama' });
  });

  it('has no saved model when creating', () => {
    expect(pendingFillFor('openai', null)).toEqual({ type: 'openai' });
  });
});

describe('connectionDefaults', () => {
  it('uses the form default for the model when creating', () => {
    expect(connectionDefaults(OPENAI_FIELDS, {}).model).toBe('gpt-3.5-turbo');
    expect(connectionDefaults(OPENAI_FIELDS, {}, '').model).toBe('gpt-3.5-turbo');
    expect(connectionDefaults(OPENAI_FIELDS, {}, null).model).toBe('gpt-3.5-turbo');
  });

  it('falls back to the form default when the saved model is not an option', () => {
    expect(connectionDefaults(OPENAI_FIELDS, {}, 'gpt-unknown').model).toBe('gpt-3.5-turbo');
  });

  it('leaves saved zeros and cleared (null) fields alone', () => {
    const defaults = connectionDefaults(
      OPENAI_FIELDS,
      { model: 'gpt-4o', temperature: 0, max_tokens: null },
      'gpt-4o',
    );
    expect(defaults).toEqual({});
  });

  // An empty select reports "" right after a Type switch: it was never picked.
  it('fills a select that holds an empty string', () => {
    expect(connectionDefaults(OPENAI_FIELDS, { model: '' }).model).toBe('gpt-3.5-turbo');
  });

  it('leaves an emptied text field alone', () => {
    expect(connectionDefaults(OLLAMA_FIELDS, { base_url: '', model: '' })).toEqual({});
  });
});

describe('fillConnectionData', () => {
  it('fills the new type\'s default model after a Type switch reported an empty model', () => {
    const filled = fillConnectionData({ model: '' }, OPENAI_FIELDS);
    expect(filled.connectionData.model).toBe('gpt-3.5-turbo');
    expect(filled.model).toBe('gpt-3.5-turbo');
  });

  it('returns the same object when nothing is missing', () => {
    const current = { api_key: 'enc', model: 'gpt-4o', temperature: 0.2, max_tokens: 100 };
    const filled = fillConnectionData(current, OPENAI_FIELDS, 'gpt-4o');
    expect(filled.connectionData).toBe(current);
    expect(filled.model).toBeUndefined();
  });

  it('reports no model when only other fields were filled', () => {
    const filled = fillConnectionData({ api_key: 'enc', model: 'gpt-4o' }, OPENAI_FIELDS, 'gpt-4o');
    expect(filled.connectionData).toMatchObject({ temperature: 0.7, max_tokens: 4096 });
    expect(filled.model).toBeUndefined();
  });
});
