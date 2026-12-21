(() => {
  const key = 'music-upgrader-theme';
  let choice = 'system';
  try { choice = localStorage.getItem(key) || 'system'; } catch (_) {}
  const valid = value => ['system', 'light', 'dark'].includes(value);
  const apply = value => {
    choice = valid(value) ? value : 'system';
    if (choice === 'system') delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = choice;
  };
  apply(choice);
  document.addEventListener('DOMContentLoaded', () => {
    const select = document.getElementById('theme-choice');
    if (!select) return;
    select.value = choice;
    select.addEventListener('change', () => {
      apply(select.value);
      try { localStorage.setItem(key, choice); } catch (_) {}
    });
  });
})();
