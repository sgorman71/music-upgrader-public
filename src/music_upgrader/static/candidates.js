// Preserve checked albums across explicit navigation and manual refresh.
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
  form.addEventListener('change', event => {
    try {
      const selected = new Set(JSON.parse(sessionStorage.getItem(key) || '[]'));
      boxes.forEach(box => { if (box.checked) selected.add(box.value); else selected.delete(box.value); });
      sessionStorage.setItem(key, JSON.stringify(Array.from(selected)));
    }
    catch (_) { /* No persistent selection when storage is unavailable. */ }
  });
  form.addEventListener('submit', () => {
    try { sessionStorage.removeItem(key); } catch (_) { /* Optional browser storage. */ }
  });
})();
