/**
 * Potentia — Google Apps Script Bridge (Memoria, Fonti & Quaderno)
 *
 * Collega la PWA statica su GitHub Pages e la pipeline notturna GitHub Actions
 * con i due file su Google Drive già creati per il tuo account:
 * - Google Sheet "Potentia - Memoria & Fonti"
 * - Google Doc   "Potentia - Quaderno delle Idee Salvate"
 *
 * ISTRUZIONI RAPIDE:
 * 1. Imposta il tuo PIN personale qui sotto in DEFAULT_PIN (es. '4829') oppure
 *    nelle Proprietà dello script (chiave: POTENTIA_PIN).
 * 2. Distribuisci come "App web" -> Esegui come: "Me" -> Chi ha accesso: "Chiunque".
 * 3. Copia l'URL /exec e incollalo nelle Impostazioni (⚙) dell'app Potentia.
 */

const CONFIG = {
  SHEET_ID: '1O9BLoEOuIMQGfMz3dWOKY9e8hbiEO1fn_OEqoIQvPWg',
  DOC_ID: '1TdyVfMZO3GlTYMrEz05DCC6ghbC334XVJOJNuPs3HHM',
  DEFAULT_PIN: 'CAMBIA_PIN_QUI',
  SHEETS: {
    FONTI: 'Fonti',
    FEEDBACK: 'Feedback',
    SALVATE: 'Carte Salvate',
  },
};

function getConfiguredPin_() {
  const propPin = PropertiesService.getScriptProperties().getProperty('POTENTIA_PIN');
  return (propPin && propPin.trim()) ? propPin.trim() : CONFIG.DEFAULT_PIN;
}

function isAuthorized_(pin) {
  const expected = getConfiguredPin_();
  if (!expected || expected === 'CAMBIA_PIN_QUI') {
    return false;
  }
  return String(pin || '').trim() === expected;
}

function jsonResponse_(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function ensureSheetHeaders_(ss) {
  const specs = [
    {
      name: CONFIG.SHEETS.FONTI,
      headers: ['id', 'name', 'category', 'type', 'url', 'active', 'weight', 'notes', 'origin'],
    },
    {
      name: CONFIG.SHEETS.FEEDBACK,
      headers: ['timestamp', 'card_id', 'date', 'category', 'action', 'title', 'source_title'],
    },
    {
      name: CONFIG.SHEETS.SALVATE,
      headers: [
        'id',
        'saved_at',
        'date',
        'category',
        'title',
        'core_idea',
        'potentia_angle',
        'source_title',
        'source_url',
        'image_url',
        'read_seconds',
        'is_wildcard',
      ],
    },
  ];

  specs.forEach((spec) => {
    let sh = ss.getSheetByName(spec.name);
    if (!sh) {
      sh = ss.insertSheet(spec.name);
    }
    if (sh.getLastRow() === 0) {
      sh.appendRow(spec.headers);
    }
  });
}

function readTable_(sheet) {
  const lastRow = sheet.getLastRow();
  const lastCol = sheet.getLastColumn();
  if (lastRow < 2 || lastCol < 1) {
    return [];
  }
  const values = sheet.getRange(1, 1, lastRow, lastCol).getValues();
  const headers = values[0].map((h) => String(h).trim());
  const rows = [];
  for (let r = 1; r < values.length; r++) {
    const rowArr = values[r];
    if (rowArr.every((cell) => cell === '' || cell === null)) {
      continue;
    }
    const obj = {};
    for (let c = 0; c < headers.length; c++) {
      obj[headers[c]] = rowArr[c];
    }
    rows.push(obj);
  }
  return rows;
}

function doGet(e) {
  try {
    const params = (e && e.parameter) || {};
    if (!isAuthorized_(params.pin)) {
      return jsonResponse_({
        ok: false,
        error: 'PIN non valido o non ancora personalizzato in Code.gs (DEFAULT_PIN).',
      });
    }

    const ss = SpreadsheetApp.openById(CONFIG.SHEET_ID);
    ensureSheetHeaders_(ss);

    const fontiRaw = readTable_(ss.getSheetByName(CONFIG.SHEETS.FONTI));
    const sources = fontiRaw
      .filter((r) => String(r.url || '').trim() !== '')
      .map((r) => ({
        id: String(r.id || '').trim(),
        name: String(r.name || '').trim(),
        category: String(r.category || '').trim(),
        type: String(r.type || 'rss').trim(),
        url: String(r.url || '').trim(),
        active: r.active === true || String(r.active).toUpperCase() === 'TRUE',
        weight: Number(r.weight) || 1.0,
        origin: String(r.origin || 'editorial').trim() || 'editorial',
        notes: String(r.notes || '').trim(),
      }));

    const feedbackRaw = readTable_(ss.getSheetByName(CONFIG.SHEETS.FEEDBACK));
    const recentFeedback = feedbackRaw.slice(-100).map((r) => ({
      timestamp: String(r.timestamp || ''),
      card_id: String(r.card_id || ''),
      date: String(r.date || ''),
      category: String(r.category || ''),
      action: String(r.action || ''),
      title: String(r.title || ''),
      source_title: String(r.source_title || ''),
    }));

    const categoryWeights = {};
    recentFeedback.forEach((fb) => {
      if (!fb.category) return;
      const cur = categoryWeights[fb.category] || 1.0;
      if (fb.action === 'save') categoryWeights[fb.category] = Math.min(1.8, cur + 0.18);
      else if (fb.action === 'up') categoryWeights[fb.category] = Math.min(1.8, cur + 0.12);
      else if (fb.action === 'down') categoryWeights[fb.category] = Math.max(0.55, cur - 0.15);
    });

    const savedRaw = readTable_(ss.getSheetByName(CONFIG.SHEETS.SALVATE));
    const savedCards = savedRaw
      .map((r) => ({
        id: String(r.id || ''),
        saved_at: String(r.saved_at || ''),
        date: String(r.date || ''),
        category: String(r.category || ''),
        title: String(r.title || ''),
        core_idea: String(r.core_idea || ''),
        potentia_angle: String(r.potentia_angle || ''),
        source_title: String(r.source_title || ''),
        source_url: String(r.source_url || ''),
        image_url: String(r.image_url || '') || null,
        read_seconds: Number(r.read_seconds) || 30,
        is_wildcard: r.is_wildcard === true || String(r.is_wildcard).toUpperCase() === 'TRUE',
      }))
      .reverse();

    return jsonResponse_({
      ok: true,
      sources: sources,
      recent_feedback: recentFeedback,
      category_weights: categoryWeights,
      saved_cards: savedCards,
    });
  } catch (err) {
    return jsonResponse_({ ok: false, error: String(err) });
  }
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) {
    return jsonResponse_({ ok: false, error: 'Occupato, riprova tra pochi secondi.' });
  }

  try {
    const rawBody = (e && e.postData && e.postData.contents) ? e.postData.contents : '{}';
    const payload = JSON.parse(rawBody);

    if (!isAuthorized_(payload.pin)) {
      return jsonResponse_({ ok: false, error: 'PIN non valido.' });
    }

    const action = String(payload.action || '').trim().toLowerCase();
    const card = payload.card || {};
    if (!['save', 'up', 'down'].includes(action)) {
      return jsonResponse_({ ok: false, error: 'Azione non supportata: ' + action });
    }
    if (!card.id || !card.title) {
      return jsonResponse_({ ok: false, error: 'Dati carta incompleti.' });
    }

    const nowIso = new Date().toISOString();
    const ss = SpreadsheetApp.openById(CONFIG.SHEET_ID);
    ensureSheetHeaders_(ss);

    // 1. Registra voto in Feedback
    const fbSheet = ss.getSheetByName(CONFIG.SHEETS.FEEDBACK);
    fbSheet.appendRow([
      nowIso,
      String(card.id),
      String(card.date || ''),
      String(card.category || ''),
      action,
      String(card.title || ''),
      String(card.source_title || ''),
    ]);

    let duplicate = false;

    // 2. Se "save", salva in Carte Salvate (senza duplicati) e nel Google Doc
    if (action === 'save') {
      const savedSheet = ss.getSheetByName(CONFIG.SHEETS.SALVATE);
      const lastRow = savedSheet.getLastRow();
      if (lastRow >= 2) {
        const existingIds = savedSheet
          .getRange(2, 1, lastRow - 1, 1)
          .getValues()
          .map((r) => String(r[0]).trim());
        duplicate = existingIds.includes(String(card.id).trim());
      }

      if (!duplicate) {
        savedSheet.appendRow([
          String(card.id),
          nowIso,
          String(card.date || ''),
          String(card.category || ''),
          String(card.title || ''),
          String(card.core_idea || ''),
          String(card.potentia_angle || ''),
          String(card.source_title || ''),
          String(card.source_url || ''),
          String(card.image_url || ''),
          Number(card.read_seconds) || 30,
          Boolean(card.is_wildcard),
        ]);

        appendCardToGoogleDoc_(card);
      }
    }

    return jsonResponse_({
      ok: true,
      action: action,
      card_id: String(card.id),
      duplicate: duplicate,
    });
  } catch (err) {
    return jsonResponse_({ ok: false, error: String(err) });
  } finally {
    lock.releaseLock();
  }
}

function appendCardToGoogleDoc_(card) {
  const doc = DocumentApp.openById(CONFIG.DOC_ID);
  const body = doc.getBody();

  const dateLabel = card.date ? '[' + card.date + '] ' : '';
  const h = body.appendParagraph(dateLabel + String(card.title || 'Spunto senza titolo'));
  h.setHeading(DocumentApp.ParagraphHeading.HEADING3);
  h.setAttributes({
    [DocumentApp.Attribute.FOREGROUND_COLOR]: '#1E2761',
    [DocumentApp.Attribute.SPACING_BEFORE]: 14,
    [DocumentApp.Attribute.SPACING_AFTER]: 4,
  });

  const meta = body.appendParagraph(
    'Categoria: ' +
      String(card.category || 'Potentia') +
      '  •  Lettura: ~' +
      (Number(card.read_seconds) || 30) +
      's' +
      (card.is_wildcard ? '  •  ✦ Jolly Serendipità' : '')
  );
  meta.setAttributes({
    [DocumentApp.Attribute.FONT_SIZE]: 9,
    [DocumentApp.Attribute.ITALIC]: true,
    [DocumentApp.Attribute.FOREGROUND_COLOR]: '#5F6368',
    [DocumentApp.Attribute.SPACING_AFTER]: 6,
  });

  const corePara = body.appendParagraph('');
  corePara.appendText('Sintesi: ').setBold(true);
  corePara.appendText(String(card.core_idea || '')).setBold(false);
  corePara.setSpacingAfter(6);

  const potPara = body.appendParagraph('');
  potPara.appendText('Potenza / Possibilità: ').setBold(true).setForegroundColor('#8C3B24');
  potPara.appendText(String(card.potentia_angle || '')).setBold(false).setForegroundColor('#202124');
  potPara.setSpacingAfter(6);

  if (card.source_url) {
    const srcPara = body.appendParagraph('');
    srcPara.appendText('Fonte originale: ').setBold(true);
    const linkText = srcPara.appendText(String(card.source_title || card.source_url));
    linkText.setLinkUrl(String(card.source_url));
    linkText.setForegroundColor('#1A73E8');
    srcPara.setSpacingAfter(8);
  }

  body.appendHorizontalRule();
  doc.saveAndClose();
}
