// Браузерная проверка интерфейса (Playwright, Chromium).
// Запуск: node scripts/ui_smoke.js [BASE_URL] [путь1,путь2,...]
//   по умолчанию BASE_URL=http://127.0.0.1:8000, путь "/".
// Проверяет: HTTP-статус, атрибут lang, отсутствие горизонтальной прокрутки
// на ширине 360/768/1440 px для языков ru/kk/en. Скриншоты (ru) сохраняются
// в test-artifacts/ui/ — папка исключена из Git.
// Требует установленный Playwright (есть в облачной среде Claude Code).
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const base = (process.argv[2] || 'http://127.0.0.1:8000').replace(/\/$/, '');
const pages = (process.argv[3] || '/').split(',');
const widths = [[360, 740], [768, 1024], [1440, 900]];
const langs = ['ru', 'kk', 'en'];
const outDir = path.join(__dirname, '..', 'test-artifacts', 'ui');
fs.mkdirSync(outDir, { recursive: true });

(async () => {
  const browser = await chromium.launch();
  let failures = 0;
  for (const p of pages) {
    for (const [w, h] of widths) {
      for (const lang of langs) {
        const page = await browser.newPage({ viewport: { width: w, height: h }, locale: lang,
          extraHTTPHeaders: { 'Accept-Language': lang } });
        const resp = await page.goto(base + p);
        const status = resp ? resp.status() : 0;
        const htmlLang = await page.getAttribute('html', 'lang');
        const scrollW = await page.evaluate(() => document.documentElement.scrollWidth);
        const ok = status < 400 && htmlLang === lang && scrollW <= w;
        if (!ok) failures++;
        console.log(`${ok ? 'PASS' : 'FAIL'} ${p} ${w}px ${lang}: HTTP ${status}, lang=${htmlLang}, scrollWidth=${scrollW}`);
        if (lang === 'ru') {
          const name = `${p.replace(/[^a-z0-9]+/gi, '_') || 'root'}_${w}.png`;
          await page.screenshot({ path: path.join(outDir, name), fullPage: true });
        }
        await page.close();
      }
    }
  }
  await browser.close();
  console.log(failures ? `ИТОГ: ошибок ${failures}` : 'ИТОГ: все проверки пройдены');
  process.exit(failures ? 1 : 0);
})();
