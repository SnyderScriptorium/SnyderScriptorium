const subscribe = document.getElementById('hearth-subscribe');
if (subscribe) {
  subscribe.addEventListener('submit', async (event) => {
    event.preventDefault();
    const status = document.getElementById('hearth-subscribe-status');
    const button = subscribe.querySelector('button');
    const data = new URLSearchParams(new FormData(subscribe));
    status.textContent = 'Subscribing…';
    button.disabled = true;
    try {
      const response = await fetch(subscribe.action, {method: 'POST', body: data});
      const result = await response.json();
      if (!response.ok || !result.ok) throw new Error();
      subscribe.reset();
      status.textContent = "You're on the list.";
    } catch {
      status.textContent = 'Could not subscribe. Try again in a moment.';
    } finally {
      button.disabled = false;
    }
  });
}
fetch('/api/visitor-count').then(response => response.ok ? response.json() : null).then(data => {
  if (!Number.isInteger(data?.visitors) || data.visitors < 1) return;
  const count = document.getElementById('hearth-visitor-count');
  count.textContent = `${data.visitors.toLocaleString('en-US')} estimated visitors so far`;
  count.hidden = false;
}).catch(() => {});
