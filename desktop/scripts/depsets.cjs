// Dependency set of every legacy `$:` statement in a Svelte component, as the compiler emits it
// (`$.legacy_pre_effect(() => (deps), () => { body })`). In legacy mode only the identifiers named
// in the statement are tracked; anything a called function reads is not. A behaviour-neutral split
// must leave every set unchanged.
// Usage: node scripts/depsets.cjs src/App.svelte > deps.txt   (then diff two runs)
// Output: one line per statement, "<target> <= dep,dep,...", sorted. Read-only; ~210 MB RSS.
const path = require('path');
const fs = require('fs');

if (!process.argv[2]) {
  console.error('Usage: node depsets.cjs <component.svelte>');
  process.exit(2);
}

const file = path.resolve(process.argv[2]);
const { compile } = require(
  require.resolve('svelte/compiler', { paths: [path.dirname(file), __dirname] }),
);
const code = compile(fs.readFileSync(file, 'utf8'), { generate: 'client', filename: file }).js.code;

function balanced(s, i) {
  const open = s[i];
  const close = open === '(' ? ')' : '}';
  let depth = 0;
  let q = null;
  for (let j = i; j < s.length; j++) {
    const c = s[j];
    if (q) {
      if (c === '\\') j++;
      else if (c === q) q = null;
      continue;
    }
    if (c === '"' || c === "'" || c === '`') {
      q = c;
      continue;
    }
    if (c === open) depth++;
    else if (c === close && --depth === 0) return j + 1;
  }
  return s.length;
}

const rows = [];
let at = 0;
for (;;) {
  const k = code.indexOf('$.legacy_pre_effect(', at);
  if (k < 0) break;
  let i = code.indexOf('=>', k) + 2;
  while (/\s/.test(code[i])) i++;
  let deps = '';
  if (code[i] === '(' || code[i] === '{') {
    const e = balanced(code, i);
    deps = code.slice(i, e);
    i = e;
  }
  const b = code.indexOf('=>', i) + 2;
  let bs = b;
  while (/\s/.test(code[bs])) bs++;
  const be = code[bs] === '{' ? balanced(code, bs) : code.indexOf('\n', bs);
  const body = code.slice(bs, be);
  at = be;
  const names = new Set();
  for (const m of deps.matchAll(
    /\$\.(?:get|deep_read_state|deep_read|mutable_source)\(\s*([A-Za-z_$][\w$]*)/g,
  )) {
    names.add(m[1]);
  }
  // Store reads compile to `$name()`. Plain identifiers (imports, functions, consts) are listed by
  // the compiler too but are not reactive, so they are left out: moving a helper into lib/ must
  // not show up as a change.
  for (const m of deps.matchAll(/(?:^|[(,\s])(\$[A-Za-z_][\w$]*)\(\)/g)) {
    names.add(m[1] + '()');
  }
  const t = body.match(/^\{\s*\$\.set\(\s*([A-Za-z_$][\w$]*)/);
  const key = t ? t[1] : body.replace(/\s+/g, ' ').slice(0, 80);
  rows.push(`${key} <= ${[...names].sort().join(',')}`);
}

console.log(rows.sort().join('\n'));
console.error(rows.length + ' statements');
