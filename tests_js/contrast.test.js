// Contrast check for the palette tokens in static/styles.css (Req 10.3).
// Parses the :root hex tokens and the `contrast-pairs:` header comment, then
// asserts each declared text/background pair meets WCAG 2.x 4.5:1.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const MIN_RATIO = 4.5;
const cssUrl = new URL('../static/styles.css', import.meta.url);
const css = await readFile(cssUrl, 'utf8');

/** Parse `--name: value;` declarations from the single :root block. */
function parseTokens(source) {
  const root = source.match(/:root\s*\{([^}]*)\}/);
  assert.ok(root, 'styles.css must contain a :root { ... } block');
  const tokens = new Map();
  for (const m of root[1].matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) {
    tokens.set(m[1], m[2].trim());
  }
  return tokens;
}

/** Parse `contrast-pairs: --a on --b, --c on --d` from the header comment. */
function parsePairs(source) {
  const line = source.match(/contrast-pairs:\s*([^\n*]+)/);
  assert.ok(line, 'styles.css must declare a `contrast-pairs:` comment line');
  return line[1]
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
    .map((entry) => {
      const m = entry.match(/^(--[\w-]+)\s+on\s+(--[\w-]+)$/);
      assert.ok(m, `malformed contrast pair: "${entry}" (expected "--a on --b")`);
      return { text: m[1], bg: m[2] };
    });
}

/** Convert #rgb or #rrggbb to [r, g, b] in 0..255; throws on anything else. */
function hexToRgb(value, name = value) {
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(value);
  if (!m) throw new Error(`token ${name} is not a #rgb/#rrggbb hex colour: "${value}"`);
  let hex = m[1];
  if (hex.length === 3) hex = [...hex].map((c) => c + c).join('');
  return [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16));
}

/** WCAG 2.x relative luminance. */
function luminance([r, g, b]) {
  const lin = (c) => {
    const s = c / 255;
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

function contrastRatio(a, b) {
  const la = luminance(hexToRgb(a));
  const lb = luminance(hexToRgb(b));
  const [hi, lo] = la >= lb ? [la, lb] : [lb, la];
  return (hi + 0.05) / (lo + 0.05);
}

const tokens = parseTokens(css);
const pairs = parsePairs(css);

test('contrast formula sanity checks', () => {
  assert.ok(Math.abs(contrastRatio('#000000', '#ffffff') - 21) < 1e-9);
  assert.ok(Math.abs(contrastRatio('#fff', '#ffffff') - 1) < 1e-9);
  assert.ok(Math.abs(contrastRatio('#767676', '#fff') - 4.54) < 0.01);
  assert.equal(contrastRatio('#123456', '#fedcba'), contrastRatio('#fedcba', '#123456'));
  assert.throws(() => hexToRgb('red'), /not a #rgb\/#rrggbb hex colour/);
});

test('contrast-pairs list is non-empty and references existing tokens', () => {
  assert.ok(pairs.length > 0, 'contrast-pairs list is empty');
  for (const { text, bg } of pairs) {
    assert.ok(tokens.has(text), `unknown token in contrast-pairs: ${text}`);
    assert.ok(tokens.has(bg), `unknown token in contrast-pairs: ${bg}`);
  }
});

test('every declared pair meets 4.5:1', async (t) => {
  for (const { text, bg } of pairs) {
    await t.test(`${text} on ${bg}`, () => {
      const fg = tokens.get(text);
      const back = tokens.get(bg);
      assert.ok(fg !== undefined && back !== undefined, `missing token for ${text} on ${bg}`);
      hexToRgb(fg, text);
      hexToRgb(back, bg);
      const ratio = contrastRatio(fg, back);
      assert.ok(
        ratio >= MIN_RATIO,
        `${text} (${fg}) on ${bg} (${back}) is ${ratio.toFixed(2)}:1, needs >= ${MIN_RATIO}:1`,
      );
    });
  }
});

// Coverage guard (heuristic): every token used as a text colour via a plain
// `color: var(--x)` declaration outside :root must appear as the text side of
// at least one declared pair. It doesn't pair each rule with its actual
// background (that would need a cascade model); it only catches text colours
// that were added without being declared in contrast-pairs.
test('every text-colour token used in styles.css is declared in a pair', () => {
  const body = css.replace(/\/\*[\s\S]*?\*\//g, '').replace(/:root\s*\{[^}]*\}/, '');
  const used = new Set(
    [...body.matchAll(/(?<![\w-])color\s*:\s*var\(\s*(--[\w-]+)\s*\)/g)].map((m) => m[1]),
  );
  assert.ok(used.size > 0, 'expected at least one `color: var(--x)` declaration');
  const declared = new Set(pairs.map((p) => p.text));
  const undeclared = [...used].filter((name) => !declared.has(name));
  assert.deepEqual(undeclared, [], `text colours missing from contrast-pairs: ${undeclared.join(', ')}`);
});
