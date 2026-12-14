// Bundles src/mod.ts into bundle/flo_actions.js under a header with the version, the
// sha256 of the bundled code and the build date. An unchanged bundle is left as is, so
// the date only moves when the code does.

const root = new URL('../', import.meta.url);
const outFile = new URL('bundle/flo_actions.js', root);

const { version } = JSON.parse(await Deno.readTextFile(new URL('deno.json', root)));

const bundled = await new Deno.Command('deno', {
  args: ['bundle', '--quiet', 'src/mod.ts'],
  cwd: root,
  stdout: 'piped',
  stderr: 'piped',
}).output();
if (!bundled.success) {
  console.error(new TextDecoder().decode(bundled.stderr));
  Deno.exit(1);
}
const code = new TextDecoder().decode(bundled.stdout);

const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(code));
const hash = Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');

let existing = '';
try {
  existing = await Deno.readTextFile(outFile);
} catch (e) {
  if (!(e instanceof Deno.errors.NotFound)) throw e;
}
const current = existing.match(/^\/\/ flo_actions (\S+)\n\/\/ sha256: ([0-9a-f]{64})\n\/\/ built: \S+\n/);
if (
  current && current[1] === version && current[2] === hash &&
  existing.slice(current[0].length) === code
) {
  console.log(`bundle unchanged (sha256 ${hash})`);
  Deno.exit(0);
}

const header = [
  `// flo_actions ${version}`,
  `// sha256: ${hash}`,
  `// built: ${new Date().toISOString()}`,
  '',
].join('\n');
await Deno.writeTextFile(outFile, header + code);
console.log(`wrote bundle/flo_actions.js (sha256 ${hash})`);
