// Поиск в выпадающих списках (select[data-searchable]).
// Над списком появляется поле фильтра; варианты, не содержащие текст, скрываются.
// Без JavaScript список работает как обычный select.
(function () {
  'use strict';
  function enhance(select) {
    if (select.dataset.enhanced || select.options.length < 8) return;
    select.dataset.enhanced = '1';
    var input = document.createElement('input');
    input.type = 'search';
    input.className = 'form-control form-control-sm mb-1';
    input.placeholder = select.dataset.searchPlaceholder || document.documentElement.dataset.searchPlaceholder || 'Поиск…';
    input.setAttribute('aria-label', input.placeholder + ' (' + (select.labels && select.labels[0] ? select.labels[0].textContent.trim() : '') + ')');
    input.setAttribute('aria-controls', select.id);
    select.parentNode.insertBefore(input, select);
    input.addEventListener('input', function () {
      var q = input.value.trim().toLowerCase();
      Array.prototype.forEach.call(select.options, function (opt) {
        var match = !q || opt.selected || opt.value === '' || opt.textContent.toLowerCase().indexOf(q) !== -1;
        opt.hidden = !match;
      });
    });
  }
  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('select[data-searchable]').forEach(enhance);
  });
})();
