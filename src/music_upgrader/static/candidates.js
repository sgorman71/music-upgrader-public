// Keep checked albums when live discovery refreshes the table.
(() => {
  const state = document.getElementById('candidate-state');
  const form = document.getElementById('candidate-selection');
  if (!state || !form) return;
  const key = 'music-upgrader-candidates-' + state.dataset.scanId;
  const boxes = Array.from(form.querySelectorAll('input[name="album_ids"]'));
  try {
    const selected = new Set(JSON.parse(sessionStorage.getItem(key) || '[]'));
    boxes.forEach(box => { box.checked = selected.has(box.value); });
  } catch (_) { /* Selection still works without browser storage. */ }
  let filtersDirty = false;
  form.addEventListener('change', event => {
    if (event && event.target && event.target.getAttribute('form') === 'candidate-filters') filtersDirty = true;
    try {
      const selected = new Set(JSON.parse(sessionStorage.getItem(key) || '[]'));
      boxes.forEach(box => { if (box.checked) selected.add(box.value); else selected.delete(box.value); });
      sessionStorage.setItem(key, JSON.stringify(Array.from(selected)));
    }
    catch (_) { /* No persistent selection when storage is unavailable. */ }
  });
  form.addEventListener('input', event => {
    if (event.target.getAttribute('form') === 'candidate-filters') filtersDirty = true;
  });
  form.addEventListener('submit', () => {
    try { sessionStorage.removeItem(key); } catch (_) { /* Optional browser storage. */ }
  });
  {
    const refreshDelay = state.dataset.running === 'true' ? 5000 : 30000;
    setTimeout(() => {
      if (filtersDirty || (document.activeElement && document.activeElement.getAttribute('form') === 'candidate-filters')) return;
      // Without storage, preserve the current page while the user selects albums.
      try { sessionStorage.getItem(key); window.location.reload(); }
      catch (_) { if (!boxes.some(box => box.checked)) window.location.reload(); }
    }, refreshDelay);
  }
})();
