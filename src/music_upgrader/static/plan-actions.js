// Submit ordinary forms while giving immediate feedback and blocking double clicks.
(() => {
  document.querySelectorAll('form[data-import-action]').forEach(form => {
    form.addEventListener('submit', event => {
      if (form.getAttribute('aria-busy') === 'true') {
        event.preventDefault();
        return;
      }
      form.setAttribute('aria-busy', 'true');
      const button = form.querySelector('button');
      button.disabled = true;
      button.textContent = 'Submitting…';
      const feedback = form.querySelector('[data-import-feedback]');
      if (feedback) feedback.textContent = 'Submitting import to Lidarr. Please wait…';
      const card = form.closest('article');
      if (card) card.querySelectorAll('button').forEach(action => { action.disabled = true; });
    });
  });
  // A back/forward-cache page may contain the old disabled button; fetch live status.
  window.addEventListener('pageshow', event => {
    if (event.persisted && document.querySelector('form[data-import-action][aria-busy="true"]')) {
      window.location.reload();
    }
  });
})();
