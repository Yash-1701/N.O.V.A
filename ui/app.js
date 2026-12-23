/* N.O.V.A. ARKA-Inspired Tactical HUD Client */
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);

  const els = {
    body: document.body,
    orb: $('nova-orb'),
    stateLabel: $('state-label'),
    stateDetail: $('state-detail'),
    transcript: $('transcript-text'),
    chatStream: $('chat-stream'),
    emptyState: $('empty-state'),
    chatForm: $('chat-form'),
    chatInput: $('chat-input'),
    btnTalk: $('btn-talk'),
    btnStop: $('btn-stop'),
    btnShutdown: $('btn-shutdown'),
    btnBriefing: $('btn-briefing'),
    btnDrawerOpen: $('btn-drawer-open'),
    micSelect: $('mic-select'),
    wakeToggle: $('wake-toggle'),
    ttsToggle: $('tts-toggle'),
    weather: $('weather-text'),
    home: $('home-text'),
    pillClock: $('pill-clock'),
    pillCpu: $('pill-cpu'),
    pillRam: $('pill-ram'),
    pillBatt: $('pill-batt'),
    pillAlerts: $('pill-alerts'),
    pillSpotify: $('pill-spotify'),
    pillModel: $('pill-model'),
    errorBanner: $('error-banner'),
    errorBannerText: $('error-banner-text'),
    btnDismissError: $('btn-dismiss-error'),
    logPanel: $('log-panel'),
    logList: $('log-list'),
    warnCount: $('warn-count'),
    errCount: $('err-count'),
    codeCount: $('code-count'),
    drawer: $('code-drawer'),
    drawerClose: $('drawer-close'),
    drawerTitle: $('drawer-title'),
    drawerLang: $('drawer-lang'),
    drawerTabs: $('drawer-tabs'),
    drawerCode: $('drawer-code'),
    savePathInput: $('save-path-input'),
    btnSaveCode: $('btn-save-code'),
    saveFeedback: $('save-feedback'),
    confirmDialog: $('confirm-dialog'),
    confirmDesc: $('confirm-desc'),
    btnConfirmOk: $('btn-confirm-ok'),
    btnConfirmCancel: $('btn-confirm-cancel'),
  };

  const state = {
    ws: null,
    warnTotal: 0,
    errTotal: 0,
    artifacts: [],
    activeArtifactId: null,
    pendingConfirmId: null,
    reconnectTimer: null,
  };

  // ---------------------------------------------------------------
  // Clock & State
  // ---------------------------------------------------------------
  function tickClock() {
    const now = new Date();
    els.pillClock.textContent = now.toLocaleTimeString([], { hour12: false });
  }
  tickClock();
  setInterval(tickClock, 1000);

  function setHudState(st, detail) {
    const valid = ['idle', 'listening', 'thinking', 'speaking', 'error'];
    const safe = valid.includes(st) ? st : 'idle';
    els.body.dataset.state = safe;
    els.stateLabel.textContent = safe.toUpperCase();
    els.stateDetail.textContent = detail || safe;
    els.orb.setAttribute('aria-label', `NOVA status orb: ${safe}`);
  }

  function showErrorBanner(text) {
    els.errorBannerText.textContent = text;
    els.errorBanner.hidden = false;
  }

  els.btnDismissError.addEventListener('click', () => {
    els.errorBanner.hidden = true;
  });

  // ---------------------------------------------------------------
  // Logging
  // ---------------------------------------------------------------
  function appendLog(entry) {
    const level = (entry.level || 'INFO').toUpperCase();
    if (level === 'WARNING') {
      state.warnTotal += 1;
      els.warnCount.textContent = `${state.warnTotal} warn`;
    } else if (level === 'ERROR' || level === 'CRITICAL') {
      state.errTotal += 1;
      els.errCount.textContent = `${state.errTotal} err`;
      showErrorBanner(`[${entry.source || 'system'}] ${entry.message}`);
      els.logPanel.open = true;
    }

    const row = document.createElement('div');
    row.className = `log-entry ${level}`;
    row.textContent = `[${entry.timestamp || '--:--:--'}] [${level}] [${entry.source || 'core'}] ${entry.message || ''}`;
    els.logList.appendChild(row);
    while (els.logList.children.length > 200) {
      els.logList.removeChild(els.logList.firstChild);
    }
    els.logList.scrollTop = els.logList.scrollHeight;
  }

  // ---------------------------------------------------------------
  // Telemetry & Mic List
  // ---------------------------------------------------------------
  function updateTelemetry(status) {
    if (!status) return;
    if (status.system && status.system.ok) {
      els.pillCpu.textContent = `CPU ${status.system.cpu_percent}%`;
      els.pillRam.textContent = `RAM ${status.system.ram_percent}%`;
      if (status.system.battery) {
        els.pillBatt.hidden = false;
        const chg = status.system.battery.plugged ? '⚡' : '';
        els.pillBatt.textContent = `BAT ${status.system.battery.percent}%${chg}`;
      }
    }
    els.pillAlerts.textContent = `Alerts: ${status.alerts_count ?? 0}`;
    if (status.spotify) {
      els.pillSpotify.textContent = `Spotify: ${status.spotify.mode}`;
    }
    if (status.brain) {
      els.pillModel.textContent = `Brain: ${status.brain.active_model}`;
    }
    if (status.weather) {
      els.weather.textContent = status.weather;
    }
    if (status.smart_home_summary) {
      els.home.textContent = `Home: ${status.smart_home_summary}`;
    }
    if (typeof status.wake_enabled === 'boolean') {
      els.wakeToggle.checked = status.wake_enabled;
    }
  }

  function populateMicrophones(mics, selectedIndex) {
    els.micSelect.textContent = '';
    const autoOpt = document.createElement('option');
    autoOpt.value = '';
    autoOpt.textContent = 'Auto (System Default)';
    els.micSelect.appendChild(autoOpt);

    (mics || []).forEach((m) => {
      const opt = document.createElement('option');
      opt.value = String(m.index);
      opt.textContent = `[${m.index}] ${m.name}${m.is_default ? ' (default)' : ''}`;
      if (selectedIndex !== null && selectedIndex !== undefined && Number(selectedIndex) === Number(m.index)) {
        opt.selected = true;
      }
      els.micSelect.appendChild(opt);
    });
  }

  // ---------------------------------------------------------------
  // Lightweight Offline Syntax Highlighter (safe DOM nodes)
  // ---------------------------------------------------------------
  const KEYWORDS = new Set([
    'def', 'class', 'return', 'import', 'from', 'as', 'if', 'elif', 'else', 'for', 'while',
    'try', 'except', 'finally', 'with', 'async', 'await', 'lambda', 'yield', 'pass', 'break',
    'continue', 'and', 'or', 'not', 'in', 'is', 'None', 'True', 'False', 'function', 'const',
    'let', 'var', 'new', 'export', 'default', 'switch', 'case', 'SELECT', 'FROM', 'WHERE',
    'INSERT', 'UPDATE', 'DELETE', 'CREATE', 'TABLE', 'ORDER', 'BY', 'LIMIT',
  ]);

  function highlightInto(codeEl, code, lang) {
    codeEl.textContent = '';
    const tokenRegex = /(#.*$|\/\/.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/gm;
    let lastIndex = 0;
    const frag = document.createDocumentFragment();
    let match;
    while ((match = tokenRegex.exec(code)) !== null) {
      if (match.index > lastIndex) {
        frag.appendChild(document.createTextNode(code.slice(lastIndex, match.index)));
      }
      const tok = match[0];
      const span = document.createElement('span');
      if (tok.startsWith('#') || tok.startsWith('//')) {
        span.className = 'tok-cmt';
      } else if (tok.startsWith('"') || tok.startsWith("'") || tok.startsWith('`')) {
        span.className = 'tok-str';
      } else if (/^\d/.test(tok)) {
        span.className = 'tok-num';
      } else if (KEYWORDS.has(tok) || (lang === 'sql' && KEYWORDS.has(tok.toUpperCase()))) {
        span.className = 'tok-kw';
      } else if (code[match.index + tok.length] === '(') {
        span.className = 'tok-fn';
      }
      span.textContent = tok;
      frag.appendChild(span);
      lastIndex = tokenRegex.lastIndex;
    }
    if (lastIndex < code.length) {
      frag.appendChild(document.createTextNode(code.slice(lastIndex)));
    }
    codeEl.appendChild(frag);
  }

  // ---------------------------------------------------------------
  // Safe Markdown Renderer (supports tables, code blocks, lists, inline bold/code)
  // ---------------------------------------------------------------
  function appendInlineFormatted(parent, text) {
    // Handle safe markdown links [label](https://...) alongside bold/inline code/italic
    const regex = /(\[[^\]]+\]\((?:https?:\/\/|spotify:)[^\s)]+\)|\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/g;
    let last = 0;
    let m;
    while ((m = regex.exec(text)) !== null) {
      if (m.index > last) {
        parent.appendChild(document.createTextNode(text.slice(last, m.index)));
      }
      const part = m[0];
      if (part.startsWith('[')) {
        const lm = part.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
        if (lm) {
          const a = document.createElement('a');
          a.textContent = lm[1];
          a.href = lm[2];
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          a.className = 'hud-link';
          parent.appendChild(a);
        } else {
          parent.appendChild(document.createTextNode(part));
        }
      } else if (part.startsWith('**')) {
        const strong = document.createElement('strong');
        strong.textContent = part.slice(2, -2);
        parent.appendChild(strong);
      } else if (part.startsWith('`')) {
        const code = document.createElement('code');
        code.textContent = part.slice(1, -1);
        parent.appendChild(code);
      } else {
        const em = document.createElement('em');
        em.textContent = part.slice(1, -1);
        parent.appendChild(em);
      }
      last = regex.lastIndex;
    }
    if (last < text.length) {
      parent.appendChild(document.createTextNode(text.slice(last)));
    }
  }

  function renderRichText(container, rawText) {
    const text = String(rawText || '');
    // Split fenced code blocks first
    const fenceRegex = /```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g;
    let last = 0;
    let match;
    while ((match = fenceRegex.exec(text)) !== null) {
      if (match.index > last) {
        renderProseAndTables(container, text.slice(last, match.index));
      }
      const lang = (match[1] || 'text').toLowerCase();
      const code = match[2].replace(/\s+$/, '');
      const card = document.createElement('div');
      card.className = 'msg-code-card';
      const head = document.createElement('div');
      head.className = 'msg-code-head';
      const label = document.createElement('span');
      label.textContent = lang.toUpperCase();
      const openBtn = document.createElement('button');
      openBtn.type = 'button';
      openBtn.className = 'btn btn-ghost btn-sm';
      openBtn.textContent = 'Open in Drawer';
      openBtn.addEventListener('click', () => {
        const art = addArtifact({
          id: `local_${Date.now()}_${Math.random().toString(16).slice(2, 6)}`,
          title: `snippet.${lang === 'python' ? 'py' : lang}`,
          language: lang,
          code,
          file_path: '',
          saved: false,
        });
        selectArtifact(art.id);
        openDrawer();
      });
      head.append(label, openBtn);
      const pre = document.createElement('pre');
      const codeEl = document.createElement('code');
      highlightInto(codeEl, code, lang);
      pre.appendChild(codeEl);
      card.append(head, pre);
      container.appendChild(card);
      last = fenceRegex.lastIndex;
    }
    if (last < text.length) {
      renderProseAndTables(container, text.slice(last));
    }
  }

  function renderProseAndTables(container, chunk) {
    const lines = chunk.split('\n');
    let i = 0;
    while (i < lines.length) {
      const line = lines[i].trim();
      if (!line) { i += 1; continue; }

      // Markdown Table
      if (line.startsWith('|') && i + 1 < lines.length && /^\|[\s:|-]+\|/.test(lines[i + 1].trim())) {
        const wrap = document.createElement('div');
        wrap.className = 'msg-table-wrap';
        const table = document.createElement('table');
        table.className = 'msg-table';
        const headers = line.slice(1, line.endsWith('|') ? -1 : undefined).split('|').map((s) => s.trim());
        const thead = document.createElement('thead');
        const trH = document.createElement('tr');
        headers.forEach((h) => {
          const th = document.createElement('th');
          appendInlineFormatted(th, h);
          trH.appendChild(th);
        });
        thead.appendChild(trH);
        table.appendChild(thead);
        i += 2; // skip divider row
        const tbody = document.createElement('tbody');
        while (i < lines.length && lines[i].trim().startsWith('|')) {
          const rowLine = lines[i].trim();
          const cells = rowLine.slice(1, rowLine.endsWith('|') ? -1 : undefined).split('|').map((s) => s.trim());
          const tr = document.createElement('tr');
          cells.forEach((c) => {
            const td = document.createElement('td');
            appendInlineFormatted(td, c);
            tr.appendChild(td);
          });
          tbody.appendChild(tr);
          i += 1;
        }
        table.appendChild(tbody);
        wrap.appendChild(table);
        container.appendChild(wrap);
        continue;
      }

      // Bullet list
      if (/^[-*•]\s+/.test(line)) {
        const ul = document.createElement('ul');
        while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
          const li = document.createElement('li');
          appendInlineFormatted(li, lines[i].trim().replace(/^[-*•]\s+/, ''));
          ul.appendChild(li);
          i += 1;
        }
        container.appendChild(ul);
        continue;
      }

      // Headings (#, ##, ###)
      const hMatch = line.match(/^(#{1,3})\s+(.+)$/);
      if (hMatch) {
        const tag = hMatch[1].length === 1 ? 'h3' : 'h4';
        const heading = document.createElement(tag);
        heading.className = 'msg-heading';
        appendInlineFormatted(heading, hMatch[2]);
        container.appendChild(heading);
        i += 1;
        continue;
      }

      // Paragraph
      const p = document.createElement('p');
      appendInlineFormatted(p, lines[i]);
      container.appendChild(p);
      i += 1;
    }
  }

  function appendMessage(msg) {
    if (els.emptyState) {
      els.emptyState.hidden = true;
    }
    const card = document.createElement('article');
    card.className = `msg msg-${msg.role === 'user' ? 'user' : 'assistant'}`;

    const meta = document.createElement('div');
    meta.className = 'msg-meta';
    const who = document.createElement('span');
    who.textContent = msg.role === 'user' ? 'BOSS' : 'N.O.V.A.';
    const ts = document.createElement('span');
    ts.textContent = msg.timestamp || '';
    meta.append(who, ts);
    if (msg.model && msg.role !== 'user') {
      const mod = document.createElement('span');
      mod.textContent = `• ${msg.model}`;
      meta.appendChild(mod);
    }

    const body = document.createElement('div');
    body.className = 'msg-body';
    renderRichText(body, msg.text);
    card.append(meta, body);

    const toolList = msg.actions || msg.tools || [];
    if (toolList.length) {
      const row = document.createElement('div');
      row.className = 'tool-row';
      toolList.forEach((t) => {
        const chip = document.createElement('span');
        chip.className = `tool-chip ${t.status || ''}`;
        chip.textContent = `${t.name}: ${t.status}`;
        chip.title = t.summary || '';
        row.appendChild(chip);
      });
      card.appendChild(row);
    }

    if (msg.suggestions && msg.suggestions.length) {
      const row = document.createElement('div');
      row.className = 'suggestion-row';
      msg.suggestions.forEach((s) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'chip';
        btn.textContent = s;
        btn.addEventListener('click', () => sendChat(s));
        row.appendChild(btn);
      });
      card.appendChild(row);
    }

    els.chatStream.appendChild(card);
    els.chatStream.scrollTop = els.chatStream.scrollHeight;
  }

  // ---------------------------------------------------------------
  // Code Drawer (Native Modal Dialog + Scroll Snap)
  // ---------------------------------------------------------------
  const drawerScroller = els.drawer.querySelector('.Drawer-scroller');
  const drawerSheet = els.drawer.querySelector('.Drawer-sheet');

  function addArtifact(artifact) {
    const existing = state.artifacts.find((a) => a.id === artifact.id);
    if (existing) return existing;
    state.artifacts.unshift(artifact);
    if (state.artifacts.length > 25) state.artifacts.pop();
    els.codeCount.textContent = String(state.artifacts.length);
    renderDrawerTabs();
    return artifact;
  }

  function renderDrawerTabs() {
    els.drawerTabs.textContent = '';
    state.artifacts.forEach((art) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.role = 'tab';
      btn.className = `drawer-tab${art.id === state.activeArtifactId ? ' active' : ''}`;
      btn.textContent = art.title + (art.saved ? ' ✓' : '');
      btn.addEventListener('click', () => selectArtifact(art.id));
      els.drawerTabs.appendChild(btn);
    });
  }

  function selectArtifact(id) {
    const art = state.artifacts.find((a) => a.id === id);
    if (!art) return;
    state.activeArtifactId = art.id;
    els.drawerTitle.textContent = art.file_path || art.title;
    els.drawerLang.textContent = art.language || 'text';
    els.savePathInput.value = art.file_path || `sandbox/${art.title}`;
    els.saveFeedback.textContent = art.saved ? `Saved at ${art.file_path}` : '';
    els.saveFeedback.className = 'save-feedback';
    highlightInto(els.drawerCode, art.code, art.language);
    renderDrawerTabs();
  }

  async function openDrawer() {
    if (state.artifacts.length && !state.activeArtifactId) {
      selectArtifact(state.artifacts[0].id);
    }
    if (!els.drawer.open) {
      els.drawer.showModal();
    }
    drawerScroller.scrollTo({ left: 0, behavior: 'instant' });
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    drawerScroller.scrollTo({ left: drawerScroller.scrollWidth, behavior: 'auto' });
    els.btnDrawerOpen.setAttribute('aria-expanded', 'true');
  }

  function closeDrawer() {
    drawerScroller.scrollTo({ left: 0, behavior: 'auto' });
    setTimeout(() => {
      if (els.drawer.open) els.drawer.close();
      els.btnDrawerOpen.setAttribute('aria-expanded', 'false');
    }, 180);
  }

  els.btnDrawerOpen.addEventListener('click', openDrawer);
  els.drawerClose.addEventListener('click', closeDrawer);
  els.drawer.addEventListener('click', (event) => {
    if (!drawerSheet.contains(event.target)) closeDrawer();
  });
  els.drawer.addEventListener('cancel', (event) => {
    if (event.cancelable) {
      event.preventDefault();
      closeDrawer();
    }
  });

  // Save Code to Workspace
  els.btnSaveCode.addEventListener('click', async () => {
    const path = els.savePathInput.value.trim();
    const content = els.drawerCode.textContent || '';
    if (!path || !content) {
      els.saveFeedback.textContent = 'Enter a target file path and ensure code is loaded.';
      els.saveFeedback.className = 'save-feedback err';
      return;
    }
    try {
      const resp = await fetch('/api/code/save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, content }),
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) {
        els.saveFeedback.textContent = `Save failed: ${data.error || 'unknown error'}`;
        els.saveFeedback.className = 'save-feedback err';
      } else {
        els.saveFeedback.textContent = `Saved ${data.bytes} bytes to ${data.path}`;
        els.saveFeedback.className = 'save-feedback';
      }
    } catch (err) {
      els.saveFeedback.textContent = `Save failed: ${err}`;
      els.saveFeedback.className = 'save-feedback err';
    }
  });

  // ---------------------------------------------------------------
  // Copy Button (Modern Web Guidance Invoker Commands + fallback)
  // ---------------------------------------------------------------
  const copyTimers = new WeakMap();
  let lastCopyMessage = '';

  function legacyCopy(text) {
    const previousFocus = document.activeElement;
    const field = Object.assign(document.createElement('textarea'), { value: text });
    field.setAttribute('readonly', '');
    field.style.cssText = 'position:fixed;inset-block-start:0;opacity:0';
    document.body.append(field);
    field.select();
    try {
      return document.execCommand('copy');
    } finally {
      field.remove();
      previousFocus?.focus({ preventScroll: true });
    }
  }

  function reportCopy(button, ok) {
    const tip = button.nextElementSibling;
    clearTimeout(copyTimers.get(button));
    button.removeAttribute('data-copied');
    button.removeAttribute('data-failed');
    let message = ok ? 'Copied' : 'Copy failed';
    if (message === lastCopyMessage) message += '\u00A0';
    lastCopyMessage = message;
    tip.textContent = '';
    void button.offsetWidth;
    button.setAttribute(ok ? 'data-copied' : 'data-failed', '');
    requestAnimationFrame(() => { tip.textContent = message; });
    copyTimers.set(button, setTimeout(() => {
      button.removeAttribute('data-copied');
      button.removeAttribute('data-failed');
      tip.textContent = '';
    }, 2000));
  }

  async function performCopy(button, target) {
    const text = target.matches('input, textarea') ? target.value : target.textContent.trim();
    if (!text) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else if (!legacyCopy(text)) {
        throw new Error('Clipboard unavailable');
      }
      reportCopy(button, true);
    } catch {
      if (legacyCopy(text)) {
        reportCopy(button, true);
      } else {
        reportCopy(button, false);
      }
    }
  }

  if ('CommandEvent' in window) {
    document.addEventListener('command', (event) => {
      if (event.command.startsWith('--copy')) {
        performCopy(event.source, event.target);
      }
    }, true);
  } else {
    document.addEventListener('click', (event) => {
      if (event.defaultPrevented) return;
      const button = event.target.closest('button[command^="--copy"]');
      if (!button) return;
      const target = document.getElementById(button.getAttribute('commandfor'));
      if (target) performCopy(button, target);
    });
  }

  // ---------------------------------------------------------------
  // Confirmation Dialog for Destructive PC Actions
  // ---------------------------------------------------------------
  function openConfirm(item) {
    state.pendingConfirmId = item.id;
    els.confirmDesc.textContent = item.description || 'Confirm this action?';
    if (!els.confirmDialog.open) els.confirmDialog.showModal();
  }

  async function resolveConfirm(approved) {
    const id = state.pendingConfirmId;
    state.pendingConfirmId = null;
    if (els.confirmDialog.open) els.confirmDialog.close();
    if (!id) return;
    try {
      const resp = await fetch('/api/confirm', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm_id: id, approved }),
      });
      const data = await resp.json();
      appendLog({
        level: data.ok ? 'INFO' : 'ERROR',
        source: 'confirm',
        message: data.message || data.error || 'Done',
      });
    } catch (err) {
      appendLog({ level: 'ERROR', source: 'confirm', message: String(err) });
    }
  }

  els.btnConfirmOk.addEventListener('click', () => resolveConfirm(true));
  els.btnConfirmCancel.addEventListener('click', () => resolveConfirm(false));

  // ---------------------------------------------------------------
  // Actions & IME-Safe Composer
  // ---------------------------------------------------------------
  function sendWs(payload) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify(payload));
      return true;
    }
    return false;
  }

  async function sendChat(text) {
    const clean = text.trim();
    if (!clean) return;
    const speak = els.ttsToggle.checked;
    if (!sendWs({ type: 'chat', text: clean, speak })) {
      try {
        await fetch('/api/chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: clean, speak }),
        });
      } catch (err) {
        appendLog({ level: 'ERROR', source: 'ui', message: `Chat send failed: ${err}` });
      }
    }
  }

  els.chatForm.addEventListener('submit', (event) => {
    event.preventDefault();
    const val = els.chatInput.value;
    if (!val.trim()) return;
    els.chatInput.value = '';
    sendChat(val);
  });

  // IME-safe Enter-to-submit (per Modern Web Guidance)
  els.chatInput.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      if (event.isComposing || event.keyCode === 229) return;
      els.chatForm.requestSubmit();
    }
  });

  document.querySelectorAll('.chip[data-prompt]').forEach((btn) => {
    btn.addEventListener('click', () => sendChat(btn.dataset.prompt));
  });

  els.btnTalk.addEventListener('click', () => {
    if (!sendWs({ type: 'talk' })) {
      fetch('/api/talk', { method: 'POST' }).catch((e) => appendLog({ level: 'ERROR', source: 'ui', message: String(e) }));
    }
  });

  els.btnStop.addEventListener('click', () => {
    if (!sendWs({ type: 'stop_speaking' })) {
      fetch('/api/stop-speaking', { method: 'POST' }).catch((e) => appendLog({ level: 'ERROR', source: 'ui', message: String(e) }));
    }
  });

  els.btnBriefing.addEventListener('click', () => sendChat('Give me my tactical flash briefing.'));

  els.btnShutdown.addEventListener('click', () => {
    if (!sendWs({ type: 'shutdown' })) {
      fetch('/api/shutdown', { method: 'POST' }).catch(() => {});
    }
  });

  els.wakeToggle.addEventListener('change', () => {
    const enabled = els.wakeToggle.checked;
    if (!sendWs({ type: 'wake_mode', enabled })) {
      fetch('/api/wake-mode', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled }),
      }).catch((e) => appendLog({ level: 'ERROR', source: 'ui', message: String(e) }));
    }
  });

  els.micSelect.addEventListener('change', async () => {
    const val = els.micSelect.value;
    const device_index = val === '' ? null : Number(val);
    try {
      const resp = await fetch('/api/mics/select', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ device_index }),
      });
      const data = await resp.json();
      if (!data.ok) {
        appendLog({ level: 'ERROR', source: 'mic', message: data.error || 'Failed selecting mic' });
      }
    } catch (err) {
      appendLog({ level: 'ERROR', source: 'mic', message: String(err) });
    }
  });

  // ---------------------------------------------------------------
  // WebSocket Connection
  // ---------------------------------------------------------------
  function handleEvent(ev) {
    switch (ev.type) {
      case 'snapshot':
        setHudState(ev.state, ev.state_detail);
        updateTelemetry(ev.status);
        populateMicrophones(ev.microphones, ev.status?.mic_index);
        els.chatStream.querySelectorAll('.msg').forEach((n) => n.remove());
        (ev.messages || []).forEach(appendMessage);
        els.logList.textContent = '';
        state.warnTotal = 0;
        state.errTotal = 0;
        els.warnCount.textContent = '0 warn';
        els.errCount.textContent = '0 err';
        (ev.logs || []).forEach(appendLog);
        state.artifacts = [];
        (ev.code_artifacts || []).forEach(addArtifact);
        if (ev.pending_confirmations && ev.pending_confirmations.length) {
          openConfirm(ev.pending_confirmations[0]);
        }
        break;
      case 'state':
        setHudState(ev.state, ev.detail);
        break;
      case 'transcript':
        els.transcript.textContent = `${ev.text}${ev.language ? `  [${ev.language}]` : ''}`;
        break;
      case 'message':
        appendMessage(ev.message);
        break;
      case 'code': {
        const art = addArtifact(ev.artifact);
        selectArtifact(art.id);
        break;
      }
      case 'log':
        appendLog(ev);
        break;
      case 'telemetry':
        updateTelemetry(ev.status);
        break;
      case 'wake_mode':
        els.wakeToggle.checked = Boolean(ev.enabled);
        break;
      case 'confirm_request':
        openConfirm(ev.confirmation);
        break;
      case 'shutdown':
        setHudState('idle', 'Offline — you may close this window.');
        appendLog({ level: 'INFO', source: 'core', message: ev.message || 'Shutting down.' });
        break;
      default:
        break;
    }
  }

  function connectWs() {
    clearTimeout(state.reconnectTimer);
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${proto}//${location.host}/ws`);
    state.ws = ws;

    ws.addEventListener('open', () => {
      els.errorBanner.hidden = true;
    });
    ws.addEventListener('message', (msg) => {
      try {
        handleEvent(JSON.parse(msg.data));
      } catch (err) {
        appendLog({ level: 'ERROR', source: 'ws', message: `Parse error: ${err}` });
      }
    });
    ws.addEventListener('close', () => {
      setHudState('error', 'Disconnected from backend. Reconnecting...');
      state.reconnectTimer = setTimeout(connectWs, 2500);
    });
    ws.addEventListener('error', () => {
      appendLog({ level: 'ERROR', source: 'ws', message: 'WebSocket connection error.' });
    });
  }

  connectWs();
})();
