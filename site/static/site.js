(function () {
  // purpose filter on the home page
  document.querySelectorAll('[data-filter]').forEach(function (b) {
    b.addEventListener('click', function () {
      var f = b.dataset.filter;
      document.querySelectorAll('[data-filter]').forEach(function (o) { o.classList.toggle('on', o === b); });
      document.querySelectorAll('[data-purposes]').forEach(function (c) {
        c.hidden = !!f && c.dataset.purposes.split(' ').indexOf(f) < 0;
      });
    });
  });

  function copied(el, text) {
    var done = function () {
      var old = el.textContent; el.classList.add('done');
      if (el.tagName === 'BUTTON' && !el.classList.contains('swatch')) el.textContent = 'Copied';
      setTimeout(function () { el.classList.remove('done'); if (el.textContent === 'Copied') el.textContent = old; }, 1200);
    };
    if (navigator.clipboard) navigator.clipboard.writeText(text).then(done);
  }
  document.querySelectorAll('[data-copy]').forEach(function (b) {
    b.addEventListener('click', function () { copied(b, b.dataset.copy); });
  });
  document.querySelectorAll('[data-copy-from]').forEach(function (b) {
    b.addEventListener('click', function () { copied(b, document.getElementById(b.dataset.copyFrom).value); });
  });

  // variant page: which preview, and at what width
  var live = document.getElementById('live');
  if (live) {
    document.querySelectorAll('[data-show]').forEach(function (b) {
      b.addEventListener('click', function () {
        document.querySelectorAll('[data-show]').forEach(function (o) { o.classList.toggle('on', o === b); });
        live.src = b.dataset.show;
      });
    });
    var wrap = document.querySelector('.frame-wrap');
    document.querySelectorAll('[data-width]').forEach(function (b) {
      b.addEventListener('click', function () {
        document.querySelectorAll('[data-width]').forEach(function (o) { o.classList.toggle('on', o === b); });
        wrap.style.maxWidth = b.dataset.width ? b.dataset.width + 'px' : 'none';
      });
    });
  }
})();
