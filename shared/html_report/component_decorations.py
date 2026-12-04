"""Generic browser enhancement for ordered-list card grids."""

from __future__ import annotations

from .safe_json import safe_json_for_script


class OrderedListCardsDecoration:
    """Upgrade ordered lists while retaining their no-JS source content."""

    def __init__(self, *, component_id: str, section: str = "", heading_prefix: str = "") -> None:
        self.component_id = component_id
        self.section = section
        self.heading_prefix = heading_prefix

    @property
    def js(self) -> str:
        config = safe_json_for_script({
            "id": self.component_id,
            "section": self.section,
            "heading": self.heading_prefix,
        })
        return f"""(function () {{
  const cfg = {config};
  const root = document.getElementById('report-body');
  if (!root) return;
  const heading = (cfg.section && Array.from(root.querySelectorAll('[data-sec]')).find(
    el => el.dataset.sec === cfg.section
  )) ||
    Array.from(root.querySelectorAll('h2,h3,h4')).find(h => h.textContent.includes(cfg.heading));
  if (!heading) return;
  const level = Number(heading.tagName.slice(1)) || 3;
  const lists = [];
  let label = null;
  let node = heading.nextElementSibling;
  while (node) {{
    const match = /^H([1-6])$/.exec(node.tagName || '');
    if (match && Number(match[1]) <= level) break;
    if (node.tagName === 'P' && (!cfg.heading || node.textContent.includes(cfg.heading))) label = node;
    if (node.tagName === 'OL') lists.push(node);
    node = node.nextElementSibling;
  }}
  if (!lists.length) return;
  if (label) label.classList.add('ke-label');
  const wrap = document.createElement('div');
  wrap.className = 'ke-list';
  wrap.dataset.componentId = cfg.id;
  wrap.dataset.componentType = 'card_grid';
  let sequence = 0;
  lists.forEach(list => {{
    const start = parseInt(list.getAttribute('start') || '', 10);
    Array.from(list.children).filter(item => item.tagName === 'LI').forEach((item, index) => {{
      sequence = Number.isFinite(start) ? start + index : sequence + 1;
      const card = document.createElement('div'); card.className = 'ke-card';
      const no = document.createElement('div'); no.className = 'ke-no'; no.textContent = String(sequence);
      const body = document.createElement('div'); body.className = 'ke-body';
      const strong = item.querySelector(':scope > strong');
      if (strong) {{ const title = document.createElement('div'); title.className = 'ke-title'; title.innerHTML = strong.innerHTML; body.appendChild(title); strong.remove(); }}
      const text = document.createElement('div'); text.className = 'ke-text'; text.innerHTML = item.innerHTML; body.appendChild(text);
      card.append(no, body); wrap.appendChild(card);
    }});
  }});
  lists[0].before(wrap);
  lists.forEach(list => list.remove());
}})();"""

    @property
    def css(self) -> str:
        return """
.ke-label { display:inline-flex;align-items:center;gap:8px;font-weight:650;color:var(--ink-1); }
.ke-label::before { content:"";width:7px;height:7px;border-radius:50%;background:var(--accent);box-shadow:0 0 0 3px var(--accent-soft); }
.ke-list { display:flex;flex-direction:column;gap:10px;margin:12px 0 20px; }
.ke-card { display:flex;gap:13px;padding:13px 16px;background:var(--surface);border:1px solid var(--line-2);border-left:3px solid var(--accent);border-radius:var(--r-md);box-shadow:var(--shadow-1); }
.ke-no { flex:0 0 24px;width:24px;height:24px;border-radius:50%;background:var(--accent);color:#fff;font-size:12px;font-weight:700;display:flex;align-items:center;justify-content:center;margin-top:2px;font-family:var(--font-mono); }
.ke-title { font-weight:650;color:var(--ink-1);line-height:1.6;margin-bottom:3px; }
.ke-text { color:var(--ink-2);font-size:14px;line-height:1.75; }
.ke-text .num-pos { color:var(--neg);font-weight:600; }
.ke-text .num-neg { color:var(--pos);font-weight:600; }
"""
