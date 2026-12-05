// Генерация вымышленных демо-PDF для NOVA Demo (запускается разработчиком один раз;
// результат хранится в apps/knowledge/demo_docs/). Требует Playwright/Chromium.
//   node scripts/make_demo_pdfs.js
const { chromium } = require('playwright');
const path = require('path');
const out = path.join(__dirname, '..', 'apps', 'knowledge', 'demo_docs');

const css = `body{font-family:"DejaVu Sans",Arial,sans-serif;font-size:12pt;color:#214A65;margin:0}
h1{font-size:18pt}h2{font-size:14pt;margin-top:18pt}.demo{border:2px solid #FFD66B;padding:6pt;margin-bottom:12pt}
.page{page-break-after:always}`;
const demo = '<p class="demo">DEMO · Все данные вымышлены · NOVA Demo</p>';

const docs = {
  'it_access_v1.pdf': `<div class="page">${demo}<h1>Регламент выдачи IT-доступов новым сотрудникам (DEMO), версия 1</h1>
<h2>1. Назначение</h2><p>Регламент описывает порядок подготовки учётной записи, почты и доступов к рабочим системам для нового сотрудника NOVA Demo.</p>
<h2>2. Сроки</h2><p>Заявку на доступы руководитель или HR создаёт не позднее чем за 5 рабочих дней до выхода сотрудника. Учётная запись и корпоративная почта готовятся за 3 рабочих дня.</p></div>
<div class="page">${demo}<h2>3. Состав доступов</h2><p>Базовый пакет: учётная запись, корпоративная почта, мессенджер, доступ к порталу адаптации. Дополнительные системы выдаются по пакету должности после согласования руководителем.</p>
<h2>4. Пароли</h2><p>Пароль от учётной записи сотрудник получает лично в первый рабочий день у IT-специалиста. Пароли не пересылаются по почте.</p></div>`,
  'it_access_v2.pdf': `<div class="page">${demo}<h1>Регламент выдачи IT-доступов новым сотрудникам (DEMO), версия 2</h1>
<h2>1. Назначение</h2><p>Регламент описывает порядок подготовки учётной записи, почты и доступов к рабочим системам для нового сотрудника NOVA Demo.</p>
<h2>2. Сроки</h2><p>Заявку на доступы руководитель или HR создаёт не позднее чем за 7 рабочих дней до выхода сотрудника. Учётная запись и корпоративная почта готовятся за 3 рабочих дня.</p></div>
<div class="page">${demo}<h2>3. Состав доступов</h2><p>Базовый пакет: учётная запись, корпоративная почта, мессенджер, доступ к порталу адаптации, VPN для гибридного формата. Дополнительные системы выдаются по пакету должности после согласования руководителем.</p>
<h2>4. Пароли</h2><p>Пароль от учётной записи сотрудник получает лично в первый рабочий день у IT-специалиста. Пароли не пересылаются по почте.</p></div>`,
  'safety_intro.pdf': `<div class="page">${demo}<h1>Вводный инструктаж по охране труда (DEMO)</h1>
<h2>1. Общие положения</h2><p>Вводный инструктаж проходят все новые сотрудники производственной площадки до начала работы. Без отметки о прохождении инструктажа допуск к оборудованию запрещён.</p>
<h2>2. Средства индивидуальной защиты</h2><p>Каска, защитные очки, перчатки и обувь с защитным подноском выдаются на складе СИЗ в первый день под подпись.</p>
<h2>3. Работа под контролем</h2><p>Первые смены новый сотрудник работает только под контролем наставника. Самостоятельная работа — после проверки практических навыков мастером участка.</p></div>`,
};

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  for (const [name, body] of Object.entries(docs)) {
    await page.setContent(`<html><head><meta charset="utf-8"><style>${css}</style></head><body>${body}</body></html>`);
    await page.pdf({ path: path.join(out, name), format: 'A4', margin: { top: '20mm', bottom: '20mm', left: '18mm', right: '18mm' } });
    console.log('создан', name);
  }
  // «Скан» без текстового слоя: текст рисуется на canvas и вставляется картинкой.
  await page.setContent(`<html><body style="margin:0"><canvas id="c" width="1240" height="700"></canvas></body></html>`);
  const png = await page.evaluate(() => {
    const c = document.getElementById('c'); const x = c.getContext('2d');
    x.fillStyle = '#fff'; x.fillRect(0, 0, 1240, 700); x.fillStyle = '#222'; x.font = '36px serif';
    ['DEMO — СКАН', 'Приказ № 0 (вымышленный) о назначении наставников', 'NOVA Demo', 'Подпись: ____________'].forEach((t, i) => x.fillText(t, 80, 120 + i * 90));
    return c.toDataURL('image/png');
  });
  await page.setContent(`<html><body style="margin:0"><img src="${png}" style="width:100%"></body></html>`);
  await page.pdf({ path: path.join(out, 'scanned_order.pdf'), format: 'A4' });
  console.log('создан scanned_order.pdf');
  await browser.close();
})();
