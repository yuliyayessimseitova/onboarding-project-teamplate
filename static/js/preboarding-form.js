// Автоподстановка в форме пребординга из справочников (без inline-кода, CSP соблюдена).
// Поля, которые HR уже изменил вручную, не перезаписываются.
(function () {
  'use strict';
  var form = document.getElementById('preboarding-form');
  if (!form) return;
  var url = form.dataset.suggestUrl;
  var touched = {};
  ['department', 'manager', 'mentor', 'backup_mentor', 'greeter', 'packages'].forEach(function (name) {
    var el = form.elements[name];
    if (el) el.addEventListener('change', function () { touched[name] = true; });
  });
  function setValue(name, value) {
    var el = form.elements[name];
    if (!el || touched[name] || value === undefined) return;
    if (el.multiple) {
      var values = new Set(value);
      Array.prototype.forEach.call(el.options, function (o) { o.selected = values.has(o.value); });
    } else if (!el.value) {
      el.value = value;
    }
  }
  function refresh() {
    var job = form.elements.job_profile.value;
    var loc = form.elements.location.value;
    if (!job && !loc) return;
    var q = new URLSearchParams({ job: job || '', location: loc || '' });
    fetch(url + '?' + q.toString(), { credentials: 'same-origin', headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.ok ? r.json() : {}; })
      .then(function (data) {
        ['department', 'manager', 'mentor', 'backup_mentor', 'greeter', 'packages'].forEach(function (n) { setValue(n, data[n]); });
      })
      .catch(function () { /* подсказки необязательны */ });
  }
  form.elements.job_profile.addEventListener('change', refresh);
  form.elements.location.addEventListener('change', refresh);
})();
