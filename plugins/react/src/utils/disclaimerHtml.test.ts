// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { cleanDisclaimerHtml } from './disclaimerHtml';

describe('cleanDisclaimerHtml', () => {
  it('keeps the formatting the editor produces', () => {
    const html =
      'Responses are automated.<br>See our <a href="https://example.com/faq" target="_blank">FAQ</a> ' +
      '<span style="font-size: 14px">for details</span>. <b>Bold</b>';

    const cleaned = cleanDisclaimerHtml(html);

    expect(cleaned).toContain('Responses are automated.<br>');
    expect(cleaned).toContain('href="https://example.com/faq"');
    expect(cleaned).toContain('target="_blank"');
    expect(cleaned).toContain('rel="noopener noreferrer"');
    expect(cleaned).toContain('<span style="font-size: 14px">for details</span>');
    expect(cleaned).toContain('<b>Bold</b>');
  });

  it.each([
    ['Hi<img src="x" onerror="alert(1)">', 'onerror'],
    ['Hi<script>alert(1)</script>', 'alert'],
    ['<a href="javascript:alert(1)">link</a>', 'javascript:'],
    ['<a href="https://example.com" onclick="alert(1)">link</a>', 'onclick'],
    ['<svg onload="alert(1)">x</svg>', 'onload'],
    ['<iframe src="https://example.com"></iframe>', 'iframe'],
    ['<span style="position: fixed; font-size: 12px">x</span>', 'position'],
    ['<span style="font-size: expression(alert(1))">x</span>', 'expression'],
    ['<a href="https://example.com" target="_top">x</a>', '_top'],
  ])('removes code and unsupported markup from %s', (html, removed) => {
    expect(cleanDisclaimerHtml(html)).not.toContain(removed);
  });

  it('returns an empty string when there is no disclaimer', () => {
    expect(cleanDisclaimerHtml(null)).toBe('');
    expect(cleanDisclaimerHtml(undefined)).toBe('');
    expect(cleanDisclaimerHtml('')).toBe('');
  });
});
