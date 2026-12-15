import DOMPurify from 'dompurify';

type Purifier = ReturnType<typeof DOMPurify>;
type AttributeHookData = { attrName: string; attrValue: string; keepAttr: boolean };

const ALLOWED_TAGS = ['a', 'b', 'strong', 'i', 'em', 'u', 'br', 'p', 'div', 'span'];
const ALLOWED_ATTR = ['href', 'title', 'target', 'style'];
const FONT_SIZE_DECLARATION = /(?:^|;)\s*font-size\s*:\s*([^;]+)/i;
const SAFE_FONT_SIZE = /^(?:\d+(?:\.\d+)?(?:px|em|rem|%|pt)|xx-small|x-small|small|medium|large|x-large|xx-large)$/i;

let purifier: Purifier | null = null;

function extractFontSize(style: string): string | null {
  const fontSize = FONT_SIZE_DECLARATION.exec(style)?.[1]?.trim() ?? '';
  return SAFE_FONT_SIZE.test(fontSize) ? fontSize : null;
}

function limitAttribute(_node: Element, data: AttributeHookData): void {
  if (data.attrName === 'style') {
    const fontSize = extractFontSize(data.attrValue);
    data.keepAttr = fontSize !== null;
    data.attrValue = fontSize ? `font-size: ${fontSize}` : '';
    return;
  }
  if (data.attrName === 'target') {
    data.keepAttr = data.attrValue === '_blank';
  }
}

function protectNewTabLinks(node: Element): void {
  const opensNewTab = node.tagName === 'A' && node.getAttribute('target') === '_blank';
  if (opensNewTab) {
    node.setAttribute('rel', 'noopener noreferrer');
  }
}

function getPurifier(): Purifier {
  if (!purifier) {
    purifier = DOMPurify(window);
    purifier.addHook('uponSanitizeAttribute', limitAttribute);
    purifier.addHook('afterSanitizeAttributes', protectNewTabLinks);
  }
  return purifier;
}

/** Keep only the formatting the disclaimer editor supports: bold, font size, line breaks and links. */
export function cleanDisclaimerHtml(html: string | null | undefined): string {
  const hasBrowser = typeof window !== 'undefined';
  if (!html || !hasBrowser) {
    return '';
  }
  return getPurifier().sanitize(html, { ALLOWED_TAGS, ALLOWED_ATTR });
}
