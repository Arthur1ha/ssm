/* Synchronize standalone preview foundations without changing their demo logic.
 * Run: node scripts/sync_design_previews.cjs [--check]
 * Layout/demo scripts remain owned by each HTML. tokens.css is the sole source
 * for shared visual values; offline snapshots embed its exact current contents.
 * This is an optional snapshot maintenance command, not a production build step.
 */
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const foundation = read('app/styles/tokens.css').trim();
const foundationValue = name => {
  const value=foundation.match(new RegExp(name+'\\s*:\\s*([^;]+)'))?.[1]?.trim();
  if(!value) throw Error('Missing preview foundation '+name);
  return value.replace(/var\((--[\w-]+)\)/g,(_,role)=>foundationValue(role));
};
const themeColor=foundationValue('--color-bg');
const colorScheme=foundation.match(/(?:^|[;{\n])\s*color-scheme\s*:\s*(dark|light)\s*;/)?.[1];
if(!colorScheme)throw Error('Preview foundations must declare a light or dark color-scheme');
const statusBar=colorScheme==='dark'?'black-translucent':'default';
const snapshots = ['workspace-style-preview.html','training-prototype.html','training-brain-prototype.html','go2-instruction-prototype.html'];
const spacing = {4:1,8:2,12:3,16:4,20:5,24:6,32:8,40:10,48:12};
const sizes = {9:'micro',10:'micro',11:'micro',12:'caption',13:'secondary',14:'body',15:'title',16:'title',17:'diagram',18:'section',19:'symbol',20:'symbol',21:'symbol',22:'symbol',24:'page',28:'display'};
const weights={400:'regular',500:'label',600:'title',700:'strong',800:'strong'};
const leading = value => +value===1?'control':+value<=1.2?'tight':+value<=1.4?'title':+value<=1.5?'caption':+value<=1.65?'body':'relaxed';
const rgb = value => {
  const h = value.slice(1); if (![3,4,6,8].includes(h.length)) return null;
  return (h.length<5 ? h.slice(0,3).split('').map(c=>c+c) : h.slice(0,6).match(/../g)).map(c=>parseInt(c,16));
};
function roleColor(value, property, selector) {
  const lower=value.toLowerCase(), background=/background/.test(property), line=/border|outline|stroke/.test(property);
  const selected=/selected|:focus|:hover|aria-pressed|is-active|is-current/.test(selector);
  const ai=/intelligence|intent|understand|decision-flow__understand|mind-proposal|ai-/.test(selector);
  const monitor=/qr-scanner__(view|target|overlay)|device-media__(thumb|label|expand)|device-media-viewer__image|prototype-media-item|instruction-prototype-media/.test(selector);
  const color=rgb(value); if (!color) return value;
  const [r,g,b]=color, max=Math.max(...color), min=Math.min(...color);
  const token = name => `var(--${name})`;
  if (monitor) return token(line?'color-monitor-border':background?'color-monitor-bg':'color-monitor-text');
  if (/map-viewer__swatch/.test(selector)) {
    const kind=selector.match(/swatch--(robot|free|obstacle|clearance|route|place|target)/)?.[1];
    if(kind)return token('map-'+kind);
  }
  if (/danger|error|remove|delete|invalid|failed/.test(selector) || r>150 && r>g*1.3 && r>b*1.2 && g<160) return token(background?'color-danger-dim':line?'color-danger-border':'color-danger');
  if (selected) return token(background?'color-accent-dim':line?'color-accent':'color-accent');
  if (/btn--accent|button--primary|teaching-button--primary|prototype-send/.test(selector)) return token(background?'button-primary-bg':line?'color-accent-border':'button-primary-text');
  if (r>150 && g>r && b<120) return token(background?'color-brand-primary':line?'color-accent-border':'color-accent');
  if (/warn|warning/.test(selector)) return token(background?'color-warn-dim':line?'color-warn-border':'color-warn');
  if (/online|success|--ok/.test(selector)) return token(background?'color-success-dim':line?'color-success-border':'color-success');
  if (ai) return token(background?'color-rule-surface':line?'color-rule-border':'color-rule');
  if (line) return token('color-border-strong');
  if (background) return token(/body|canvas|board__canvas|workspace/.test(selector)?'color-bg':max<26?'color-surface-0':max<48?'color-surface-1':'color-surface-2');
  if (/opacity|box-shadow/.test(property)) return value;
  return token(max>215 && max-min<40?'color-text':'color-text-muted');
}
function migrateCSS(css) {
  // Old full token copies are retired; retain layout-only :root media overrides.
  css=css.replace(/:root\s*\{[^{}]*\}/g, block => /--color-bg\s*:|--font-sans\s*:\s*PreviewCJK/.test(block)?'':block);
  css=css.replace(/@font-face\s*\{[^{}]*font-family\s*:\s*PreviewCJK[^{}]*\}/g,'');
  css=css.replace(/([^{}]+)\{([^{}]*)\}/g,(whole,selector,body)=>{
    const ai=/intelligence|intent|understand|mind-proposal|ai-/.test(selector);
    const selected=/selected|:focus|:hover|aria-pressed|is-active|is-current/.test(selector);
    body=body.replace(/([^:;]+):([^;]+)/g,(declaration,rawProperty,value)=>{
      const property=rawProperty.trim();
      if (/^--(?:(?:state|event|execution)-(?:ink|line|surface)|behavior-(?:state|event|action)(?:-surface|-line)?)$/.test(property)) {
        return `${rawProperty}:${/surface/.test(property)?'var(--color-surface-2)':/line/.test(property)?'var(--color-border-strong)':'var(--color-text-muted)'}`;
      }
      if (property==='color-scheme') return rawProperty+':'+colorScheme;
      if (property==='box-shadow' && value.trim()!=='none') return rawProperty+':var(--shadow-popover)';
      if (property==='font-size') value=value.replace(/\b(\d+)px\b/g,(all,n)=>sizes[n]?`var(--text-${sizes[n]})`:all);
      if (property==='font-size' && /clamp\(/.test(value)) value='var(--text-display)';
      if (property==='font-family' && !value.includes('var(')) value='var(--font-sans)';
      if (property==='font-weight') value=value.replace(/\b(400|500|600|700|800)\b/g,(_,n)=>`var(--weight-${weights[n]})`);
      if (property==='line-height' && /^\s*[\d.]+(?:px)?\s*$/.test(value)) value=`var(--leading-${/px/.test(value)?'caption':leading(value.trim())})`;
      if (property==='font') {
        value=value.replace(/\b(\d+)px(?=\s|\/)/g,(all,n)=>sizes[n]?`var(--text-${sizes[n]})`:all);
        value=value.replace(/\b(400|500|600|700|800)\b/g,(_,n)=>`var(--weight-${weights[n]})`);
        value=value.replace(/\/(\d+(?:\.\d+)?)(px)?/g,(_,n,px)=>`/var(--leading-${px?'caption':leading(n)})`);
        value=value.replace(/\/var\(--text-[\w-]+\)/g,'/var(--leading-tight)').replace(/system-ui\s*,\s*sans-serif/g,'var(--font-sans)');
      }
      if (/^border-radius$/.test(property)) value=value.replace(/\b50%/g,'var(--radius-pill)').replace(/\b(\d+)px\b/g,(all,n)=>`var(--${+n>=99?'radius-pill':+n>=14?'radius-dialog':+n>=10?'radius-card':+n>=7?'radius-btn':'radius-sm'})`);
      if (/^(transition|animation)(-duration|-delay)?$/.test(property) && !/avatar-|qr-scan-sweep|training-save-spin|management-refresh|process-wait-pulse/.test(value)) {
        value=value.replace(/(?<![\w.])(\d*\.?\d+)(ms|s)\b/g,(all,n,unit)=> {
          const milliseconds=+n*(unit==='s'?1000:1);
          return milliseconds<=300?`var(--motion-${milliseconds<=120?'fast':milliseconds<=200?'normal':'slow'})`:all;
        });
      }
      if (property==='animation') {
        const named=/qr-scan-sweep/.test(value)?'scan':/management-refresh/.test(value)?'refresh':/training-save-spin|teaching-executing/.test(value)?'spin':/process-wait-pulse/.test(value)?'wait':/\bpulse\b|teaching-added/.test(value)?'connect':null;
        if(named)value=value.replace(/(?<![\w.])(\d*\.?\d+)(ms|s)\b/g,`var(--motion-${named})`);
      }
      if (property==='--page-gutter') value=value.replace(/\b24px\b/,'var(--space-6)');
      if (/^--(?:conversation-inset|device-desktop-inset|chat-field-padding)$/.test(property)) value=value.replace(/\b(\d+)px\b/g,(all,n)=>spacing[n]?`var(--space-${spacing[n]})`:all);
      if (property==='--chat-field-radius') value='var(--radius-btn)';
      if (property==='--chat-send-size') value='var(--button-height-compact)';
      if (/^(padding|margin|gap|row-gap|column-gap)(-|$)/.test(property)) value=value.replace(/(?<![\w.-])(\d+)px\b/g,(all,n)=>spacing[n]?`var(--space-${spacing[n]})`:all);
      if (/^(background(?:-[\w-]+)?|color|fill|stroke|border(?:-.+)?|outline(?:-.+)?|--[\w-]+)$/.test(property)) {
        value=value.replace(/#[\da-fA-F]{3,8}\b/g,color=>roleColor(color,property,selector));
        value=value.replace(/rgba?\([^)]*\)/g,color=> {
          if (/background/.test(property)) return 'var(--color-surface-2)';
          return /border|outline|stroke/.test(property)?'var(--color-border-strong)':'var(--color-text-muted)';
        });
      }
      if (!ai) value=value.replace(/var\(--color-rule(-surface|-border)?\)/g,(_,suffix)=>`var(--${suffix==='-surface'?'color-surface-1':suffix==='-border'?'color-border-strong':selected?'color-accent':'color-text-muted'})`);
      return rawProperty+':'+value;
    });
    return selector+'{'+body+'}';
  });
  return css;
}
function objectParts(source) {
  const result=[];let start=0,depth=0,quote='',escape=false;
  for(let i=0;i<source.length;i++) {
    const c=source[i];
    if(quote){if(escape)escape=false;else if(c==='\\')escape=true;else if(c===quote)quote='';continue;}
    if(/['"`]/.test(c)){quote=c;continue;}
    if('({['.includes(c))depth++;
    if(')}]'.includes(c))depth--;
    if(c===','&&!depth){result.push(source.slice(start,i));start=i+1;}
  }
  result.push(source.slice(start));return result;
}
function migrateStyleObjects(source) {
  const matches=[...source.matchAll(/\bstyle\s*:\s*\{/g)];
  for(const match of matches.reverse()) {
    const start=match.index+match[0].length;let end=start,depth=1,quote='',escape=false;
    for(;end<source.length;end++){
      const c=source[end];
      if(quote){if(escape)escape=false;else if(c==='\\')escape=true;else if(c===quote)quote='';continue;}
      if(/['"`]/.test(c)){quote=c;continue;}
      if(c==='{')depth++;if(c==='}'&&!--depth)break;
    }
    if(depth)continue;
    const body=source.slice(start,end), primary=/background\s*:\s*[^,]*var\(--color-accent\)/.test(body);
    const changed=objectParts(body).map(part=>{
      const field=part.match(/^(\s*)(['"]?)([\w-]+)\2\s*:\s*([\s\S]*)$/);if(!field)return part;
      const [,indent,,key,raw]=field;
      let value=raw, property=key.replace(/[A-Z]/g,c=>'-'+c.toLowerCase());
      const simple=value.match(/^(['"])([\s\S]*)\1(\s*)$/),numeric=value.match(/^\s*(\d+(?:\.\d+)?)(\s*)$/);
      if(simple){
        let css=simple[2];
        if(['font-size','font-weight','font-family','line-height','font','border-radius','transition','animation','color','background','border','box-shadow'].includes(property)) {
          const migrated=migrateCSS(`preview{${property}:${css}}`);
          css=migrated.slice(migrated.indexOf(':')+1,-1);
        }
        if(primary&&property==='background')css=css.replace('var(--color-accent)','var(--button-primary-bg)');
        if(primary&&property==='color')css=css.replace('var(--color-bg)','var(--button-primary-text)');
        value=simple[1]+css+simple[1]+simple[3];
      }else if(numeric){
        const n=numeric[1];
        if(property==='font-size'&&sizes[n])value=`'var(--text-${sizes[n]})'`+numeric[2];
        if(property==='font-weight'&&weights[n])value=`'var(--weight-${weights[n]})'`+numeric[2];
        if(property==='line-height')value=`'var(--leading-${leading(n)})'`+numeric[2];
        if(property==='border-radius')value=`'var(--${+n>=99?'radius-pill':+n>=14?'radius-dialog':+n>=10?'radius-card':+n>=7?'radius-btn':'radius-sm'})'`+numeric[2];
      }else if(['transition','animation','box-shadow'].includes(property)) {
        value=value.replace(/(['"])([^'"]*)\1/g,(_,q,css)=> {
          if(css.includes('color-accent-glow'))return q+'none'+q;
          const migrated=migrateCSS(`preview{${property}:${css}}`);
          return q+migrated.slice(migrated.indexOf(':')+1,-1)+q;
        });
      }
      if(property==='box-shadow' && /\?\s*['"]none['"]\s*:\s*['"]none['"]\s*$/.test(value))value="'none'";
      return indent+(key.startsWith('--')?"'"+key+"'":key)+': '+value;
    }).join(',');
    source=source.slice(0,start)+changed+source.slice(end);
  }
  return source;
}
function migrateHTML(html) {
  html=html.replace(/\s*<style id="ssm-preview-foundations">[\s\S]*?<\/style>\s*/g,'\n');
  html=html.replace(/<meta name="color-scheme" content="(?:dark|light)">/g,'<meta name="color-scheme" content="'+colorScheme+'">').replace(/<meta name="theme-color" content="#[^"]+">/g,'<meta name="theme-color" content="'+themeColor+'">').replace(/(<meta name="apple-mobile-web-app-status-bar-style" content=")[^"]+(">)/g,'$1'+statusBar+'$2');
  html=html.replace(/<style(\b[^>]*)>([\s\S]*?)<\/style>/g,(_,attrs,css)=>`<style${attrs}>${migrateCSS(css)}</style>`);
  html=html.replace(/style="([^"]+)"/g,(_,css)=>'style="'+migrateCSS('x{'+css+'}').slice(2,-1)+'"');
  // Retained standalone React copies use these former UI-only constants.
  html=html.replace(/rgba\(30,29,38,0\.95\)/g,'var(--input-bg)');
  // Refresh presentation-only palette helpers copied into React snapshots. Keep
  // their local demo state, dispatch implementations and fixtures untouched.
  const metadata=read('app/src/utils/agentMeta.js');
  const prefix=metadata.slice(metadata.indexOf('const DEVICE_INK'),metadata.indexOf('const defaultAgentNames'));
  html=html.replace(/const (?:LIME|DEVICE_INK)\s*=[\s\S]*?(?=const defaultAgentNames)/g,prefix);
  const reading=metadata.match(/function getSensorReading\([^]*?\n\}/)?.[0];
  if(reading)html=html.replace(/function getSensorReading\([^]*?\n\}/g,reading);
  const registry=read('app/src/avatars/registry.js');
  const profiles=registry.slice(registry.indexOf('const AVATAR_PROFILES'),registry.indexOf('const AVATAR_SHAPES'));
  html=html.replace(/const AVATAR_PROFILES\s*=[\s\S]*?(?=const AVATAR_SHAPES)/g,profiles);
  html=html.replace(/(const devices\s*=\s*[^\n]+)/g,line=>line.replace(/color:\s*['"]#[\da-fA-F]+['"]/g,"color:'var(--color-text-muted)'"));
  html=html.replace(/document\.documentElement\.style\.setProperty\('--device',deviceId==='go2'\?'#[\da-fA-F]+'\s*:\s*'#[\da-fA-F]+'\)/g,"document.documentElement.style.setProperty('--device','var(--color-text-heading)')");
  html=html.replace(/<script(\b[^>]*)>([\s\S]*?)<\/script>/g,(whole,attrs,script)=> {
    if(/@license React|@license[^\n]*ELK/.test(script.slice(0,300)))return whole;
    return '<script'+attrs+'>'+migrateStyleObjects(script)+'</script>';
  });
  const embedded='\n<style id="ssm-preview-foundations">\n'+foundation+'\n</style>\n';
  html=html.replace(/<head>\s*/i,'<head>'+embedded);
  if(!html.includes('<!-- SSM standalone foundations:'))html='<!-- SSM standalone foundations: node scripts/sync_design_previews.cjs. Layout and demo logic remain local to this snapshot. -->\n'+html;
  return html;
}
let changed=false;
function sync(name,content){const old=read(name);if(old!==content){changed=true;if(!process.argv.includes('--check'))fs.writeFileSync(path.join(root,name),content);console.log((process.argv.includes('--check')?'STALE ':'SYNC ')+name);}}
for(const name of snapshots)sync('app/'+name,migrateHTML(read('app/'+name)));
sync('app/prototypes/instruction/prototype.css',migrateCSS(read('app/prototypes/instruction/prototype.css')));
for(const name of ['app/avatar-preview.html','app/prototypes/instruction/source.html']) {
  let html=read(name);
  if(!html.includes('href="styles/tokens.css"')) html=html.replace('<link rel="stylesheet" href="styles/app.css">','<link rel="stylesheet" href="styles/tokens.css">\n  <link rel="stylesheet" href="styles/app.css">');
  html=html.replace(/<meta name="theme-color" content="#[^"]+">/g,'<meta name="theme-color" content="'+themeColor+'">').replace(/(<meta name="apple-mobile-web-app-status-bar-style" content=")[^"]+(">)/g,'$1'+statusBar+'$2');
  html=html.replace(/<style(\b[^>]*)>([\s\S]*?)<\/style>/g,(_,attrs,css)=>`<style${attrs}>${migrateCSS(css)}</style>`);
  sync(name,html);
}
if(process.argv.includes('--check') && changed)process.exitCode=1;
