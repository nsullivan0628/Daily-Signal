// Topic filter, and a note when today's edition has not arrived. Works from a plain file, no server.
const topicOf = () => new URLSearchParams(location.hash.slice(1)).get('topic') || '';

function applyTopic() {
  const buttons = [...document.querySelectorAll('[data-topic]')];
  const active = buttons.find(b => b.dataset.topic === topicOf()) || buttons[0];
  if (!active) return;
  const topic = active.dataset.topic;
  let shown = 0;
  for (const row of document.querySelectorAll('.brief-row')) {
    row.hidden = Boolean(topic) && !row.dataset.topics.split(' ').includes(topic);
    if (!row.hidden) shown++;
  }
  for (const b of buttons) b === active ? b.setAttribute('aria-current', 'true') : b.removeAttribute('aria-current');
  document.getElementById('topic-name').textContent = active.textContent;
  document.getElementById('story-count').textContent = shown + (shown === 1 ? ' story' : ' stories');
  document.getElementById('no-stories').hidden = shown > 0;
  for (const a of document.querySelectorAll('[data-keep-topic]')) a.hash = topic ? 'topic=' + topic : '';
}

for (const b of document.querySelectorAll('[data-topic]')) b.addEventListener('click', () => {
  history.replaceState(null, '', b.dataset.topic ? '#topic=' + b.dataset.topic : location.pathname + location.search);
  b.closest('details').open = false;
  applyTopic();
});
addEventListener('hashchange', applyTopic);
applyTopic();

// Close an open menu with Escape or a click elsewhere.
const closeMenus = except => document.querySelectorAll('.nav-menu[open]').forEach(m => { if (m !== except) m.open = false; });
addEventListener('click', e => closeMenus(e.target.closest('.nav-menu')));
addEventListener('keydown', e => { if (e.key === 'Escape') closeMenus(); });

const late = document.getElementById('late');
if (late) {
  const checkAge = () => {
    const now = new Date();
    const today = [now.getFullYear(), now.getMonth() + 1, now.getDate()].map(n => String(n).padStart(2, '0')).join('-');
    late.hidden = late.dataset.latest >= today || now.getHours() < Number(late.dataset.hour);
  };
  checkAge();
  // A tab left open overnight picks up the new edition when you return to it.
  let loaded = Date.now();
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && Date.now() - loaded > 30 * 60 * 1000) location.reload();
  });
}
