(function () {
  const manifestNode = document.getElementById('component-manifest');
  if (!manifestNode) return;
  const report = { status: 'ok', problems: [], components: {}, lazy: { pending: 0, resolved: 0, failed: 0 } };
  document.documentElement.setAttribute('data-component-lazy-state', 'ok');

  function flushReport() {
    if (report.problems.length) report.status = 'error';
    const node = document.getElementById('component-report') || document.createElement('script');
    node.id = 'component-report';
    node.type = 'application/json';
    node.textContent = JSON.stringify(report);
    if (!node.parentNode) document.body.appendChild(node);
    window.__componentAudit = report;
    document.documentElement.setAttribute('data-component-lazy-state',
      report.lazy.pending ? 'pending' : (report.lazy.failed ? 'error' : 'ok'));
  }
  function problem(id, message) {
    report.problems.push({ scope: 'component:' + id, message: message });
  }

  function findComponent(id) {
    return Array.from(document.querySelectorAll('[data-component-id]')).filter(
      el => el.dataset.componentId === id
    );
  }

  function findSection(key, legacyTitles) {
    const stamped = Array.from(document.querySelectorAll('[data-sec]')).find(
      el => el.dataset.sec === key
    );
    if (stamped) return stamped;
    const titles = Array.isArray(legacyTitles) ? legacyTitles : [];
    return Array.from(document.querySelectorAll('#report-body h2,#report-body h3,#report-body h4')).find(
      heading => titles.some(title => heading.textContent.includes(title))
    ) || null;
  }

  function follows(anchor, node) {
    return Boolean(anchor.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING);
  }

  function placementValid(el, spec, heading) {
    if (!heading) return false;
    if (spec.placement === 'before') return follows(el, heading);
    if (!follows(heading, el)) return false;
    const level = Number(heading.tagName.slice(1)) || 6;
    let node = heading.nextElementSibling;
    while (node && node !== el) {
      const match = /^H([1-6])$/.exec(node.tagName || '');
      if (match && (spec.placement === 'after' || Number(match[1]) <= level)) return false;
      node = node.nextElementSibling;
    }
    return node === el;
  }

  try {
    const manifest = JSON.parse(manifestNode.textContent || '{}');
    (manifest.components || []).forEach(spec => {
      if (spec.type === 'summary_hero') {
        const hero = document.querySelector('#report-body .summary-card');
        if (hero) {
          hero.dataset.componentId = spec.id;
          hero.dataset.componentType = spec.type;
        }
      }
    });
    (manifest.components || []).forEach(spec => {
      const matches = findComponent(spec.id);
      if (spec.kind === 'decoration') {
        const heading = findSection(spec.section, spec.legacy_titles);
        let sourceRequired = Boolean(spec.required);
        if (!sourceRequired && heading && spec.type === 'summary_hero') sourceRequired = true;
        if (!sourceRequired && heading && spec.type === 'card_grid') {
          const level = Number(heading.tagName.slice(1)) || 6;
          let node = heading.nextElementSibling;
          while (node) {
            const match = /^H([1-6])$/.exec(node.tagName || '');
            if (match && Number(match[1]) <= level) break;
            if (node.tagName === 'OL') { sourceRequired = true; break; }
            node = node.nextElementSibling;
          }
        }
        const optional = !sourceRequired;
        const detail = {
          present: matches.length === 1 || (optional && matches.length === 0),
          placement: true,
          optional: optional,
        };
        report.components[spec.id] = detail;
        if (matches.length > 1 || (spec.required && matches.length !== 1) ||
            (spec.count === 'one' && !optional && matches.length !== 1)) {
          problem(spec.id, 'decoration expected one runtime root, found ' + matches.length);
        }
        return;
      }
      const detail = { present: matches.length === 1, placement: false };
      report.components[spec.id] = detail;
      if (matches.length !== 1) {
        problem(spec.id, 'expected one component root, found ' + matches.length);
        return;
      }
      const el = matches[0];
      const heading = findSection(spec.section, spec.legacy_titles);
      detail.placement = placementValid(el, spec, heading);
      if (!detail.placement) {
        problem(spec.id, 'component is missing from section [' + spec.section + '] or violates ' + spec.placement);
      }
      if (el.dataset.componentType !== spec.type) {
        problem(spec.id, 'component type mismatch: ' + el.dataset.componentType + ' != ' + spec.type);
      }
    });
    (manifest.composed || []).forEach(relation => {
      const hosts = findComponent(relation.host);
      if (hosts.length !== 1) {
        problem(relation.overlay, 'overlay host is missing or duplicated: ' + relation.host);
        return;
      }
      const marks = Array.from(hosts[0].querySelectorAll('[data-overlay-id]')).filter(
        el => el.dataset.overlayId === relation.overlay
      );
      report.components[relation.overlay] = {
        present: marks.length > 0,
        placement: true,
        host: relation.host,
        count: marks.length,
      };
      if (!marks.length) problem(relation.overlay, 'overlay has no rendered mark inside host ' + relation.host);
    });
  } catch (error) {
    problem('manifest', String((error && error.message) || error));
  }

  document.querySelectorAll('[data-window-select]').forEach(button => {
    button.addEventListener('click', () => {
      const scope = button.closest('[data-component-id]') || document;
      const value = button.dataset.windowSelect;
      scope.querySelectorAll('[data-window-select]').forEach(item => {
        item.setAttribute('aria-pressed', String(item.dataset.windowSelect === value));
      });
      scope.querySelectorAll('[data-window-panel]').forEach(panel => {
        panel.hidden = panel.dataset.windowPanel !== value;
      });
    });
  });

  document.querySelectorAll('[data-explorer]').forEach(explorer => {
    const items = Array.from(explorer.querySelectorAll('[data-master-item]'));
    const details = Array.from(explorer.querySelectorAll('[data-detail-for]'));
    const controls = Array.from(explorer.querySelectorAll('[data-filter-key]'));
    const sortControl = explorer.querySelector('[data-sort-mode]');
    const groupControl = explorer.querySelector('[data-group-mode]');
    const list = explorer.querySelector('.rc-master-list > ol');
    const more = explorer.querySelector('[data-more]');
    const pageSize = Math.max(1, Number(explorer.dataset.pageSize) || 120);
    let limit = pageSize;
    let selected = explorer.dataset.initialSelect === 'first' ? '' : (explorer.dataset.initialSelect || '');

    function selectedQueries(control) {
      if (control.multiple) {
        return Array.from(control.selectedOptions).map(option => option.value.toLowerCase()).filter(Boolean);
      }
      const query = String(control.value || '').trim().toLowerCase();
      return query ? [query] : [];
    }

    function matches(item) {
      return controls.every(control => {
        const queries = selectedQueries(control);
        if (!queries.length || queries.includes('__all__')) return true;
        const key = control.dataset.filterKey;
        if (key === 'search') return queries.some(query => item.textContent.toLowerCase().includes(query));
        const actual = String(item.getAttribute('data-' + key) || '').toLowerCase();
        if (queries.every(query => query === 'true' || query === 'false')) {
          return queries.includes(actual || 'false');
        }
        const values = actual.split('|');
        return queries.some(query => values.includes(query));
      });
    }

    function compare(mode, a, b) {
      const av = a.getAttribute('data-sort-' + mode) || '';
      const bv = b.getAttribute('data-sort-' + mode) || '';
      const an = Number(av), bn = Number(bv);
      if (av !== '' && bv !== '' && Number.isFinite(an) && Number.isFinite(bn) && an !== bn) return an - bn;
      const compared = av.localeCompare(bv, 'zh-CN', { numeric: true });
      return compared || Number(a.dataset.index) - Number(b.dataset.index);
    }

    function orderedItems() {
      const mode = sortControl ? sortControl.value : 'input';
      const group = groupControl ? groupControl.value : 'flat';
      const ordered = items.slice().sort((a, b) => compare(mode, a, b));
      if (group && group !== 'flat' && group !== 'input') {
        ordered.sort((a, b) => {
          const av = a.getAttribute('data-' + group) || '';
          const bv = b.getAttribute('data-' + group) || '';
          return av.localeCompare(bv, 'zh-CN', { numeric: true }) || compare(mode, a, b);
        });
      }
      return ordered;
    }

    function loadLazy(detail) {
      const target = detail.querySelector('[data-lazy-url]');
      if (!target || target.dataset.lazyLoaded === 'true' || target.dataset.lazyLoaded === 'loading' || target.dataset.lazyLoaded === 'error') return;
      target.dataset.lazyLoaded = 'loading';
      target.textContent = '加载中…';
      report.lazy.pending += 1;
      flushReport();
      let url;
      try {
        url = new URL(target.dataset.lazyUrl, document.baseURI);
        if (url.origin !== location.origin) throw new Error('cross-origin lazy data is not allowed');
      } catch (error) {
        target.dataset.lazyLoaded = 'error';
        target.textContent = '数据地址无效或跨源，请使用直接读取链接。';
        report.lazy.pending = Math.max(0, report.lazy.pending - 1);
        report.lazy.failed += 1;
        problem(detail.dataset.detailFor || 'lazy', 'invalid or cross-origin lazy data URL');
        flushReport();
        return;
      }
      fetch(url.href, { cache: 'no-cache' }).then(response => {
        if (!response.ok) throw new Error('HTTP ' + response.status);
        return response.json();
      }).then(payload => {
        target.textContent = typeof payload === 'string' ? payload :
          (payload && typeof payload.text === 'string' ? payload.text : JSON.stringify(payload, null, 2));
        target.dataset.lazyLoaded = 'true';
        report.lazy.pending = Math.max(0, report.lazy.pending - 1);
        report.lazy.resolved += 1;
        flushReport();
      }).catch(error => {
        target.textContent = '详细数据加载失败：' + String((error && error.message) || error);
        target.dataset.lazyLoaded = 'error';
        report.lazy.pending = Math.max(0, report.lazy.pending - 1);
        report.lazy.failed += 1;
        problem(detail.dataset.detailFor || 'lazy', 'lazy load failed: ' + String((error && error.message) || error));
        flushReport();
      });
    }

    function select(id) {
      selected = id;
      items.forEach(item => item.setAttribute('aria-current', String(item.dataset.itemId === id)));
      details.forEach(detail => {
        detail.hidden = detail.dataset.detailFor !== id;
        if (!detail.hidden) loadLazy(detail);
      });
    }

    function apply() {
      const ordered = orderedItems();
      const visible = ordered.filter(matches);
      const selectedIndex = visible.findIndex(item => item.dataset.itemId === selected);
      if (selectedIndex >= limit) limit = (Math.floor(selectedIndex / pageSize) + 1) * pageSize;
      const pageItems = visible.slice(0, limit);
      ordered.forEach(item => { item.hidden = !matches(item) || visible.indexOf(item) >= limit; });
      if (list) ordered.forEach(item => list.appendChild(item));
      if (list) {
        list.querySelectorAll('[data-runtime-group]').forEach(node => node.remove());
        const group = groupControl ? groupControl.value : 'flat';
        if (group && group !== 'flat' && group !== 'input') {
          let previous = null;
          visible.slice(0, limit).forEach(item => {
            const value = item.getAttribute('data-' + group) || '未分组';
            if (value !== previous) {
              const heading = document.createElement('li');
              heading.className = 'rc-runtime-group';
              heading.dataset.runtimeGroup = group;
              heading.textContent = value;
              list.insertBefore(heading, item);
              previous = value;
            }
          });
        }
      }
      if (more) more.hidden = visible.length <= limit;
      if (!pageItems.some(item => item.dataset.itemId === selected)) {
        select(pageItems.length ? pageItems[0].dataset.itemId : '');
      } else {
        select(selected);
      }
      const empty = explorer.querySelector('[data-filter-empty]');
      if (empty) empty.hidden = visible.length > 0;
    }

    items.forEach(item => item.addEventListener('click', () => select(item.dataset.itemId)));
    controls.forEach(control => control.addEventListener('input', () => { limit = pageSize; apply(); }));
    controls.forEach(control => control.addEventListener('change', () => { limit = pageSize; apply(); }));
    [sortControl, groupControl].filter(Boolean).forEach(control => {
      control.addEventListener('change', () => { limit = pageSize; apply(); });
    });
    if (more) more.addEventListener('click', () => { limit += pageSize; apply(); });
    apply();
    explorer.dataset.componentEnhanced = 'true';
  });

  flushReport();
})();
