// Браузерная проверка ролей (A01 + начальный A35), Playwright/Chromium.
// Запуск: node scripts/ui_roles_smoke.js [BASE_URL]
// Берёт пароли вымышленных демо-учёток из var/demo_credentials.txt (вне Git),
// открывает 4 ОТДЕЛЬНЫЕ сессии браузера одновременно, входит через форму,
// для каждого языка (кнопками RU/KK/EN) и ширины 360/768/1440 проверяет:
// HTTP < 400, атрибут lang, отсутствие горизонтальной прокрутки, ошибок консоли
// (включая нарушения CSP); на 360 px — что меню открывается кнопкой.
// Скриншоты: test-artifacts/ui/roles/. В конце язык возвращается на RU.
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const base = (process.argv[2] || 'http://127.0.0.1:8000').replace(/\/$/, '');
const root = path.join(__dirname, '..');
const credFile = path.join(root, 'var', 'demo_credentials.txt');
const outDir = path.join(root, 'test-artifacts', 'ui', 'roles');
fs.mkdirSync(outDir, { recursive: true });

const creds = {};
for (const line of fs.readFileSync(credFile, 'utf-8').split('\n')) {
  if (!line.trim() || line.startsWith('#')) continue;
  const [user, pass] = line.trim().split(/\s+/);
  creds[user] = pass;
}

// pages — дополнительные страницы этапов 02+ (проверяются на тех же ширинах и языках).
const ROLES = [
  { user: 'hr.demo', home: '/hr/', menu: { ru: 'HR: управление адаптацией', kk: 'HR: бейімделуді басқару', en: 'HR: onboarding management' },
    pages: ['/hr/directories/', '/hr/directories/locations/', '/hr/directories/locations/import/', '/hr/kb/',
            '/hr/kb/review/', '/hr/integrations/', '/kb/?q=пропуск', 'DOC:Регламент выдачи IT-доступов',
            '/hr/preboarding/', '/hr/preboarding/new/', 'CASE:Ковалёва', '/hr/automation/',
            '/hr/plans/', '/hr/plans/profiles/', '/hr/plans/templates/', 'PLAN:Ковалёва', 'PLAN:Касымов',
            'EDIT:Ковалёва', 'TPL:производственный', '/hr/learning/', '/hr/learning/people/',
            'HREF:/hr/learning/:/hr/learning/modules/', 'HREF:/hr/learning/people/:/hr/learning/people/',
            '/hr/absences/', '/hr/absences/matrix/', '/hr/help/', '/hr/confidential/', '/hr/training/',
            '/assistant/', '/hr/surveys/', 'PERSON:Касымов', 'PERSON:Касымов>/terminate/',
            'PERSON:Касымов>/complete/', '/hr/analytics/', '/analytics/hr/metric/ttp/', '/analytics/hr/quality/',
            '/analytics/hr/passport/', '/analytics/hr/briefs/', '/analytics/hr/briefs/?period=monthly', '/risks/',
            'HREF:/risks/:/risks/', '/hr/lab/', '/hr/roi/', 'PERSON:Касымов>/milestones/', '/hr/automation/agent/',
            '/hr/automation/agent/audit/'] },
  { user: 'manager.sales', home: '/manager/', menu: { ru: 'Руководитель', kk: 'Басшы', en: 'Manager' },
    pages: ['/kb/?q=пропуск', '/manager/plans/', 'PLAN:Ковалёва', '/team/practice/',
            'HREF:/manager/:/team/network/', 'HREF:/manager/:/meetings/', '/team/training/', '/assistant/',
            '/manager/surveys/', 'PERSON:Касымов', 'PERSON:Касымов>/complete/', '/manager/analytics/',
            '/analytics/team/briefs/', '/risks/', 'PERSON:Касымов>/milestones/', '/hr/automation/agent/'] },
  { user: 'mentor.sales', home: '/mentor/', menu: { ru: 'Наставник', kk: 'Тәлімгер', en: 'Mentor' },
    pages: ['/kb/?q=продукт', '/team/practice/', '/team/training/', '/assistant/'] },
  { user: 'newbie.sales', home: '/me/', menu: { ru: 'Мой путь', kk: 'Менің жолым', en: 'My journey' },
    pages: ['/kb/?q=пропуск', 'DOC:Памятка первого дня', '/me/plan/', '/me/learning/', '/me/calendar/',
            'HREF:/me/learning/:/me/learning/', '/me/network/', 'HREF:/me/network/:/meetings/', '/assistant/',
            '/assistant/confidential/', '/assistant/requests/', '/me/training/', 'HREF:/me/training/:/me/training/',
            'HREF:/me/training/:/me/voice/', '/my/surveys/', 'HREF:/my/surveys/:/my/surveys/'] },
];
const WIDTHS = [[360, 740], [768, 1024], [1440, 900]];
const LANGS = ['ru', 'kk', 'en'];

async function checkRole(browser, role) {
  const results = [];
  const context = await browser.newContext();  // отдельные cookie = отдельная сессия
  const page = await context.newPage();
  const consoleErrors = [];
  page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text()); });
  page.on('pageerror', (e) => consoleErrors.push(String(e)));

  await page.goto(base + '/accounts/login/');
  await page.fill('#id_username', role.user);
  await page.fill('#id_password', creds[role.user]);
  await Promise.all([page.waitForNavigation(), page.click('#main button[type=submit]')]);
  const landed = new URL(page.url()).pathname;
  results.push({ ok: landed === role.home, msg: `${role.user}: вход → ${landed} (ожидалось ${role.home})` });

  for (const lang of LANGS) {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(base + role.home);
    await Promise.all([page.waitForNavigation(), page.click(`.aio-lang button[value="${lang}"]`)]);
    for (const [w, h] of WIDTHS) {
      await page.setViewportSize({ width: w, height: h });
      const resp = await page.goto(base + role.home);
      const htmlLang = await page.getAttribute('html', 'lang');
      const scrollW = await page.evaluate(() => document.documentElement.scrollWidth);
      const menuText = await page.locator('#aio-sidebar').textContent();
      const ok = resp.status() < 400 && htmlLang === lang && scrollW <= w && menuText.includes(role.menu[lang]);
      results.push({ ok, msg: `${role.user} ${lang} ${w}px: HTTP ${resp.status()}, lang=${htmlLang}, scrollWidth=${scrollW}, меню «${role.menu[lang]}» ${menuText.includes(role.menu[lang]) ? 'есть' : 'НЕТ'}` });
      if (w === 360) {
        const toggler = page.locator('button[data-bs-toggle="offcanvas"][data-bs-target="#aio-sidebar"]');
        await toggler.click();
        await page.locator('#aio-sidebar.show').waitFor({ timeout: 3000 }).catch(() => {});
        const opened = await page.locator('#aio-sidebar.show').count();
        results.push({ ok: opened === 1, msg: `${role.user} ${lang} 360px: мобильное меню ${opened ? 'открывается' : 'НЕ открывается'}` });
        if (lang === 'ru') await page.screenshot({ path: path.join(outDir, `${role.user}_${lang}_360_menu.png`) });
        await page.keyboard.press('Escape');
        await page.waitForFunction(() => {
          const el = document.getElementById('aio-sidebar');
          return !el.classList.contains('show') && !el.classList.contains('hiding');
        }, null, { timeout: 3000 }).catch(() => {});
      }
      if (lang === 'ru' || w === 360) {
        await page.screenshot({ path: path.join(outDir, `${role.user}_${lang}_${w}.png`), fullPage: true });
      }
      for (const extra of role.pages || []) {
        let url = extra;
        if (extra.startsWith('CASE:')) {
          await page.goto(base + '/hr/preboarding/');
          const caseLink = page.locator('a', { hasText: extra.slice(5) }).first();
          url = new URL(await caseLink.getAttribute('href'), base).pathname;
        } else if (/^(PLAN|EDIT):/.test(extra)) {
          // План ищем по ФИО в списке роли — без хардкода ID.
          const [kind, name] = extra.split(':');
          await page.goto(base + (role.user === 'hr.demo' ? '/hr/plans/' : '/manager/plans/'));
          const link = page.locator('a', { hasText: name }).first();
          url = new URL(await link.getAttribute('href'), base).pathname + (kind === 'EDIT' ? 'edit/' : '');
        } else if (extra.startsWith('HREF:')) {
          // Первая ссылка с нужным префиксом на странице-списке (не зависит от языка).
          const [, listUrl, prefix] = extra.split(':');
          await page.goto(base + listUrl);
          // Голосовые сценарии ведут на /me/training/<id>/ с переходом на /me/voice/<id>/ — ищем по mode.
          const sel = prefix === '/me/voice/' ? '#main a[data-mode="voice"]' : `#main a[href^="${prefix}"]:not([href="${prefix}"])`;
          const link = page.locator(sel).first();
          url = new URL(await link.getAttribute('href'), base).pathname;
        } else if (extra.startsWith('TPL:')) {
          await page.goto(base + '/hr/plans/templates/');
          const link = page.locator('a', { hasText: new RegExp(extra.slice(4), 'i') }).first();
          url = new URL(await link.getAttribute('href'), base).pathname;
        } else if (extra.startsWith('PERSON:')) {
          // Карточка сотрудника по имени (HR — из списка сотрудников, руководитель — из очереди), затем ссылка.
          const [name, then] = extra.slice(7).split('>');
          await page.goto(base + (role.user === 'hr.demo' ? '/hr/people/' : role.home));
          const link = page.locator('#main a', { hasText: name }).first();
          url = new URL(await link.getAttribute('href'), base).pathname;
          if (then) {
            await page.goto(base + url);
            url = new URL(await page.locator(`#main a[href*="${then}"]`).first().getAttribute('href'), base).pathname;
          }
        } else if (extra.startsWith('DOC:')) {
          // Документ ищем по названию через страницу поиска/реестра — без хардкода ID.
          await page.goto(base + (role.user === 'hr.demo' ? '/hr/kb/' : '/kb/?q=' + encodeURIComponent('пропуск')));
          const link = page.locator('a', { hasText: extra.slice(4) }).first();
          url = new URL(await link.getAttribute('href'), base).pathname;
        }
        const r2 = await page.goto(base + url);
        const lang2 = await page.getAttribute('html', 'lang');
        const sw2 = await page.evaluate(() => document.documentElement.scrollWidth);
        const ok2 = r2.status() < 400 && lang2 === lang && sw2 <= w;
        results.push({ ok: ok2, msg: `${role.user} ${lang} ${w}px ${extra}: HTTP ${r2.status()}, lang=${lang2}, scrollWidth=${sw2}` });
        if (lang === 'ru' && (w === 1440 || w === 360)) {
          const base_ = extra.replace(/[^a-z0-9]+/gi, '_').replace(/^_|_$/g, '') || 'page';
          const name = /^[A-Z]+:/.test(extra) ? `${base_}_${role.pages.indexOf(extra)}` : base_;
          await page.screenshot({ path: path.join(outDir, `${role.user}_${name}_${w}.png`), fullPage: true });
        }
      }
    }
  }
  // Возвращаем русский язык профиля.
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(base + role.home);
  await Promise.all([page.waitForNavigation(), page.click('.aio-lang button[value="ru"]')]);
  results.push({ ok: consoleErrors.length === 0, msg: `${role.user}: ошибок консоли/CSP — ${consoleErrors.length}${consoleErrors.length ? ': ' + consoleErrors.slice(0, 3).join(' | ') : ''}` });

  // Logout завершает сессию.
  await Promise.all([page.waitForNavigation(), page.click('form[action="/accounts/logout/"] button')]);
  await page.goto(base + role.home);
  const afterLogout = new URL(page.url()).pathname;
  results.push({ ok: afterLogout === '/accounts/login/', msg: `${role.user}: после выхода ${role.home} → ${afterLogout}` });
  await context.close();
  return results;
}

(async () => {
  const browser = await chromium.launch();
  const login = await browser.newPage({ viewport: { width: 360, height: 740 } });
  await login.goto(base + '/accounts/login/');
  await login.screenshot({ path: path.join(outDir, 'login_360.png'), fullPage: true });
  await login.close();
  // Четыре роли — параллельно, в отдельных контекстах (A01).
  const all = (await Promise.all(ROLES.map((r) => checkRole(browser, r)))).flat();
  await browser.close();
  let failures = 0;
  for (const r of all) { if (!r.ok) failures++; console.log(`${r.ok ? 'PASS' : 'FAIL'} ${r.msg}`); }
  console.log(failures ? `ИТОГ: ошибок ${failures} из ${all.length}` : `ИТОГ: все ${all.length} проверок пройдены`);
  process.exit(failures ? 1 : 0);
})();
