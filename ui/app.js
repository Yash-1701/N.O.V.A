
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);

  const els = {
    body: document.body,
    orb: $('nova-orb'),
    orbBars: Array.from(document.querySelectorAll('.eq-bars span')),
    stateLabel: $('state-label'),
    stateDetail: $('state-detail'),
    transcript: $('transcript-text'),
    chatStream: $('chat-stream'),
    chatPanel: $('chat-panel'),
    attachPreview: $('attach-preview'),
    activeContextBar: $('active-context-bar'),
    activeContextLabel: $('active-context-label'),
    btnClearContext: $('btn-clear-context'),
    btnAttach: $('btn-attach'),
    fileInput: $('file-input'),
    emptyState: $('empty-state'),
    chatForm: $('chat-form'),
    chatInput: $('chat-input'),
    btnTalk: $('btn-talk'),
    btnStop: $('btn-stop'),
    btnShutdown: $('btn-shutdown'),
    btnBriefing: $('btn-briefing'),
    btnWatchScreen: $('btn-watch-screen'),
    watchCount: $('watch-count'),
    btnMiniWatch: $('btn-mini-watch'),
    btnMiniMode: $('btn-mini-mode'),
    btnMiniExpand: $('btn-mini-expand'),
    btnMiniClose: $('btn-mini-close'),
    orbStage: document.querySelector('.orb-stage'),
    btnDrawerOpen: $('btn-drawer-open'),
    micAutoLabel: $('mic-auto-label'),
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
    pendingAttachments: [],
    activeUploads: [],
    miniMode: false,
    watchActive: false,
    watchFindings: 0,
    reconnectTimer: null,
  };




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
    if (safe === 'idle' || safe === 'error') {
      resetOrbBars();
    }
  }

  const ORB_REST_SCALE = 0.3;
  const ORB_BAR_MULTIPLIERS = [0.65, 0.9, 1.25, 0.9, 0.65];
  const orbAudio = {
    target: 0,
    displayed: 0,
    lastPacketTs: 0,
    phase: 0,
    rafId: 0,
  };

  function applyOrbBars(level) {
    if (!els.orbBars.length) return;
    if (level < 0.015) {
      els.orbBars.forEach((bar) => {
        bar.style.transform = `scaleY(${ORB_REST_SCALE})`;
      });
      return;
    }
    orbAudio.phase += 0.32;
    els.orbBars.forEach((bar, idx) => {
      const mult = ORB_BAR_MULTIPLIERS[idx] ?? 0.9;
      const wave = 0.8 + 0.2 * Math.sin(orbAudio.phase + idx * 0.95);
      const sy = Math.min(1.0, Math.max(ORB_REST_SCALE, ORB_REST_SCALE + (1.0 - ORB_REST_SCALE) * level * mult * wave));
      bar.style.transform = `scaleY(${sy.toFixed(3)})`;
    });
  }

  function stepOrbBars() {
    const now = performance.now();
    if (now - orbAudio.lastPacketTs > 250) {
      orbAudio.target = 0;
    }
    orbAudio.displayed += (orbAudio.target - orbAudio.displayed) * 0.45;
    if (orbAudio.target === 0 && orbAudio.displayed < 0.015) {
      orbAudio.displayed = 0;
      orbAudio.rafId = 0;
      applyOrbBars(0);
      return;
    }
    applyOrbBars(orbAudio.displayed);
    orbAudio.rafId = requestAnimationFrame(stepOrbBars);
  }

  function pushAudioLevel(level) {
    const clamped = Math.max(0, Math.min(1, Number(level) || 0));
    orbAudio.target = clamped;
    orbAudio.lastPacketTs = performance.now();
    if (!orbAudio.rafId) {
      orbAudio.rafId = requestAnimationFrame(stepOrbBars);
    }
  }

  function resetOrbBars() {
    orbAudio.target = 0;
    orbAudio.displayed = 0;
    orbAudio.lastPacketTs = 0;
    if (orbAudio.rafId) {
      cancelAnimationFrame(orbAudio.rafId);
      orbAudio.rafId = 0;
    }
    applyOrbBars(0);
  }

  function showErrorBanner(text) {
    const clean = String(text || '').trim();
    if (!clean) {
      els.errorBannerText.textContent = '';
      els.errorBanner.hidden = true;
      return;
    }
    els.errorBannerText.textContent = clean;
    els.errorBanner.hidden = false;
  }

  els.btnDismissError.addEventListener('click', () => {
    els.errorBannerText.textContent = '';
    els.errorBanner.hidden = true;
  });




  function appendLog(entry) {
    const level = (entry.level || 'INFO').toUpperCase();
    if (level === 'WARNING') {
      state.warnTotal += 1;
      els.warnCount.textContent = `${state.warnTotal} warn`;
    } else if (level === 'ERROR' || level === 'CRITICAL') {
      state.errTotal += 1;
      els.errCount.textContent = `${state.errTotal} err`;
      const msg = String(entry.message || '').trim();
      if (msg) {
        showErrorBanner(`[${entry.source || 'system'}] ${msg}`);
      }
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
    if (els.micAutoLabel && status.active_mic_name) {
      els.micAutoLabel.textContent = `Mic: ${status.active_mic_name} (Auto)`;
    }
  }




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




  function appendInlineFormatted(parent, text) {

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
    let text = String(rawText || '');
    let sourcesBlock = '';
    const srcMatch = text.match(/\n?###\s+Sources\s*\n([\s\S]*?)(?=\n\*Freshness note:|\n###\s+|$)/i);
    if (srcMatch) {
      sourcesBlock = srcMatch[1].trim();
      text = text.replace(srcMatch[0], '\n');
    }

    const fenceRegex = /```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g;
    let last = 0;
    let match;
    while ((match = fenceRegex.exec(text)) !== null) {
      if (match.index > last) {
        renderProseAndTables(container, text.slice(last, match.index));
      }
      const lang = (match[1] || 'text').toLowerCase();
      const code = match[2].replace(/\s+$/, '');
      const extMap = {
        python: 'py', py: 'py', java: 'java', cpp: 'cpp', 'c++': 'cpp', c: 'c',
        csharp: 'cs', 'c#': 'cs', kotlin: 'kt', javascript: 'js', js: 'js',
        typescript: 'ts', ts: 'ts', html: 'html', css: 'css', sql: 'sql',
        json: 'json', bash: 'sh', sh: 'sh', powershell: 'ps1', go: 'go', rust: 'rs',
      };
      const sugExt = extMap[lang] || (lang.replace(/[^a-z0-9]/g, '') || 'txt');
      const card = document.createElement('div');
      card.className = 'msg-code-card';
      const head = document.createElement('div');
      head.className = 'msg-code-head';
      const label = document.createElement('span');
      label.className = 'msg-code-lang';
      label.textContent = lang.toUpperCase();

      const actions = document.createElement('div');
      actions.className = 'msg-code-actions';

      const copyBtn = document.createElement('button');
      copyBtn.type = 'button';
      copyBtn.className = 'btn btn-ghost btn-sm';
      copyBtn.textContent = 'Copy';
      copyBtn.addEventListener('click', async () => {
        let ok = false;
        try {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(code);
            ok = true;
          } else {
            ok = legacyCopy(code);
          }
        } catch {
          ok = legacyCopy(code);
        }
        copyBtn.textContent = ok ? 'Copied!' : 'Copy failed';
        setTimeout(() => { copyBtn.textContent = 'Copy'; }, 2000);
      });

      const saveBtn = document.createElement('button');
      saveBtn.type = 'button';
      saveBtn.className = 'btn btn-ghost btn-sm';
      saveBtn.textContent = 'Save';
      saveBtn.addEventListener('click', async () => {
        const defaultName = `generated_code/snippet_${Date.now()}.${sugExt}`;
        try {
          const resp = await fetch('/api/code/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ path: defaultName, content: code }),
          });
          const data = await resp.json();
          if (resp.ok && data.ok) {
            saveBtn.textContent = 'Saved!';
            appendLog({ level: 'INFO', source: 'code', message: `Saved snippet to ${data.path}` });
          } else {
            saveBtn.textContent = 'Failed';
            appendLog({ level: 'ERROR', source: 'code', message: `Save failed: ${data.error || 'unknown'}` });
          }
        } catch (err) {
          saveBtn.textContent = 'Failed';
          appendLog({ level: 'ERROR', source: 'code', message: String(err) });
        }
        setTimeout(() => { saveBtn.textContent = 'Save'; }, 2200);
      });

      const saveAsBtn = document.createElement('button');
      saveAsBtn.type = 'button';
      saveAsBtn.className = 'btn btn-ghost btn-sm';
      saveAsBtn.textContent = 'Save As';
      saveAsBtn.title = 'Download snippet to any location';
      saveAsBtn.addEventListener('click', () => {
        const suggested = `nova_fixed.${sugExt}`;
        const blob = new Blob([code], { type: 'text/plain;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = suggested;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      });

      const openBtn = document.createElement('button');
      openBtn.type = 'button';
      openBtn.className = 'btn btn-ghost btn-sm';
      openBtn.textContent = 'Drawer';
      openBtn.addEventListener('click', () => {
        const art = addArtifact({
          id: `local_${Date.now()}_${Math.random().toString(16).slice(2, 6)}`,
          title: `snippet.${sugExt}`,
          language: lang,
          code,
          file_path: '',
          saved: false,
        });
        selectArtifact(art.id);
        openDrawer();
      });

      actions.append(copyBtn, saveBtn, saveAsBtn, openBtn);
      head.append(label, actions);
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
    if (sourcesBlock) {
      const lines = sourcesBlock.split('\n').filter((l) => l.trim());
      if (lines.length) {
        const det = document.createElement('details');
        det.className = 'sources-details';
        const sum = document.createElement('summary');
        sum.textContent = `Sources (${lines.length})`;
        det.appendChild(sum);
        renderProseAndTables(det, sourcesBlock);
        container.appendChild(det);
      }
    }
  }

  function renderProseAndTables(container, chunk) {
    const lines = chunk.split('\n');
    let i = 0;
    while (i < lines.length) {
      const line = lines[i].trim();
      if (!line) { i += 1; continue; }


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
        i += 2;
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


      const hMatch = line.match(/^(#{1,3})\s+(.+)$/);
      if (hMatch) {
        const tag = hMatch[1].length === 1 ? 'h3' : 'h4';
        const heading = document.createElement(tag);
        const hText = hMatch[2];
        const hLow = hText.toLowerCase();
        heading.className = 'msg-heading';
        if (hLow.includes('issues found') || hLow.includes('possible problems')) heading.classList.add('msg-heading-issues');
        else if (hLow.includes('corrected output') || hLow.includes('recommended fixes') || hLow.includes('actions taken')) heading.classList.add('msg-heading-corrected');
        else if (hLow.includes('applied file') || hLow.includes('backup path')) heading.classList.add('msg-heading-applied');
        else if (hLow.includes('verification result')) heading.classList.add('msg-heading-verify-pass');
        else if (hLow.includes('root cause')) heading.classList.add('msg-heading-cause');
        else if (hLow.includes('consequences') || hLow.includes('risk check')) heading.classList.add('msg-heading-risk');
        appendInlineFormatted(heading, hText);
        container.appendChild(heading);
        i += 1;
        continue;
      }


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

    const body = document.createElement('div');
    body.className = 'msg-body';
    renderRichText(body, msg.text);
    card.append(meta, body);

    const attList = msg.attachments || [];
    if (attList.length) {
      const attWrap = document.createElement('div');
      attWrap.className = 'msg-attachments';
      attList.forEach((a) => {
        if (a.is_image && a.url) {
          const link = document.createElement('a');
          link.href = a.url;
          link.target = '_blank';
          link.rel = 'noopener';
          link.title = a.filename || 'image';
          const img = document.createElement('img');
          img.src = a.url;
          img.alt = a.filename || 'attached image';
          img.className = 'msg-thumb';
          link.appendChild(img);
          attWrap.appendChild(link);
        } else {
          const pill = document.createElement('a');
          pill.className = 'msg-att-pill';
          pill.href = a.url || '#';
          pill.target = '_blank';
          pill.rel = 'noopener';
          pill.textContent = `${fileTypeBadge(a.filename)} ${a.filename || 'file'}`;
          attWrap.appendChild(pill);
        }
      });
      card.appendChild(attWrap);
    }

    const toolList = msg.actions || msg.tools || [];
    if (toolList.length) {
      const row = document.createElement('div');
      row.className = 'tool-row';
      toolList.forEach((t) => {
        const chip = document.createElement('span');
        const tName = String(t.name || '');
        if (tName === '[LOCAL]') {
          chip.className = 'tool-chip badge-local';
          chip.textContent = '[LOCAL]';
        } else if (tName === '[LOCAL -> GEMINI]') {
          chip.className = 'tool-chip badge-hybrid';
          chip.textContent = '[LOCAL -> GEMINI]';
        } else if (tName === '[LOCAL ONLY - NO API]') {
          chip.className = 'tool-chip badge-local-only';
          chip.textContent = '[LOCAL ONLY - NO API]';
        } else {
          chip.className = `tool-chip ${t.status || ''}`;
          chip.textContent = `${tName}: ${t.status}`;
        }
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




  function fileTypeBadge(filename) {
    const ext = String(filename || '').split('.').pop().toLowerCase();
    if (ext === 'pdf') return '[PDF]';
    if (ext === 'docx' || ext === 'doc') return '[DOC]';
    if (['png', 'jpg', 'jpeg', 'webp'].includes(ext)) return '[IMG]';
    if (ext === 'csv') return '[CSV]';
    if (ext === 'txt') return '[TXT]';
    return '[FILE]';
  }

  function renderActiveContext(list) {
    state.activeUploads = Array.isArray(list) ? list : [];
    if (!els.activeContextBar || !els.activeContextLabel) return;
    if (!state.activeUploads.length) {
      els.activeContextLabel.textContent = '';
      els.activeContextBar.hidden = true;
      return;
    }
    const names = state.activeUploads.map((u) => `${fileTypeBadge(u.filename)} ${u.filename}`).join(', ');
    els.activeContextLabel.textContent = `Active context: ${names}`;
    els.activeContextBar.hidden = false;
  }

  if (els.btnClearContext) {
    els.btnClearContext.addEventListener('click', () => {
      fetch('/api/uploads/clear-context', { method: 'POST' })
        .then(() => renderActiveContext([]))
        .catch((err) => appendLog({ level: 'ERROR', source: 'upload', message: String(err) }));
    });
  }

  function renderPendingAttachments() {
    els.attachPreview.textContent = '';
    if (!state.pendingAttachments.length) {
      els.attachPreview.hidden = true;
      return;
    }
    els.attachPreview.hidden = false;
    state.pendingAttachments.forEach((att) => {
      const chip = document.createElement('span');
      chip.className = 'attach-chip';
      const label = document.createElement('span');
      label.className = 'attach-chip-name';
      label.textContent = `${fileTypeBadge(att.filename)} ${att.filename}`;
      label.title = att.filename;
      const rm = document.createElement('button');
      rm.type = 'button';
      rm.className = 'attach-chip-rm';
      rm.setAttribute('aria-label', `Remove ${att.filename}`);
      rm.textContent = '×';
      rm.addEventListener('click', () => {
        state.pendingAttachments = state.pendingAttachments.filter((x) => x.id !== att.id);
        renderPendingAttachments();
      });
      chip.append(label, rm);
      els.attachPreview.appendChild(chip);
    });
  }

  async function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    const fd = new FormData();
    files.forEach((f) => fd.append('files', f));
    try {
      const resp = await fetch('/api/upload', { method: 'POST', body: fd });
      const data = await resp.json();
      if (!data.ok) {
        const errText = data.error || (data.errors || []).join('; ') || 'Upload failed.';
        appendLog({ level: 'ERROR', source: 'upload', message: errText });
        return;
      }
      if (data.errors && data.errors.length) {
        data.errors.forEach((e) => appendLog({ level: 'WARNING', source: 'upload', message: e }));
      }
      (data.attachments || []).forEach((att) => {
        if (!state.pendingAttachments.some((x) => x.id === att.id)) {
          state.pendingAttachments.push(att);
        }
      });
      renderPendingAttachments();
    } catch (err) {
      appendLog({ level: 'ERROR', source: 'upload', message: `Upload request failed: ${err}` });
    }
  }

  if (els.btnAttach && els.fileInput) {
    els.btnAttach.addEventListener('click', () => els.fileInput.click());
    els.fileInput.addEventListener('change', () => {
      if (els.fileInput.files && els.fileInput.files.length) {
        uploadFiles(els.fileInput.files);
      }
      els.fileInput.value = '';
    });
  }

  if (els.chatPanel) {
    let dragDepth = 0;
    els.chatPanel.addEventListener('dragenter', (ev) => {
      ev.preventDefault();
      dragDepth += 1;
      els.chatPanel.classList.add('drag-over');
    });
    els.chatPanel.addEventListener('dragover', (ev) => {
      ev.preventDefault();
    });
    els.chatPanel.addEventListener('dragleave', () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) {
        els.chatPanel.classList.remove('drag-over');
      }
    });
    els.chatPanel.addEventListener('drop', (ev) => {
      ev.preventDefault();
      dragDepth = 0;
      els.chatPanel.classList.remove('drag-over');
      if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files.length) {
        uploadFiles(ev.dataTransfer.files);
      }
    });
  }

  function sendWs(payload) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify(payload));
      return true;
    }
    return false;
  }

  async function sendChat(text, attIdsOverride) {
    const attIds = Array.isArray(attIdsOverride) ? attIdsOverride : [];
    const clean = text.trim() || (attIds.length ? 'Summarize and describe the attached file(s).' : '');
    if (!clean) return;
    const speak = els.ttsToggle.checked;
    if (!sendWs({ type: 'chat', text: clean, speak, attachments: attIds })) {
      try {
        await fetch('/api/chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: clean, speak, attachments: attIds }),
        });
      } catch (err) {
        appendLog({ level: 'ERROR', source: 'ui', message: `Chat send failed: ${err}` });
      }
    }
  }

  els.chatForm.addEventListener('submit', (event) => {
    event.preventDefault();
    const val = els.chatInput.value;
    const attIds = state.pendingAttachments.map((a) => a.id);
    if (!val.trim() && !attIds.length) return;
    els.chatInput.value = '';
    state.pendingAttachments = [];
    renderPendingAttachments();
    sendChat(val, attIds);
  });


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

  function applyWatchStatus(st) {
    if (!st) return;
    state.watchActive = Boolean(st.active);
    state.watchFindings = Number(st.findings_count || 0);
    if (els.btnWatchScreen) {
      els.btnWatchScreen.classList.toggle('active', state.watchActive);
      els.btnWatchScreen.setAttribute('aria-pressed', state.watchActive ? 'true' : 'false');
    }
    if (els.watchCount) {
      els.watchCount.textContent = String(state.watchFindings);
    }
    if (els.btnMiniWatch) {
      els.btnMiniWatch.classList.toggle('active', state.watchActive);
      els.btnMiniWatch.textContent = String(state.watchFindings);
      els.btnMiniWatch.title = state.watchActive
        ? `Watching (${st.frame_count || 0} frames, ${state.watchFindings} findings) — click to stop`
        : 'Click to start Watch Screen';
    }
  }

  function toggleWatchScreen() {
    const next = !state.watchActive;
    if (!sendWs({ type: 'watch_toggle', enabled: next })) {
      fetch('/api/watch/toggle', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: next }),
      })
        .then((r) => r.json())
        .then(applyWatchStatus)
        .catch((e) => appendLog({ level: 'ERROR', source: 'watch', message: String(e) }));
    }
  }

  if (els.btnWatchScreen) {
    els.btnWatchScreen.addEventListener('click', toggleWatchScreen);
  }
  if (els.btnMiniWatch) {
    els.btnMiniWatch.addEventListener('click', (ev) => {
      ev.stopPropagation();
      toggleWatchScreen();
    });
  }

  function applyMiniMode(enabled) {
    state.miniMode = Boolean(enabled);
    els.body.classList.toggle('mini-mode', state.miniMode);
  }

  function requestMiniMode(enabled) {
    applyMiniMode(enabled);
    if (!sendWs({ type: 'mini_mode', enabled: Boolean(enabled) })) {
      fetch('/api/window/mini-mode', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: Boolean(enabled) }),
      }).catch((e) => appendLog({ level: 'ERROR', source: 'ui', message: String(e) }));
    }
  }

  if (els.btnMiniMode) {
    els.btnMiniMode.addEventListener('click', () => requestMiniMode(!state.miniMode));
  }
  if (els.btnMiniExpand) {
    els.btnMiniExpand.addEventListener('click', (ev) => {
      ev.stopPropagation();
      requestMiniMode(false);
    });
  }
  if (els.btnMiniClose) {
    els.btnMiniClose.addEventListener('click', (ev) => {
      ev.stopPropagation();
      if (!sendWs({ type: 'shutdown' })) {
        fetch('/api/shutdown', { method: 'POST' }).catch(() => {});
      }
    });
  }

  if (els.orbStage) {
    let dragging = false;
    let lastX = 0;
    let lastY = 0;
    els.orbStage.addEventListener('pointerdown', (ev) => {
      if (!state.miniMode) return;
      if (ev.target.closest('.mini-btn')) return;
      dragging = true;
      lastX = ev.screenX;
      lastY = ev.screenY;
      els.orbStage.setPointerCapture(ev.pointerId);
    });
    els.orbStage.addEventListener('pointermove', (ev) => {
      if (!dragging || !state.miniMode) return;
      const dx = Math.round(ev.screenX - lastX);
      const dy = Math.round(ev.screenY - lastY);
      if (dx === 0 && dy === 0) return;
      lastX = ev.screenX;
      lastY = ev.screenY;
      sendWs({ type: 'move_window', dx, dy });
    });
    const endDrag = () => { dragging = false; };
    els.orbStage.addEventListener('pointerup', endDrag);
    els.orbStage.addEventListener('pointercancel', endDrag);
    els.orbStage.addEventListener('dblclick', (ev) => {
      if (!state.miniMode) return;
      if (ev.target.closest('.mini-btn')) return;
      requestMiniMode(false);
    });
  }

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




  function appendDeviceStatusCard(ev) {
    const results = Array.isArray(ev && ev.results) ? ev.results : [];
    if (!results.length) return;
    if (els.emptyState) els.emptyState.hidden = true;

    const card = document.createElement('div');
    card.className = 'device-status-card';

    const head = document.createElement('div');
    head.className = 'deliverable-head';
    const title = document.createElement('span');
    title.className = 'deliverable-plat';
    const qPart = ev.query ? ` • "${ev.query}"` : '';
    title.textContent = `CROSS-DEVICE • ${String(ev.app || 'APP').toUpperCase()}${qPart}`;
    const tgtBadge = document.createElement('span');
    tgtBadge.className = 'badge';
    tgtBadge.textContent = String(ev.target || '').toUpperCase();
    head.append(title, tgtBadge);

    const grid = document.createElement('div');
    grid.className = 'device-status-grid';
    results.forEach((r) => {
      const tile = document.createElement('div');
      tile.className = `device-tile ${r.ok ? 'is-ok' : 'is-err'}`;
      const top = document.createElement('div');
      top.className = 'device-tile-head';
      const dev = document.createElement('strong');
      dev.textContent = String(r.device || 'DEVICE').toUpperCase();
      const st = document.createElement('span');
      st.className = 'badge';
      st.textContent = r.ok ? 'OK' : 'FAILED';
      top.append(dev, st);

      const msg = document.createElement('div');
      msg.className = 'device-tile-msg';
      msg.textContent = r.message || r.error || '';
      tile.append(top, msg);
      if (r.fallback_reason) {
        const note = document.createElement('div');
        note.className = 'device-tile-note';
        note.textContent = r.fallback_reason;
        tile.append(note);
      }
      grid.append(tile);
    });

    card.append(head, grid);
    els.chatStream.appendChild(card);
    els.chatStream.scrollTop = els.chatStream.scrollHeight;
  }

  function appendMailCards(ev) {
    const msgs = Array.isArray(ev && ev.messages) ? ev.messages : [];
    if (!msgs.length) return;
    if (els.emptyState) els.emptyState.hidden = true;
    const provLabel = String(ev.provider || 'MAIL').toUpperCase();
    const wrap = document.createElement('div');
    wrap.className = 'mail-cards-wrap';

    msgs.slice(0, 8).forEach((m) => {
      const card = document.createElement('div');
      card.className = `mail-card${m.important ? ' is-important' : ''}`;

      const head = document.createElement('div');
      head.className = 'mail-card-head';
      const sender = document.createElement('span');
      sender.className = 'mail-sender';
      sender.textContent = m.sender || m.sender_email || 'Unknown Sender';
      const badge = document.createElement('span');
      badge.className = `badge ${m.important ? 'mail-badge-imp' : ''}`;
      badge.textContent = m.important ? `${provLabel} • IMPORTANT` : `${provLabel} • UNREAD`;
      head.append(sender, badge);

      const subj = document.createElement('div');
      subj.className = 'mail-subject';
      subj.textContent = m.subject || '(No Subject)';

      card.append(head, subj);
      if (m.snippet) {
        const snip = document.createElement('div');
        snip.className = 'mail-snippet';
        snip.textContent = m.snippet.slice(0, 140);
        card.append(snip);
      }

      const actions = document.createElement('div');
      actions.className = 'deliverable-actions';
      const openBtn = document.createElement('button');
      openBtn.type = 'button';
      openBtn.className = 'btn btn-primary btn-sm';
      openBtn.textContent = 'Open in Browser';
      openBtn.addEventListener('click', () => {
        fetch('/api/mail/open', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ provider: m.provider || ev.provider || 'gmail', url: m.url || null }),
        }).catch((e) => appendLog({ level: 'ERROR', source: 'mail', message: String(e) }));
      });
      const replyBtn = document.createElement('button');
      replyBtn.type = 'button';
      replyBtn.className = 'btn btn-ghost btn-sm';
      replyBtn.textContent = 'Draft Reply';
      replyBtn.addEventListener('click', () => {
        if (els.chatInput) {
          els.chatInput.value = `reply to ${m.sender_email || m.sender} saying `;
          els.chatInput.focus();
        }
      });
      actions.append(openBtn, replyBtn);
      card.append(actions);
      wrap.append(card);
    });

    els.chatStream.appendChild(wrap);
    els.chatStream.scrollTop = els.chatStream.scrollHeight;
  }

  function appendDeliverableCard(d) {
    if (!d || !d.file_path) return;
    if (els.emptyState) els.emptyState.hidden = true;
    const card = document.createElement('div');
    card.className = 'deliverable-card';

    const head = document.createElement('div');
    head.className = 'deliverable-head';
    const plat = document.createElement('span');
    plat.className = 'deliverable-plat';
    const pipeTag = d.pipeline_tag ? `  ${d.pipeline_tag}` : '';
    plat.textContent = `APP • ${String(d.platform_label || d.platform_key || 'FILE').toUpperCase()}${pipeTag}`;
    const fname = document.createElement('span');
    fname.className = 'badge';
    fname.textContent = d.filename || '';
    head.append(plat, fname);

    if (d.stats_label) {
      const statsEl = document.createElement('div');
      statsEl.className = 'deliverable-stats';
      statsEl.textContent = d.stats_label;
      card.append(head, statsEl);
    } else {
      card.append(head);
    }

    const displayPath = d.project_dir || d.file_path;
    const pathEl = document.createElement('div');
    pathEl.className = 'deliverable-path';
    pathEl.textContent = displayPath;

    const actions = document.createElement('div');
    actions.className = 'deliverable-actions';

    const openFileBtn = document.createElement('button');
    openFileBtn.type = 'button';
    openFileBtn.className = 'btn btn-primary btn-sm';
    openFileBtn.textContent = 'Open File';
    openFileBtn.addEventListener('click', () => {
      fetch('/api/deliverable/open-file', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: d.file_path }),
      }).catch((e) => appendLog({ level: 'ERROR', source: 'deliverable', message: String(e) }));
    });

    const openFolderBtn = document.createElement('button');
    openFolderBtn.type = 'button';
    openFolderBtn.className = 'btn btn-ghost btn-sm';
    openFolderBtn.textContent = 'Open Folder';
    openFolderBtn.addEventListener('click', () => {
      fetch('/api/deliverable/open-folder', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: displayPath }),
      }).catch((e) => appendLog({ level: 'ERROR', source: 'deliverable', message: String(e) }));
    });

    const copySumBtn = document.createElement('button');
    copySumBtn.type = 'button';
    copySumBtn.className = 'btn btn-ghost btn-sm';
    copySumBtn.textContent = 'Copy Summary';
    copySumBtn.addEventListener('click', async () => {
      const statsPart = d.stats_label ? ` (${d.stats_label})` : '';
      const txt = `${d.platform_label || ''}${statsPart}: ${displayPath}\n${d.summary || ''}`.trim();
      let ok = false;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(txt);
          ok = true;
        } else {
          ok = legacyCopy(txt);
        }
      } catch {
        ok = legacyCopy(txt);
      }
      copySumBtn.textContent = ok ? 'Copied!' : 'Failed';
      setTimeout(() => { copySumBtn.textContent = 'Copy Summary'; }, 2000);
    });

    actions.append(openFileBtn, openFolderBtn, copySumBtn);
    card.append(head, pathEl, actions);
    els.chatStream.appendChild(card);
    els.chatStream.scrollTop = els.chatStream.scrollHeight;
  }

  let _meetActive = false;
  let _meetClickThrough = false;

  function applyMeetStatus(info) {
    if (!info) return;
    _meetActive = Boolean(info.active);
    if (typeof info.clickthrough !== 'undefined') _meetClickThrough = Boolean(info.clickthrough);
    const btnMeet = document.getElementById('btn-meet-mode');
    const btnMiniMeet = document.getElementById('btn-mini-meet');
    const pillMeet = document.getElementById('pill-meet');
    const panel = document.getElementById('meet-panel');
    const list = document.getElementById('meet-answers-list');
    const ov = document.getElementById('meet-overlay');
    const btnCt = document.getElementById('btn-overlay-ct');

    const useWebOverlay = Boolean(info.overlay && info.overlay_native === false);
    document.body.classList.toggle('meet-overlay-on', useWebOverlay);
    if (ov) ov.hidden = !useWebOverlay;
    if (btnCt) {
      btnCt.setAttribute('aria-pressed', _meetClickThrough ? 'true' : 'false');
      btnCt.classList.toggle('is-active', _meetClickThrough);
    }

    if (btnMeet) {
      btnMeet.setAttribute('aria-pressed', _meetActive ? 'true' : 'false');
      btnMeet.classList.toggle('is-active', _meetActive);
    }
    if (btnMiniMeet) btnMiniMeet.classList.toggle('is-active', _meetActive);
    if (pillMeet) pillMeet.hidden = !_meetActive;
    if (panel) panel.hidden = !_meetActive && !(list && list.children.length > 0);
    if (Array.isArray(info.answers) && list) {
      list.textContent = '';
      info.answers.forEach(appendMeetAnswer);
      if (panel) panel.hidden = !_meetActive && !info.answers.length;
    }
  }

  function appendMeetAnswer(ans) {
    if (!ans || !ans.question) return;
    const ovQ = document.getElementById('overlay-q');
    const ovD = document.getElementById('overlay-direct');
    const ovB = document.getElementById('overlay-bullets');
    if (ovQ) ovQ.textContent = `Q: ${ans.question}`;
    if (ovD) ovD.textContent = ans.direct_answer || '';
    if (ovB) {
      ovB.textContent = '';
      (Array.isArray(ans.bullets) ? ans.bullets.slice(0, 3) : []).forEach((b) => {
        const li = document.createElement('li');
        li.textContent = b;
        ovB.appendChild(li);
      });
    }

    const panel = document.getElementById('meet-panel');
    const list = document.getElementById('meet-answers-list');
    if (!list) return;
    if (panel) panel.hidden = false;

    const item = document.createElement('div');
    item.className = 'meet-answer-card';
    const qEl = document.createElement('div');
    qEl.className = 'meet-q';
    qEl.textContent = `Q: ${ans.question}`;
    const dEl = document.createElement('div');
    dEl.className = 'meet-direct';
    dEl.textContent = ans.direct_answer || '';
    item.append(qEl, dEl);

    if (Array.isArray(ans.bullets) && ans.bullets.length) {
      const ul = document.createElement('ul');
      ul.className = 'meet-bullets';
      ans.bullets.slice(0, 3).forEach((b) => {
        const li = document.createElement('li');
        li.textContent = b;
        ul.appendChild(li);
      });
      item.appendChild(ul);
    }
    if (ans.visual_context) {
      const vc = document.createElement('div');
      vc.className = 'meet-ctx';
      vc.textContent = `Screen: ${ans.visual_context}`;
      item.appendChild(vc);
    }
    list.prepend(item);
    while (list.children.length > 15) list.removeChild(list.lastChild);
  }

  function toggleMeetMode() {
    fetch('/api/meet/toggle', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !_meetActive }),
    })
      .then((r) => r.json())
      .then((d) => {
        if (d && typeof d.active !== 'undefined') applyMeetStatus(d);
        if (d && !d.ok && d.error) appendLog({ level: 'ERROR', source: 'meet', message: d.error });
      })
      .catch((e) => appendLog({ level: 'ERROR', source: 'meet', message: String(e) }));
  }

  const btnMeetModeEl = document.getElementById('btn-meet-mode');
  if (btnMeetModeEl) btnMeetModeEl.addEventListener('click', toggleMeetMode);
  const btnMiniMeetEl = document.getElementById('btn-mini-meet');
  if (btnMiniMeetEl) btnMiniMeetEl.addEventListener('click', toggleMeetMode);
  const btnOverlayExitEl = document.getElementById('btn-overlay-exit');
  if (btnOverlayExitEl) btnOverlayExitEl.addEventListener('click', () => { if (_meetActive) toggleMeetMode(); });
  const btnOverlayCtEl = document.getElementById('btn-overlay-ct');
  if (btnOverlayCtEl) {
    btnOverlayCtEl.addEventListener('click', () => {
      fetch('/api/meet/clickthrough', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: !_meetClickThrough }),
      })
        .then((r) => r.json())
        .then((d) => {
          if (d && typeof d.clickthrough !== 'undefined') {
            _meetClickThrough = Boolean(d.clickthrough);
            btnOverlayCtEl.setAttribute('aria-pressed', _meetClickThrough ? 'true' : 'false');
            btnOverlayCtEl.classList.toggle('is-active', _meetClickThrough);
          }
        })
        .catch(() => {});
    });
  }
  const btnMeetClearEl = document.getElementById('btn-meet-clear');
  if (btnMeetClearEl) {
    btnMeetClearEl.addEventListener('click', () => {
      fetch('/api/meet/clear', { method: 'POST' }).catch(() => {});
    });
  }

  function handleEvent(ev) {
    switch (ev.type) {
      case 'snapshot':
        setHudState(ev.state, ev.state_detail);
        updateTelemetry(ev.status);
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
        renderActiveContext(ev.active_uploads || []);
        applyMiniMode(Boolean(ev.mini_mode));
        applyWatchStatus(ev.watch);
        applyMeetStatus(ev.meet);
        break;
      case 'meet_state':
        applyMeetStatus(ev);
        break;
      case 'meet_answer':
        appendMeetAnswer(ev);
        break;
      case 'meet_answers_cleared': {
        const list = document.getElementById('meet-answers-list');
        if (list) list.textContent = '';
        applyMeetStatus({ active: _meetActive, answers: [] });
        break;
      }
      case 'watch_status':
        applyWatchStatus(ev);
        break;
      case 'watch_alert':
        appendLog({ level: 'WARNING', source: 'watch', message: ev.message || 'New issue spotted on screen.' });
        break;
      case 'device_status':
        appendDeviceStatusCard(ev);
        break;
      case 'mail_cards':
        appendMailCards(ev);
        break;
      case 'deliverable':
        appendDeliverableCard(ev);
        break;
      case 'deliverable_progress':
        setHudState('thinking', ev.label || `Writing section ${ev.step || 1}/${ev.total || 1}...`);
        break;
      case 'mini_mode':
        applyMiniMode(Boolean(ev.enabled));
        break;
      case 'active_uploads':
        renderActiveContext(ev.uploads || []);
        break;
      case 'state':
        setHudState(ev.state, ev.detail);
        break;
      case 'transcript':
        els.transcript.textContent = `${ev.text}${ev.language ? `  [${ev.language}]` : ''}`;
        break;
      case 'audio_level':
        pushAudioLevel(ev.level);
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
        resetOrbBars();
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
      els.errorBannerText.textContent = '';
      els.errorBanner.hidden = true;
      sendWs({ type: 'hud_ready', speak: Boolean(els.ttsToggle.checked) });
    });
    ws.addEventListener('message', (msg) => {
      try {
        handleEvent(JSON.parse(msg.data));
      } catch (err) {
        appendLog({ level: 'ERROR', source: 'ws', message: `Parse error: ${err}` });
      }
    });
    ws.addEventListener('close', () => {
      resetOrbBars();
      setHudState('error', 'Disconnected from backend. Reconnecting...');
      state.reconnectTimer = setTimeout(connectWs, 2500);
    });
    ws.addEventListener('error', () => {
      appendLog({ level: 'ERROR', source: 'ws', message: 'WebSocket connection error.' });
    });
  }

  connectWs();
})();
