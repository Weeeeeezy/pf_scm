import { build } from 'esbuild';
import { copyFile, mkdir, readFile, readdir, writeFile } from 'node:fs/promises';

// Ship the finished app with the Python module. No CDN or node server at runtime.
const out = '../static';
const result = await build({
  entryPoints: ['main.jsx'],
  outfile: out + '/app.js',
  banner: { js: '/* Generated from analytics/frontend. See notices.txt for third-party licenses. */' },
  bundle: true, minify: true, metafile: true, jsx: 'automatic', target: 'es2022',
  define: { 'process.env.NODE_ENV': '"production"' },
  legalComments: 'eof',
});
await mkdir(out + '/fonts', { recursive: true });
for (const alphabet of ['latin', 'cyrillic']) {
  for (const weight of [400, 500, 700]) {
    const file = 'roboto-' + alphabet + '-' + weight + '-normal.woff2';
    await copyFile('node_modules/@fontsource/roboto/files/' + file, out + '/fonts/' + file);
  }
}

// Include the licenses for packages that are actually in the distribution.
const packages = new Set(['node_modules/@fontsource/roboto']);
for (const file of Object.keys(result.metafile.inputs)) {
  const match = file.match(/^(.*node_modules\/(?:@[^/]+\/)?[^/]+)/);
  if (match) packages.add(match[1]);
}
const notices = [];
for (const dir of [...packages].sort()) {
  const license = (await readdir(dir)).find(name => /^licen[cs]e(?:\..*)?$/i.test(name));
  const pkg = JSON.parse(await readFile(dir + '/package.json', 'utf8'));
  const text = license ? await readFile(dir + '/' + license, 'utf8') : pkg.license;
  notices.push(pkg.name + ' ' + pkg.version + '\n' + text.trim());
}
await writeFile(out + '/notices.txt', notices.join('\n\n') + '\n');
