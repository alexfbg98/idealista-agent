/**
 * Cloudflare Worker — Telegram Webhook Handler
 *
 * Recibe callbacks de Telegram (botones) y los procesa.
 * Variables de entorno (en Cloudflare Dashboard > Worker > Settings > Variables):
 *   TELEGRAM_BOT_TOKEN
 *   SUPABASE_URL
 *   SUPABASE_SERVICE_KEY
 *   OPENAI_API_KEY
 */

const TELEGRAM_API = (token) => `https://api.telegram.org/bot${token}`;

export default {
  async fetch(request, env) {
    if (request.method !== 'POST') {
      return new Response('OK', { status: 200 });
    }

    const update = await request.json();
    await handleUpdate(update, env);
    return new Response('OK', { status: 200 });
  }
};

async function handleUpdate(update, env) {
  // Mensaje de texto (comandos)
  if (update.message) {
    const msg = update.message;
    const chatId = msg.chat.id;
    const text = msg.text || '';

    if (text.startsWith('/start')) {
      await sendMessage(env, chatId, '🤖 Agente inmobiliario activo.\n\nRecibirás alertas automáticas cada 30 minutos.');
    } else if (text.startsWith('/resumen')) {
      await sendResumen(env, chatId);
    }
    return;
  }

  // Callback de botón
  if (update.callback_query) {
    const query = update.callback_query;
    const chatId = query.message.chat.id;
    const messageId = query.message.message_id;
    const data = query.data;

    await answerCallbackQuery(env, query.id);

    const [action, listingId] = data.split(':');

    if (action === 'interested') {
      await handleInterested(env, chatId, messageId, listingId);
    } else if (action === 'confirm_contact') {
      await handleConfirmContact(env, chatId, listingId);
    } else if (action === 'discard') {
      await handleDiscard(env, chatId, messageId, listingId);
    } else if (action === 'analysis') {
      await handleAnalysis(env, chatId, listingId);
    } else if (action === 'remind') {
      await handleRemindMenu(env, chatId, listingId);
    } else if (action === 'remind_1h') {
      await scheduleReminder(env, chatId, listingId, 1);
    } else if (action === 'remind_1d') {
      await scheduleReminder(env, chatId, listingId, 24);
    } else if (action === 'remind_3d') {
      await scheduleReminder(env, chatId, listingId, 72);
    } else if (action === 'back') {
      await restoreButtons(env, chatId, messageId, listingId);
    }
  }
}

// ─── Handlers ───────────────────────────────────────────────────────────────

async function handleInterested(env, chatId, messageId, listingId) {
  const keyboard = {
    inline_keyboard: [[
      { text: '✅ Sí, generar mensaje', callback_data: `confirm_contact:${listingId}` },
      { text: '❌ No, volver', callback_data: `back:${listingId}` }
    ]]
  };
  await sendMessage(env, chatId,
    '¿Confirmas que quieres contactar con el anunciante?\nGeneraré un mensaje listo para enviar.',
    keyboard
  );
}

async function handleConfirmContact(env, chatId, listingId) {
  await sendMessage(env, chatId, '⏳ Generando mensaje...');

  const listing = await getListing(env, listingId);
  if (!listing) {
    await sendMessage(env, chatId, 'Error: anuncio no encontrado.');
    return;
  }

  const msg = await generateContactMessage(env, listing);
  await sendMessage(env, chatId,
    `📝 Mensaje generado (cópialo y envíalo tú):\n\n<code>${msg}</code>`,
    null, 'HTML'
  );

  await saveUserAction(env, listingId, 'contacted');
}

async function handleDiscard(env, chatId, messageId, listingId) {
  await saveUserAction(env, listingId, 'discarded');
  await editMessageReplyMarkup(env, chatId, messageId, null);
  await sendMessage(env, chatId, 'Anuncio descartado ✓');
}

async function handleAnalysis(env, chatId, listingId) {
  await sendMessage(env, chatId, '⏳ Cargando análisis...');

  const analysis = await getLatestAnalysis(env, listingId);
  if (analysis && analysis.full_analysis) {
    const chunks = chunkText(analysis.full_analysis, 4000);
    for (const chunk of chunks) {
      await sendMessage(env, chatId, chunk, null, 'Markdown');
    }
  } else {
    await sendMessage(env, chatId, 'Análisis completo no disponible todavía.');
  }
}

async function handleRemindMenu(env, chatId, listingId) {
  const keyboard = {
    inline_keyboard: [[
      { text: '1 hora', callback_data: `remind_1h:${listingId}` },
      { text: 'Mañana', callback_data: `remind_1d:${listingId}` },
      { text: '3 días', callback_data: `remind_3d:${listingId}` }
    ]]
  };
  await sendMessage(env, chatId, '¿Cuándo quieres que te recuerde?', keyboard);
}

async function scheduleReminder(env, chatId, listingId, hoursFromNow) {
  const remindAt = new Date(Date.now() + hoursFromNow * 3600 * 1000).toISOString();
  await saveUserAction(env, listingId, 'remind_later', null, remindAt);

  const labels = { 1: '1 hora', 24: 'mañana', 72: '3 días' };
  await sendMessage(env, chatId, `⏰ Recordatorio guardado para ${labels[hoursFromNow]} ✓`);
}

async function restoreButtons(env, chatId, messageId, listingId) {
  const keyboard = {
    inline_keyboard: [
      [
        { text: 'Me interesa', callback_data: `interested:${listingId}` },
        { text: 'Descartar', callback_data: `discard:${listingId}` }
      ],
      [
        { text: 'Ver análisis', callback_data: `analysis:${listingId}` },
        { text: 'Recordar más tarde', callback_data: `remind:${listingId}` }
      ]
    ]
  };
  await editMessageReplyMarkup(env, chatId, messageId, keyboard);
}

async function sendResumen(env, chatId) {
  const today = new Date().toISOString().split('T')[0];
  const res = await supabaseQuery(env,
    `select * from system_metrics where date = '${today}'`
  );
  const m = res[0];
  if (!m) {
    await sendMessage(env, chatId, 'Sin datos para hoy todavía.');
    return;
  }
  const text = `<b>Resumen de hoy</b>\n\n` +
    `Anuncios procesados: ${m.listings_ingested || 0}\n` +
    `Nuevos: ${m.listings_new || 0}\n` +
    `Bajadas de precio: ${m.price_changes_detected || 0}\n` +
    `Alertas enviadas: ${m.alerts_sent || 0}\n` +
    `Coste OpenAI: $${(m.openai_cost_usd_total || 0).toFixed(4)}`;
  await sendMessage(env, chatId, text, null, 'HTML');
}

// ─── Supabase helpers ────────────────────────────────────────────────────────

async function supabaseQuery(env, sql) {
  const res = await fetch(`https://api.supabase.com/v1/projects/${projectRef(env)}/database/query`, {
    method: 'POST',
    headers: {
      'Authorization': `Bearer ${env.SUPABASE_MANAGEMENT_TOKEN}`,
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({ query: sql })
  });
  return res.json();
}

async function supabaseRest(env, table, method = 'GET', body = null, filters = '') {
  const res = await fetch(`${env.SUPABASE_URL}/rest/v1/${table}${filters}`, {
    method,
    headers: {
      'apikey': env.SUPABASE_SERVICE_KEY,
      'Authorization': `Bearer ${env.SUPABASE_SERVICE_KEY}`,
      'Content-Type': 'application/json',
      'Prefer': method === 'POST' ? 'return=representation' : ''
    },
    body: body ? JSON.stringify(body) : null
  });
  if (method === 'GET') return res.json();
  return res.ok;
}

function projectRef(env) {
  // Extraer ref del project de la URL: https://XXXX.supabase.co
  return env.SUPABASE_URL.split('//')[1].split('.')[0];
}

async function getListing(env, listingId) {
  const data = await supabaseRest(env, 'listings', 'GET', null, `?id=eq.${listingId}&limit=1`);
  return data[0] || null;
}

async function getLatestAnalysis(env, listingId) {
  const data = await supabaseRest(env, 'analysis_outputs', 'GET', null,
    `?listing_id=eq.${listingId}&order=analyzed_at.desc&limit=1`);
  return data[0] || null;
}

async function saveUserAction(env, listingId, action, messageId = null, remindAt = null) {
  await supabaseRest(env, 'user_actions', 'POST', {
    listing_id: listingId,
    action,
    telegram_message_id: messageId,
    remind_at: remindAt
  });
}

// ─── OpenAI ──────────────────────────────────────────────────────────────────

async function generateContactMessage(env, listing) {
  const res = await fetch('https://api.openai.com/v1/chat/completions', {
    method: 'POST',
    headers: {
      'Authorization': `Bearer ${env.OPENAI_API_KEY}`,
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({
      model: 'gpt-4o',
      messages: [{
        role: 'user',
        content: `Genera un mensaje breve y natural para contactar con el anunciante de este inmueble.
Debe ser en español, máx 80 palabras, mostrar interés real, pedir visita o más info.
No parecer generado por IA.

Inmueble:
- Tipo: ${listing.property_type}
- Municipio: ${listing.municipality}
- Precio: ${listing.price?.toLocaleString('es-ES')} €
- m²: ${listing.size_m2}
- URL: ${listing.url}

Responde solo con el texto del mensaje.`
      }],
      temperature: 0.7,
      max_tokens: 150
    })
  });
  const data = await res.json();
  return data.choices?.[0]?.message?.content?.trim() || 'No se pudo generar el mensaje.';
}

// ─── Telegram helpers ────────────────────────────────────────────────────────

async function sendMessage(env, chatId, text, keyboard = null, parseMode = 'HTML') {
  const body = {
    chat_id: chatId,
    text,
    parse_mode: parseMode,
    disable_web_page_preview: true
  };
  if (keyboard) body.reply_markup = keyboard;

  await fetch(`${TELEGRAM_API(env.TELEGRAM_BOT_TOKEN)}/sendMessage`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body)
  });
}

async function answerCallbackQuery(env, queryId, text = '') {
  await fetch(`${TELEGRAM_API(env.TELEGRAM_BOT_TOKEN)}/answerCallbackQuery`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ callback_query_id: queryId, text })
  });
}

async function editMessageReplyMarkup(env, chatId, messageId, keyboard) {
  await fetch(`${TELEGRAM_API(env.TELEGRAM_BOT_TOKEN)}/editMessageReplyMarkup`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      chat_id: chatId,
      message_id: messageId,
      reply_markup: keyboard || {}
    })
  });
}

function chunkText(text, size) {
  const chunks = [];
  for (let i = 0; i < text.length; i += size) {
    chunks.push(text.slice(i, i + size));
  }
  return chunks;
}
