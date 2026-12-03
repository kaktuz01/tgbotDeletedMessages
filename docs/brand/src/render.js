const { chromium } = require('playwright');
(async () => {
  const [src, out, w, h, scale] = process.argv.slice(2);
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: +w, height: +h }, deviceScaleFactor: +(scale || 1) });
  await p.goto('file://' + src); await p.waitForTimeout(300);
  await p.screenshot({ path: out }); await b.close();
})();
