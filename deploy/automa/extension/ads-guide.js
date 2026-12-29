document.querySelector('#print').addEventListener('click', () => window.print());
const anchors = Array.from(document.querySelectorAll('nav a'));
const items = anchors.map(anchor => document.querySelector(anchor.hash));

function markCurrent() {
  const bottom = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4;
  const active = bottom ? items.length - 1 : Math.max(0, items.findLastIndex(item =>
    item.getBoundingClientRect().top < 132));
  anchors.forEach((anchor, i) => anchor.setAttribute('aria-current', String(i === active)));
}

window.addEventListener('scroll', markCurrent, { passive: true });
window.addEventListener('resize', markCurrent);
markCurrent();
