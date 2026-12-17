(() => {
  'use strict';

  const STORAGE_KEYS = {
    THEME: 'potentia_theme',
    SETTINGS: 'potentia_settings',
    SAVED: 'potentia_saved_cards',
    VOTES: 'potentia_votes',
    PROGRESS: 'potentia_daily_progress',
  };

  const DEFAULT_SETTINGS = {
    doseLimit: 10,
    scriptUrl: '',
    pin: '',
  };

  const state = {
    daily: null,
    cards: [],
    currentIndex: 0,
    completed: false,
    settings: loadJSON(STORAGE_KEYS.SETTINGS, DEFAULT_SETTINGS),
    savedCards: loadJSON(STORAGE_KEYS.SAVED, []),
    votes: loadJSON(STORAGE_KEYS.VOTES, {}),
    activeTab: 'today',
    savedCategory: 'Tutte',
    savedQuery: '',
    selectedDetailCard: null,
  };

  const els = {
    headerDate: document.getElementById('header-date'),
    btnTheme: document.getElementById('btn-theme'),
    themeIcon: document.getElementById('theme-icon'),
    metaThemeColor: document.getElementById('meta-theme-color'),
    btnSettings: document.getElementById('btn-settings'),

    viewToday: document.getElementById('view-today'),
    viewSaved: document.getElementById('view-saved'),
    navTabToday: document.getElementById('nav-tab-today'),
    navTabSaved: document.getElementById('nav-tab-saved'),
    savedCountBadge: document.getElementById('saved-count-badge'),

    doseProgressBar: document.getElementById('dose-progress-bar'),
    doseCounter: document.getElementById('dose-counter'),
    progressFill: document.getElementById('progress-fill'),
    cardWildcard: document.getElementById('card-wildcard'),
    cardCategory: document.getElementById('card-category'),
    cardTime: document.getElementById('card-time'),

    todayStatus: document.getElementById('today-status'),
    cardStage: document.getElementById('card-stage'),
    cardMedia: document.getElementById('card-media'),
    cardTitle: document.getElementById('card-title'),
    cardCore: document.getElementById('card-core'),
    cardPotentia: document.getElementById('card-potentia'),
    cardSourceLink: document.getElementById('card-source-link'),
    cardSourceText: document.getElementById('card-source-text'),
    btnGeminiDeep: document.getElementById('btn-gemini-deep'),

    btnSave: document.getElementById('btn-save'),
    btnUp: document.getElementById('btn-up'),
    btnDown: document.getElementById('btn-down'),

    cardNav: document.getElementById('card-nav'),
    btnPrev: document.getElementById('btn-prev'),
    btnNext: document.getElementById('btn-next'),

    completionScreen: document.getElementById('completion-screen'),
    completionSub: document.getElementById('completion-sub'),
    todaySavedSummary: document.getElementById('today-saved-summary'),
    todaySavedList: document.getElementById('today-saved-list'),
    btnReviewDose: document.getElementById('btn-review-dose'),

    savedSearch: document.getElementById('saved-search'),
    btnSyncSaved: document.getElementById('btn-sync-saved'),
    savedCategories: document.getElementById('saved-categories'),
    savedMetaLine: document.getElementById('saved-meta-line'),
    savedEmpty: document.getElementById('saved-empty'),
    savedGrid: document.getElementById('saved-grid'),

    detailModal: document.getElementById('detail-modal'),
    btnCloseDetail: document.getElementById('btn-close-detail'),
    detailCategory: document.getElementById('detail-category'),
    detailMedia: document.getElementById('detail-media'),
    detailTitle: document.getElementById('detail-title'),
    detailMeta: document.getElementById('detail-meta'),
    detailCore: document.getElementById('detail-core'),
    detailPotentia: document.getElementById('detail-potentia'),
    detailSourceLink: document.getElementById('detail-source-link'),
    detailSourceText: document.getElementById('detail-source-text'),
    btnDetailGemini: document.getElementById('btn-detail-gemini'),
    btnRemoveLocalSaved: document.getElementById('btn-remove-local-saved'),

    settingsModal: document.getElementById('settings-modal'),
    btnCloseSettings: document.getElementById('btn-close-settings'),
    settingsForm: document.getElementById('settings-form'),
    inputScriptUrl: document.getElementById('input-script-url'),
    inputPin: document.getElementById('input-pin'),
    settingsStatus: document.getElementById('settings-status'),
    btnTestSync: document.getElementById('btn-test-sync'),
    dosePills: Array.from(document.querySelectorAll('.dose-pill')),

    toast: document.getElementById('toast'),
  };

  function loadJSON(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch {
      return fallback;
    }
  }

  function saveJSON(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      // ignore quota errors
    }
  }

  let toastTimer = null;
  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.classList.remove('hidden');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => els.toast.classList.add('hidden'), 2600);
  }

  function applyTheme(theme) {
    const t = theme === 'dark' ? 'dark' : 'light';
    document.documentElement.setAttribute('data-theme', t);
    els.themeIcon.textContent = t === 'dark' ? '☀' : '☾';
    els.metaThemeColor.setAttribute('content', t === 'dark' ? '#141413' : '#F7F4EE');
    saveJSON(STORAGE_KEYS.THEME, t);
  }

  function initTheme() {
    const saved = loadJSON(STORAGE_KEYS.THEME, null);
    if (saved) {
      applyTheme(saved);
    } else {
      const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
      applyTheme(prefersDark ? 'dark' : 'light');
    }
  }

  function formatItalianDate(dateStr) {
    if (!dateStr) return 'Oggi';
    const dt = new Date(`${dateStr}T12:00:00`);
    if (Number.isNaN(dt.getTime())) return dateStr;
    return dt.toLocaleDateString('it-IT', {
      weekday: 'short',
      day: 'numeric',
      month: 'short',
    });
  }

  function buildFallbackSvg(title, category) {
    const esc = (s) =>
      String(s || '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
    const words = String(title || '').split(/\s+/);
    const l1 = esc(words.slice(0, 4).join(' '));
    const l2 = esc(words.slice(4, 9).join(' '));
    return `
      <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 220" role="img" aria-label="Schema concettuale">
        <rect width="420" height="220" fill="#EFE9DC"/>
        <rect x="24" y="24" width="164" height="30" rx="15" fill="#E2DACB"/>
        <text x="106" y="43" text-anchor="middle" font-family="sans-serif" font-size="11.5" font-weight="600" fill="#4B504A">${esc(category || 'Potentia')}</text>
        <rect x="24" y="74" width="372" height="82" rx="12" fill="#FFFDF9" stroke="#D7CEBE" stroke-width="1.5"/>
        <text x="40" y="108" font-family="Georgia, serif" font-size="16" font-weight="600" fill="#1D211E">${l1}</text>
        <text x="40" y="132" font-family="Georgia, serif" font-size="15" fill="#4B504A">${l2}</text>
        <text x="24" y="186" font-family="sans-serif" font-size="11" font-weight="700" fill="#B85335">POTENZA &amp; POSSIBILITÀ</text>
      </svg>
    `;
  }

  function renderVisualInto(container, card) {
    container.innerHTML = '';
    if (card.image_url) {
      const img = document.createElement('img');
      img.src = card.image_url;
      img.alt = card.title || 'Immagine spunto';
      img.loading = 'eager';
      img.referrerPolicy = 'no-referrer';
      img.onerror = () => {
        container.innerHTML = card.svg_diagram || buildFallbackSvg(card.title, card.category);
      };
      container.appendChild(img);
    } else if (card.svg_diagram) {
      container.innerHTML = card.svg_diagram;
    } else {
      container.innerHTML = buildFallbackSvg(card.title, card.category);
    }
  }

  function renderCoreText(container, text) {
    container.innerHTML = '';
    const blocks = String(text || '')
      .split(/\n+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!blocks.length) return;
    blocks.forEach((b) => {
      const p = document.createElement('p');
      p.textContent = b;
      container.appendChild(p);
    });
  }

  function isCardSaved(cardId) {
    return state.savedCards.some((c) => c.id === cardId);
  }

  function updateSavedBadge() {
    els.savedCountBadge.textContent = String(state.savedCards.length);
  }

  function saveProgressState() {
    if (!state.daily || !state.daily.date) return;
    saveJSON(STORAGE_KEYS.PROGRESS, {
      date: state.daily.date,
      index: state.currentIndex,
      completed: state.completed,
    });
  }

  function restoreProgressState(dailyDate, total) {
    const saved = loadJSON(STORAGE_KEYS.PROGRESS, null);
    if (!saved || saved.date !== dailyDate) {
      state.currentIndex = 0;
      state.completed = false;
      return;
    }
    state.completed = Boolean(saved.completed);
    state.currentIndex = Math.max(0, Math.min(total - 1, Number(saved.index) || 0));
  }

  function getActiveDoseCards() {
    const limit = Number(state.settings.doseLimit) || 10;
    return state.cards.slice(0, limit);
  }

  function renderTodayView() {
    const doseCards = getActiveDoseCards();
    if (!doseCards.length) {
      els.doseProgressBar.classList.add('hidden');
      els.cardStage.classList.add('hidden');
      els.cardNav.classList.add('hidden');
      els.completionScreen.classList.add('hidden');
      els.todayStatus.classList.remove('hidden');
      return;
    }

    els.todayStatus.classList.add('hidden');

    if (state.completed) {
      els.doseProgressBar.classList.add('hidden');
      els.cardStage.classList.add('hidden');
      els.cardNav.classList.add('hidden');
      els.completionScreen.classList.remove('hidden');

      const n = doseCards.length;
      els.completionSub.textContent = `Hai esplorato ${n} spunti — torna domani.`;

      const todayDate = state.daily?.date;
      const savedToday = state.savedCards.filter((c) => c.date === todayDate);
      if (savedToday.length) {
        els.todaySavedSummary.classList.remove('hidden');
        els.todaySavedList.innerHTML = '';
        savedToday.forEach((c) => {
          const li = document.createElement('li');
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'today-saved-item';
          btn.textContent = `⭐ ${c.title}`;
          btn.addEventListener('click', () => openDetailModal(c));
          li.appendChild(btn);
          els.todaySavedList.appendChild(li);
        });
      } else {
        els.todaySavedSummary.classList.add('hidden');
      }
      return;
    }

    els.completionScreen.classList.add('hidden');
    els.doseProgressBar.classList.remove('hidden');
    els.cardStage.classList.remove('hidden');
    els.cardNav.classList.remove('hidden');

    if (state.currentIndex >= doseCards.length) {
      state.currentIndex = doseCards.length - 1;
    }

    const card = doseCards[state.currentIndex];
    const total = doseCards.length;
    const pos = state.currentIndex + 1;

    els.doseCounter.textContent = `${pos} / ${total}`;
    els.progressFill.style.width = `${(pos / total) * 100}%`;
    els.cardCategory.textContent = card.category || 'Spunto';
    els.cardTime.textContent = `~${card.read_seconds || 30}s`;
    els.cardWildcard.classList.toggle('hidden', !card.is_wildcard);

    renderVisualInto(els.cardMedia, card);
    els.cardTitle.textContent = card.title || '';
    renderCoreText(els.cardCore, card.core_idea || '');
    els.cardPotentia.textContent = card.potentia_angle || '';

    els.cardSourceLink.href = card.source_url || '#';
    els.cardSourceText.textContent = `Approfondisci alla fonte: ${card.source_title || 'Originale'}`;

    const saved = isCardSaved(card.id);
    const vote = state.votes[card.id] || null;
    els.btnSave.classList.toggle('is-active', saved);
    els.btnSave.querySelector('.action-label').textContent = saved ? 'Salvato' : 'Salva';
    els.btnUp.classList.toggle('is-active', vote === 'up');
    els.btnDown.classList.toggle('is-active', vote === 'down');

    els.btnPrev.disabled = state.currentIndex === 0;
    els.btnNext.textContent = pos === total ? 'Completa dose ✓' : 'Avanti →';
  }

  async function postActionToAppsScript(action, card) {
    const url = (state.settings.scriptUrl || '').trim();
    const pin = (state.settings.pin || '').trim();
    if (!url || !pin) {
      return { skipped: true };
    }
    try {
      // text/plain evita CORS preflight su Google Apps Script
      const resp = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain;charset=utf-8' },
        body: JSON.stringify({ pin, action, card }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (!data.ok) throw new Error(data.error || 'Errore Apps Script');
      return data;
    } catch (err) {
      return { ok: false, error: err.message };
    }
  }

  async function handleSaveCurrentCard() {
    const doseCards = getActiveDoseCards();
    const card = doseCards[state.currentIndex];
    if (!card) return;

    const already = isCardSaved(card.id);
    if (!already) {
      const entry = { ...card, saved_at: new Date().toISOString() };
      state.savedCards.unshift(entry);
      saveJSON(STORAGE_KEYS.SAVED, state.savedCards);
      updateSavedBadge();
    }
    renderTodayView();

    const remote = await postActionToAppsScript('save', card);
    if (remote.skipped) {
      showToast(already ? 'Già salvato in locale' : 'Salvato sul dispositivo ⭐');
    } else if (remote.ok) {
      showToast('Salvato su Drive & Quaderno ⭐');
    } else {
      showToast('Salvato in locale (sync Drive fallita)');
    }
  }

  async function handleVote(kind) {
    const doseCards = getActiveDoseCards();
    const card = doseCards[state.currentIndex];
    if (!card) return;

    state.votes[card.id] = kind;
    saveJSON(STORAGE_KEYS.VOTES, state.votes);
    renderTodayView();

    const remote = await postActionToAppsScript(kind, card);
    if (kind === 'up') {
      showToast(remote.ok ? 'Preferenza salvata 👍' : 'Registrato: più spunti così 👍');
    } else {
      showToast(remote.ok ? 'Segnalato fuori tema 👎' : 'Registrato: fuori tema 👎');
    }
  }

  function goNext() {
    const doseCards = getActiveDoseCards();
    if (!doseCards.length) return;
    if (state.currentIndex < doseCards.length - 1) {
      state.currentIndex += 1;
    } else {
      state.completed = true;
    }
    saveProgressState();
    renderTodayView();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function goPrev() {
    if (state.currentIndex > 0) {
      state.currentIndex -= 1;
      saveProgressState();
      renderTodayView();
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }
  }

  // Tab 2: Salvati
  function renderSavedView() {
    const categories = ['Tutte', ...new Set(state.savedCards.map((c) => c.category).filter(Boolean))];
    if (!categories.includes(state.savedCategory)) {
      state.savedCategory = 'Tutte';
    }

    els.savedCategories.innerHTML = '';
    categories.forEach((cat) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `chip ${state.savedCategory === cat ? 'active' : ''}`;
      btn.textContent = cat;
      btn.addEventListener('click', () => {
        state.savedCategory = cat;
        renderSavedView();
      });
      els.savedCategories.appendChild(btn);
    });

    const q = state.savedQuery.trim().toLowerCase();
    const filtered = state.savedCards.filter((c) => {
      if (state.savedCategory !== 'Tutte' && c.category !== state.savedCategory) return false;
      if (!q) return true;
      const hay = `${c.title} ${c.core_idea} ${c.potentia_angle} ${c.source_title}`.toLowerCase();
      return hay.includes(q);
    });

    els.savedMetaLine.textContent = `${filtered.length} spunt${filtered.length === 1 ? 'o' : 'i'} in archivio`;

    if (!filtered.length) {
      els.savedEmpty.classList.remove('hidden');
      els.savedGrid.innerHTML = '';
      return;
    }

    els.savedEmpty.classList.add('hidden');
    els.savedGrid.innerHTML = '';
    filtered.forEach((card) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'saved-card';
      btn.innerHTML = `
        <div class="saved-card-top">
          <span class="badge-category">${escapeHtml(card.category || 'Spunto')}</span>
          <span class="saved-card-date">${escapeHtml(card.date || '')}</span>
        </div>
        <h3 class="saved-card-title">${escapeHtml(card.title || '')}</h3>
        <p class="saved-card-snippet">${escapeHtml(card.core_idea || '')}</p>
      `;
      btn.addEventListener('click', () => openDetailModal(card));
      els.savedGrid.appendChild(btn);
    });
  }

  function escapeHtml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function openDetailModal(card) {
    state.selectedDetailCard = card;
    els.detailCategory.textContent = card.category || 'Spunto';
    renderVisualInto(els.detailMedia, card);
    els.detailTitle.textContent = card.title || '';
    els.detailMeta.textContent = `${card.date || ''} • ~${card.read_seconds || 30}s`;
    renderCoreText(els.detailCore, card.core_idea || '');
    els.detailPotentia.textContent = card.potentia_angle || '';
    els.detailSourceLink.href = card.source_url || '#';
    els.detailSourceText.textContent = `Approfondisci alla fonte: ${card.source_title || 'Originale'}`;
    els.detailModal.classList.remove('hidden');
  }

  function closeDetailModal() {
    els.detailModal.classList.add('hidden');
    state.selectedDetailCard = null;
  }

  async function syncFromAppsScript(silent = false) {
    const url = (state.settings.scriptUrl || '').trim();
    const pin = (state.settings.pin || '').trim();
    if (!url || !pin) {
      if (!silent) showToast('Configura prima URL e PIN nelle Impostazioni ⚙');
      return { ok: false, error: 'URL o PIN mancanti' };
    }

    try {
      const target = `${url}${url.includes('?') ? '&' : '?'}pin=${encodeURIComponent(pin)}`;
      const resp = await fetch(target);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (!data.ok) throw new Error(data.error || 'PIN errato o errore script');

      const remoteSaved = Array.isArray(data.saved_cards) ? data.saved_cards : [];
      const byId = new Map();
      remoteSaved.forEach((c) => {
        if (c && c.id) byId.set(c.id, c);
      });
      state.savedCards.forEach((c) => {
        if (c && c.id && !byId.has(c.id)) byId.set(c.id, c);
      });

      state.savedCards = Array.from(byId.values()).sort((a, b) =>
        String(b.saved_at || b.date || '').localeCompare(String(a.saved_at || a.date || ''))
      );
      saveJSON(STORAGE_KEYS.SAVED, state.savedCards);
      updateSavedBadge();
      if (state.activeTab === 'saved') renderSavedView();
      if (state.activeTab === 'today') renderTodayView();

      if (!silent) showToast(`Sincronizzato (${state.savedCards.length} salvati)`);
      return { ok: true, count: state.savedCards.length, sources: (data.sources || []).length };
    } catch (err) {
      if (!silent) showToast(`Sync fallita: ${err.message}`);
      return { ok: false, error: err.message };
    }
  }

  function switchTab(tab) {
    state.activeTab = tab;
    const isToday = tab === 'today';
    els.viewToday.classList.toggle('hidden', !isToday);
    els.viewSaved.classList.toggle('hidden', isToday);
    els.navTabToday.classList.toggle('active', isToday);
    els.navTabSaved.classList.toggle('active', !isToday);
    if (!isToday) {
      renderSavedView();
    } else {
      renderTodayView();
    }
  }

  function openSettingsModal() {
    els.inputScriptUrl.value = state.settings.scriptUrl || '';
    els.inputPin.value = state.settings.pin || '';
    const dose = Number(state.settings.doseLimit) || 10;
    els.dosePills.forEach((p) => {
      p.classList.toggle('active', Number(p.dataset.dose) === dose);
    });
    els.settingsStatus.classList.add('hidden');
    els.settingsModal.classList.remove('hidden');
  }

  function persistSettingsFromForm() {
    const activePill = els.dosePills.find((p) => p.classList.contains('active'));
    state.settings = {
      doseLimit: activePill ? Number(activePill.dataset.dose) : 10,
      scriptUrl: els.inputScriptUrl.value.trim(),
      pin: els.inputPin.value.trim(),
    };
    saveJSON(STORAGE_KEYS.SETTINGS, state.settings);
    renderTodayView();
  }

  async function loadDailyData() {
    const candidates = ['./data/daily.json', '../data/daily.json'];
    for (const path of candidates) {
      try {
        const res = await fetch(path, { cache: 'no-cache' });
        if (!res.ok) continue;
        const json = await res.json();
        if (json && Array.isArray(json.cards)) {
          state.daily = json;
          state.cards = json.cards;
          els.headerDate.textContent = formatItalianDate(json.date);
          restoreProgressState(json.date, getActiveDoseCards().length);
          renderTodayView();
          return;
        }
      } catch {
        // try next path
      }
    }
    els.headerDate.textContent = 'Offline';
    els.todayStatus.innerHTML = `
      <p class="status-title">Nessuna dose ancora caricata.</p>
      <p class="status-sub">Esegui il workflow giornaliero su GitHub Actions o verifica la connessione.</p>
    `;
  }

  function attachSwipeGestures() {
    let startX = 0;
    let startY = 0;
    els.cardStage.addEventListener(
      'touchstart',
      (e) => {
        if (e.touches.length !== 1) return;
        startX = e.touches[0].clientX;
        startY = e.touches[0].clientY;
      },
      { passive: true }
    );
    els.cardStage.addEventListener(
      'touchend',
      (e) => {
        if (!e.changedTouches.length) return;
        const dx = e.changedTouches[0].clientX - startX;
        const dy = e.changedTouches[0].clientY - startY;
        if (Math.abs(dx) > 58 && Math.abs(dx) > Math.abs(dy) * 1.6) {
          if (dx < 0) goNext();
          else goPrev();
        }
      },
      { passive: true }
    );
  }

  function registerServiceWorker() {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('./sw.js').catch(() => {});
    }
  }

  function buildGeminiPrompt(card) {
    if (!card) return '';
    const lines = [
      `Approfondiamo insieme questo spunto da Potentia (${card.category || 'Tema'}):`,
      '',
      `Titolo: ${card.title || ''}`,
      card.core_idea ? `Sintesi: ${card.core_idea}` : '',
      card.potentia_angle ? `Potenza / Possibilità: ${card.potentia_angle}` : '',
      card.source_title || card.source_url
        ? `Fonte: ${card.source_title || 'Articolo'} (${card.source_url || ''})`
        : '',
      '',
      'Spiegami i meccanismi chiave dietro questa idea, fammi 2 esempi pratici concreti e suggeriscimi una prima micro-azione o domanda critica per esplorarla meglio.',
    ];
    return lines
      .filter((line, idx, arr) => line !== '' || (idx > 0 && arr[idx - 1] !== ''))
      .join('\n');
  }

  async function copyPromptToClipboard(text) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch {
      // fallback below
    }
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      document.body.removeChild(ta);
      return ok;
    } catch {
      return false;
    }
  }

  async function shareWithGemini(card) {
    if (!card) return;
    const prompt = buildGeminiPrompt(card);
    if (!prompt) return;

    if (typeof navigator.share === 'function') {
      try {
        await navigator.share({
          title: card.title || 'Spunto Potentia',
          text: prompt,
        });
        return;
      } catch (err) {
        if (err && err.name === 'AbortError') {
          return;
        }
        // Fallback to clipboard + Gemini web app if share is blocked or fails
      }
    }

    const copied = await copyPromptToClipboard(prompt);
    window.open('https://gemini.google.com/app', '_blank', 'noopener,noreferrer');
    showToast(
      copied
        ? 'Prompt copiato: incollalo in Gemini ✦'
        : 'Apro Gemini: copia lo spunto per continuare ✦'
    );
  }

  function bindEvents() {
    els.btnTheme.addEventListener('click', () => {
      const cur = document.documentElement.getAttribute('data-theme');
      applyTheme(cur === 'dark' ? 'light' : 'dark');
    });

    els.navTabToday.addEventListener('click', () => switchTab('today'));
    els.navTabSaved.addEventListener('click', () => switchTab('saved'));

    els.btnPrev.addEventListener('click', goPrev);
    els.btnNext.addEventListener('click', goNext);

    els.btnSave.addEventListener('click', handleSaveCurrentCard);
    els.btnUp.addEventListener('click', () => handleVote('up'));
    els.btnDown.addEventListener('click', () => handleVote('down'));

    if (els.btnGeminiDeep) {
      els.btnGeminiDeep.addEventListener('click', () => {
        const doseCards = getActiveDoseCards();
        const card = doseCards[state.currentIndex];
        shareWithGemini(card);
      });
    }

    els.btnReviewDose.addEventListener('click', () => {
      state.completed = false;
      state.currentIndex = 0;
      saveProgressState();
      renderTodayView();
    });

    els.savedSearch.addEventListener('input', (e) => {
      state.savedQuery = e.target.value || '';
      renderSavedView();
    });

    els.btnSyncSaved.addEventListener('click', () => syncFromAppsScript(false));

    els.btnCloseDetail.addEventListener('click', closeDetailModal);
    els.detailModal.addEventListener('click', (e) => {
      if (e.target === els.detailModal) closeDetailModal();
    });
    if (els.btnDetailGemini) {
      els.btnDetailGemini.addEventListener('click', () => {
        shareWithGemini(state.selectedDetailCard);
      });
    }
    els.btnRemoveLocalSaved.addEventListener('click', () => {
      if (!state.selectedDetailCard) return;
      state.savedCards = state.savedCards.filter((c) => c.id !== state.selectedDetailCard.id);
      saveJSON(STORAGE_KEYS.SAVED, state.savedCards);
      updateSavedBadge();
      closeDetailModal();
      renderSavedView();
      renderTodayView();
      showToast('Rimosso da questo dispositivo');
    });

    els.btnSettings.addEventListener('click', openSettingsModal);
    els.btnCloseSettings.addEventListener('click', () => els.settingsModal.classList.add('hidden'));
    els.settingsModal.addEventListener('click', (e) => {
      if (e.target === els.settingsModal) els.settingsModal.classList.add('hidden');
    });

    els.dosePills.forEach((pill) => {
      pill.addEventListener('click', () => {
        els.dosePills.forEach((p) => p.classList.remove('active'));
        pill.classList.add('active');
      });
    });

    els.settingsForm.addEventListener('submit', (e) => {
      e.preventDefault();
      persistSettingsFromForm();
      els.settingsModal.classList.add('hidden');
      showToast('Impostazioni salvate');
    });

    els.btnTestSync.addEventListener('click', async () => {
      persistSettingsFromForm();
      els.settingsStatus.textContent = 'Connessione a Google Apps Script in corso…';
      els.settingsStatus.classList.remove('hidden');
      const res = await syncFromAppsScript(true);
      if (res.ok) {
        els.settingsStatus.textContent = `Connesso! ${res.sources} fonti attive • ${res.count} spunti salvati.`;
      } else {
        els.settingsStatus.textContent = `Errore: ${res.error}`;
      }
    });

    document.addEventListener('keydown', (e) => {
      if (state.activeTab !== 'today' || !els.settingsModal.classList.contains('hidden') || !els.detailModal.classList.contains('hidden')) {
        return;
      }
      if (e.key === 'ArrowRight') goNext();
      if (e.key === 'ArrowLeft') goPrev();
    });
  }

  function init() {
    initTheme();
    updateSavedBadge();
    bindEvents();
    attachSwipeGestures();
    registerServiceWorker();
    loadDailyData();
    if (state.settings.scriptUrl && state.settings.pin) {
      syncFromAppsScript(true);
    }
  }

  init();
})();
