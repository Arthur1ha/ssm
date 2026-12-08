/* Static design-token adoption audit. No browser, API, model or device access.
 * Run: node scripts/check_design_usage.cjs [--json /tmp/design-usage.json]
 * Checks authored declarations and literal inline styles, dependency existence,
 * and HTML foundation loading. This does not prove computed visual correctness.
 * Page-specific dimensions, proportions and layout variables remain local. Shared
 * typography, palette, control shapes and interaction roles use design tokens.
 * Explicit functional exceptions below are scoped by property and source/context;
 * no authored application file is excluded wholesale. Third-party bundles are
 * inventoried as dependencies but their implementation is not design-owned.
 */
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const app = path.join(root, 'app');
const tokenPath = 'app/styles/tokens.css';
const tokens = fs.readFileSync(path.join(root, tokenPath), 'utf8').trim();
const errors = [], exceptions = [], dependencies = new Set(), audited = new Set();
const localLayoutVariables = new Set(), customReferences = new Map(), visualRoleReferences = [];
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const line = (text, offset) => text.slice(0, offset).split('\n').length;
const issue = (file, text, offset, rule, message) => errors.push({file, line:line(text, offset), rule, message});
const exempt = (file, text, offset, reason) => exceptions.push({file, line:line(text, offset), reason});
const walk = directory => fs.readdirSync(directory, {withFileTypes:true}).flatMap(item => {
  const file = path.join(directory, item.name);
  return item.isDirectory() ? walk(file) : [path.relative(root, file).split(path.sep).join('/')];
});
const thirdParty = file => file === 'app/vendor/elk.bundled.js'
  || file === 'app/src/utils/qrcode.vendor.js'
  || /^app\/src\/utils\/qr-scanner\/qr-scanner(?:-worker)?\.min\.js$/.test(file);
const removeComments = text => text.replace(/\/\*[\s\S]*?\*\//g, s => s.replace(/[^\n]/g, ' '));
function withoutVars(value) {
  let out = '', index = 0;
  while (index < value.length) {
    if (value.startsWith('var(', index)) {
      let depth = 1; index += 4;
      while (index < value.length && depth) {
        if (value[index] === '(') depth++;
        if (value[index] === ')') depth--;
        index++;
      }
      out += 'TOKEN';
    } else out += value[index++];
  }
  return out;
}
const rawColor = /#[\da-f]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\s*\(|\b(?:white|black|red|blue|green|yellow|purple|orange|gray|grey)\b/i;
const literalColorValue = /#[\da-f]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\s*\(/i;
const rawTime = /(?:^|[^\w.-])(?:\d*\.)?\d+(?:ms|s)\b/;
const keywords = /^(?:inherit|initial|unset|revert|revert-layer|normal|none|transparent|currentColor|auto|0)(?:\s*!important)?$/i;
function inspect(file, full, offset, property, value, context, kind) {
  property = property.replace(/[A-Z]/g, x => '-' + x.toLowerCase());
  value = value.trim().replace(/\s*!important$/, '');
  const unwrapped = withoutVars(value), isCustom = property.startsWith('--');
  const references = [...value.matchAll(/var\((--[\w-]+)/g)].map(match => match[1]);
  if (isCustom) {
    if (!customReferences.has(property)) customReferences.set(property, new Set());
    references.forEach(name => customReferences.get(property).add(name));
  }
  if (file === tokenPath) return;
  const picker = /\.behavior-color-panel__(?:spectrum|marker)\b/.test(context);
  if (/\.behavior-color-swatch\b/.test(context) && property === 'border-radius' && value === '2px') {
    exempt(file, full, offset, 'Physical color swatch uses a small geometric legend corner'); return;
  }
  if (picker && (rawColor.test(unwrapped) || (property === 'border-radius' && /^[12]px$/.test(value)) || property === 'box-shadow')) {
    exempt(file, full, offset, 'HSV spectrum/contrast marker is a functional color control'); return;
  }
  if (kind === 'jsx' && (file === 'app/src/components/ChatPanel.jsx' || file.endsWith('.html'))
      && property === 'border-radius' && value === '2' && /width:\s*12\s*,\s*height:\s*12/.test(context) && /background:\s*['"]currentColor/.test(context)) {
    exempt(file, full, offset, '12×12 stop glyph has a geometric 2px corner'); return;
  }
  if (kind === 'jsx' && (file === 'app/src/pages/fsmWidgets.jsx' || file.endsWith('.html'))
      && property === 'border-radius' && value === '50%' && /width:\s*7\s*,\s*height:\s*7/.test(context)) {
    exempt(file, full, offset, '7×7 status dot is circular geometry'); return;
  }
  if (/^animation(?:-duration|-delay)?$/.test(property) && rawTime.test(unwrapped)
      && /\.shape-face\b/.test(context) && (/avatar-|--avatar-/.test(value)
        || property === 'animation-duration' && /data-behavior/.test(context))) {
    exempt(file, full, offset, 'Avatar character timeline, not general UI transition timing'); return;
  }
  if (kind === 'jsx' && (file === 'app/src/avatars/Avatar.jsx' || file.endsWith('.html') && /profile\.color/.test(context)) && isCustom
      && /^--avatar-(?:blink-period|motion-scale|light-opacity|ambient-delay|blink-delay|behavior-delay|light-delay)$/.test(property)) {
    exempt(file, full, offset, 'Observed character size/light intensity or shared character clock'); return;
  }
  if (kind === 'jsx' && file.endsWith('.html') && /^--wheel-(?:x|y|color)$/.test(property)
      && /markerX|markerY|rgb\.r/.test(context)) {
    exempt(file, full, offset, 'Physical RGB color-wheel marker position and selected lamp color'); return;
  }
  if (kind === 'jsx' && file.endsWith('.html') && property === '--board-graph-ratio'
      && value === 'graphSize.height / graphSize.width') {
    exempt(file, full, offset, 'Canvas aspect ratio measured from actual graph geometry'); return;
  }
  if (isCustom && !value.includes('var(')) {
    if (kind === 'jsx' && /^(?:--avatar-color|--avatar-ink|--avatar-light-color|--speaker-color)$/.test(property)) return;
    const sharedRole = /(?:^|-)(?:font|text|weight|leading|typography|radius|shadow|motion|duration|ease|color|surface|accent|background|foreground)(?:-|$)/.test(property);
    if (sharedRole || rawColor.test(value) || rawTime.test(value)) {
      issue(file, full, offset, 'custom-property', `${property} defines a shared visual role locally; reference an existing role: ${value}`);
      return;
    }
    // Local canvas dimensions, responsive proportions and page layout need no
    // foundation token. A later typography use of such a raw value is rejected.
    localLayoutVariables.add(property);
  }
  if (/^(?:font-size|font-family|font-weight|line-height|font|border(?:-(?:top|bottom)-(?:left|right))?-radius|box-shadow|text-shadow|transition(?:-[\w-]+)?|animation(?:-[\w-]+)?)$/.test(property) && !keywords.test(value))
    visualRoleReferences.push({file, full, offset, property, references});
  if (/^(?:font-size|font-family|font-weight|line-height|font)$/.test(property) && !keywords.test(value)) {
    const residue = unwrapped.replace(/TOKEN|\b(?:calc|min|max|clamp)\b|[\s(),*/+.-]/g, '');
    if (residue) issue(file, full, offset, 'typography', `${property} bypasses typography roles: ${value}`);
  }
  if (/^border(?:-(?:top|bottom)-(?:left|right))?-radius$/.test(property) && !keywords.test(value) && /\d/.test(unwrapped.replace(/(?:^|\s)0(?=\s|$)/g, '')))
    issue(file, full, offset, 'radius', `Ordinary UI radius must reference a shape role: ${value}`);
  if (property === 'box-shadow' && /\.qr-scanner__target\b/.test(context)
      && /^0 0 0 500px var\(--color-monitor-scrim\)$/.test(value)) {
    exempt(file, full, offset, 'QR scan aperture masks the surrounding live video'); return;
  }
  if (/^(?:box|text)-shadow$/.test(property) && !keywords.test(value) && unwrapped.replace(/TOKEN|[,\s]/g, ''))
    issue(file, full, offset, 'shadow', `Shadow must reference an elevation role: ${value}`);
  if (/^(?:transition|animation)(?:-[\w-]+)?$/.test(property) && rawTime.test(unwrapped))
    issue(file, full, offset, 'motion', `${property} contains literal timing: ${value}`);
  if ((rawColor.test(unwrapped) || literalColorValue.test(value)) && /^(?:color|background(?:-color|-image)?|border(?:-[\w-]+)?|outline(?:-[\w-]+)?|fill|stroke|box-shadow|text-shadow|accent-color|--)/.test(property))
    issue(file, full, offset, 'color', `${property} contains a literal UI color: ${value}`);
}
function inspectCss(file, css, full = css, base = 0) {
  audited.add(file);
  const clean = removeComments(css);
  const declaration = /(?:^|[;{])\s*(--[\w-]+|[\w-]+)\s*:\s*([^;{}]+)/g;
  for (const match of clean.matchAll(declaration)) {
    const at = match.index + match[0].indexOf(match[1]);
    const brace = clean.lastIndexOf('{', at);
    const prior = Math.max(clean.lastIndexOf('}', brace - 1), clean.lastIndexOf('{', brace - 1));
    const selector = clean.slice(prior + 1, brace).trim();
    inspect(file, full, base + at, match[1], match[2], selector, 'css');
  }
}
// Delimiters inside strings, templates and nested expressions do not split styles.
function parts(text, separator) {
  const out = []; let start = 0, depth = 0, quote = '', escaped = false;
  for (let i = 0; i < text.length; i++) {
    const char = text[i];
    if (quote) {if (escaped) escaped = false; else if (char === '\\') escaped = true; else if (char === quote) quote = ''; continue;}
    if ('\'"`'.includes(char)) {quote = char; continue;}
    if ('({['.includes(char)) depth++;
    if (')}]'.includes(char)) depth--;
    if (!depth && char === separator) {out.push({value:text.slice(start, i), offset:start}); start = i + 1;}
  }
  out.push({value:text.slice(start), offset:start}); return out;
}
function inspectJs(file, source, full = source, base = 0) {
  audited.add(file);
  for (const match of source.matchAll(/\.style\.(fontSize|fontFamily|fontWeight|lineHeight|borderRadius|boxShadow|transition|animation|color|backgroundColor)\s*=\s*(['"])([^'"\n]+)\2/g))
    inspect(file, full, base + match.index, match[1], match[3], match[0], 'jsx');
  const startStyle = /(?:\bstyle\s*=\s*\{\s*\{|\bstyle\s*:\s*\{|['"]style['"]\s*:\s*\{)/g;
  for (const match of source.matchAll(startStyle)) {
    const start = match.index + match[0].length;
    let end = start, depth = 1, quote = '', escaped = false;
    for (; end < source.length; end++) {
      const char = source[end];
      if (quote) {if (escaped) escaped = false; else if (char === '\\') escaped = true; else if (char === quote) quote = ''; continue;}
      if ('\'"`'.includes(char)) {quote = char; continue;}
      if (char === '{') depth++;
      if (char === '}') {depth--; if (depth === 0) break;}
    }
    const body = source.slice(start, end);
    for (const entry of parts(body, ',')) {
      const pair = parts(entry.value, ':');
      if (pair.length < 2) continue;
      const property = pair[0].value.trim().replace(/^['"]|['"]$/g, '');
      const raw = entry.value.slice(pair[0].value.length + 1).trim();
      const literal = /^(['"])([\s\S]*)\1$/.exec(raw);
      const value = literal ? literal[2] : raw;
      if (literal || /^\d+(?:\.\d+)?$/.test(raw) || property.startsWith('--')
          || /^(?:fontSize|fontFamily|fontWeight|lineHeight|borderRadius|boxShadow|transition|animation)$/.test(property))
        inspect(file, full, base + start + entry.offset, property, value, body, 'jsx');
    }
  }
  // Colors in JS-side presentation registries must not evade the inline audit.
  for (const match of source.matchAll(/(['"])(#[\da-f]{3,8}|(?:rgba?|hsla?)\([^'"\n]+\)|var\(--[\w-]+,\s*#[\da-f]{3,8}\))\1/gi)) {
    const near = source.slice(Math.max(0, match.index - 90), match.index + match[0].length + 30);
    const declaredPhysicalColor = [...source.matchAll(/['"]x-enum-colors['"]\s*:\s*\{[^}]*\}/g)]
      .some(region => match.index >= region.index && match.index < region.index + region[0].length);
    const hueSwatch = /(?:window\.)?PREVIEW_FIXTURE\s*=/.test(source)
      && /['"]swatch['"]\s*:\s*$/.test(source.slice(Math.max(0, match.index - 40), match.index))
      && /^\s*,\s*['"]hue_ranges['"]/.test(source.slice(match.index + match[0].length, match.index + match[0].length + 50));
    if (declaredPhysicalColor || hueSwatch) {
      exempt(file, full, base + match.index, 'Card-declared physical lamp color enumeration, not UI palette'); continue;
    }
    if ((file === 'app/src/utils/qrLibrary.js' || file.endsWith('.html'))
        && /^(?:#000000|#ffffff)$/i.test(match[2]) && /colorDark|colorLight|fillStyle/.test(near)) {
      exempt(file, full, base + match.index, 'QR payload rendering requires black/white contrast'); continue;
    }
    issue(file, full, base + match.index, 'js-color', `Presentation literal bypasses color roles: ${match[2]}`);
  }
}
function checkRelative(file, source, offset, target) {
  const clean = target.split(/[?#]/)[0];
  if (!clean || /^(?:[a-z][\w+.-]*:|\/\/)/i.test(clean)) return;
  const absolute = path.resolve(clean.startsWith('/') ? app : path.dirname(path.join(root, file)), clean.replace(/^\//, ''));
  dependencies.add(path.relative(root, absolute).split(path.sep).join('/'));
  if (!fs.existsSync(absolute)) issue(file, source, offset, 'dependency', `Missing local dependency: ${target}`);
}
const htmlFiles = walk(app).filter(file => file.endsWith('.html'));
const cssFiles = new Set(walk(path.join(app, 'styles')).filter(file => file.endsWith('.css')));
const jsFiles = new Set(walk(path.join(app, 'src')).filter(file => /\.(?:jsx|js)$/.test(file) && !thirdParty(file)));
for (const file of htmlFiles) {
  const source = read(file); audited.add(file);
  const baseTag = /<base\b[^>]*href=['"]([^'"]+)/i.exec(source);
  const directory = baseTag?.[1] === '/' ? app : path.dirname(path.join(root, file));
  let linkedTokens = false, embeddedTokens = false;
  for (const match of source.matchAll(/<(?:script|link|img|source)\b[^>]*?\b(?:src|href)=['"]([^'"]+)['"]/gi)) {
    const target = match[1].split(/[?#]/)[0];
    if (!target || /^(?:[a-z][\w+.-]*:|\/\/)/i.test(target)) continue;
    const absolute = path.resolve(target.startsWith('/') ? app : directory, target.replace(/^\//, ''));
    const dependency = path.relative(root, absolute).split(path.sep).join('/'); dependencies.add(dependency);
    if (!fs.existsSync(absolute)) issue(file, source, match.index, 'dependency', `Missing local dependency: ${match[1]}`);
    if (dependency === tokenPath) linkedTokens = true;
    if (dependency.endsWith('.css') && fs.existsSync(absolute)) cssFiles.add(dependency);
    if (/\.(?:js|jsx)$/.test(dependency) && !thirdParty(dependency) && fs.existsSync(absolute)) jsFiles.add(dependency);
  }
  for (const match of source.matchAll(/<style\b([^>]*)>([\s\S]*?)<\/style>/gi)) {
    if (/\bid=['"]ssm-preview-foundations['"]/.test(match[1])) {
      embeddedTokens = true;
      if (match[2].trim() !== tokens) issue(file, source, match.index, 'stale-foundations', 'Embedded foundations differ from current tokens.css; run sync_design_previews.cjs');
      continue;
    }
    inspectCss(file, match[2], source, match.index + match[0].indexOf('>') + 1);
  }
  for (const match of source.matchAll(/\bstyle=['"]([^'"]*)['"]/gi)) {
    const before = source.slice(Math.max(0, match.index - 160), match.index);
    // Stringified JSX inside script tags is audited as JS, not as HTML CSS.
    const lastScript = source.lastIndexOf('<script', match.index), lastClose = source.lastIndexOf('</script', match.index);
    if (lastScript > lastClose) continue;
    const declarations = match[1].split(';');
    let relative = 0;
    for (const item of declarations) {
      const at = item.indexOf(':');
      if (at > 0) inspect(file, source, match.index + relative, item.slice(0, at).trim(), item.slice(at + 1), before, 'css');
      relative += item.length + 1;
    }
  }
  if (!linkedTokens && !embeddedTokens) issue(file, source, 0, 'foundations', 'Direct HTML entry must load or embed current tokens.css');
  for (const match of source.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)) {
    const script = match[1].trim();
    if (!script) continue;
    if (/^\/\*\*[\s\S]{0,100}@license React/.test(script)
        || script === read('app/vendor/elk.bundled.js').trim()
        || script === read('app/src/utils/qrcode.vendor.js').trim()) {
      exempt(file, source, match.index, 'Isolated licensed React / exact ELK / exact QRCode third-party script block'); continue;
    }
    inspectJs(file, match[1], source, match.index + match[0].indexOf('>') + 1);
  }
}
for (const file of [...cssFiles].sort()) {
  const source = read(file); inspectCss(file, source);
  for (const match of source.matchAll(/url\(\s*['"]?([^'"\s)]+)['"]?\s*\)|@import\s+['"]([^'"]+)['"]/g))
    checkRelative(file, source, match.index, match[1] || match[2]);
}
for (const file of [...jsFiles].sort()) {
  const source = read(file); inspectJs(file, source);
  for (const match of source.matchAll(/\bimport\s*(?:\(\s*)?['"]([^'"]+)['"]/g))
    checkRelative(file, source, match.index, match[1]);
}
function derivesFromLocalLayout(name, seen = new Set()) {
  if (localLayoutVariables.has(name)) return true;
  if (seen.has(name)) return false; seen.add(name);
  return [...(customReferences.get(name) || [])].some(reference => derivesFromLocalLayout(reference, seen));
}
for (const use of visualRoleReferences) {
  for (const name of use.references) if (derivesFromLocalLayout(name))
    issue(use.file, use.full, use.offset, 'role-source', `${use.property} uses ${name}, whose raw local definition is layout data rather than a shared visual role`);
}
const report = {localLayoutVariables:[...localLayoutVariables].sort(), scope:'Authored source declarations and literal JSX styles; computed styles need browser checks.',
  files:audited.size, html:htmlFiles.length, css:cssFiles.size, scripts:jsFiles.size,
  localDependencies:dependencies.size, exceptionCount:exceptions.length, exceptions, errorCount:errors.length, errors};
const jsonIndex = process.argv.indexOf('--json');
if (jsonIndex >= 0) {
  const destination = path.resolve(process.argv[jsonIndex + 1] || '');
  if (!destination.startsWith('/tmp/')) throw new Error('--json must point to /tmp/');
  fs.writeFileSync(destination, JSON.stringify(report, null, 2) + '\n');
}
for (const error of errors) console.error(`${error.file}:${error.line} [${error.rule}] ${error.message}`);
console.log(`${errors.length ? 'FAIL' : 'PASS'}: ${report.files} authored files (${report.html} HTML, ${report.css} CSS, ${report.scripts} scripts); ${report.localDependencies} local dependencies; ${report.exceptionCount} explicit functional exceptions; ${report.errorCount} findings. Static source adoption only; run browser checks for rendered behavior.`);
process.exitCode = errors.length ? 1 : 0;
