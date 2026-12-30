/* Background Service Worker v2.1:
 * 1) HTTP/2 Keep-Alive Google Translate (single + batch) with LRU cache
 * 2) Auto-injects into ALREADY-OPEN YouTube tabs on install/reload (so user doesn't even need F5!)
 */

const CACHE_MAX = 1800;
const cache = new Map();

function cacheGet(key) {
  if (!cache.has(key)) return null;
  const val = cache.get(key);
  cache.delete(key);
  cache.set(key, val);
  return val;
}

function cacheSet(key, val) {
  cache.set(key, val);
  if (cache.size > CACHE_MAX) {
    cache.delete(cache.keys().next().value);
  }
}

async function gtxTranslate(text, src = "auto", dst = "vi") {
  const clean = (text || "").trim();
  if (!clean) return { ok: true, translated: "", detected: src };

  const key = `${src}|${dst}|${clean}`;
  const hit = cacheGet(key);
  if (hit) return { ok: true, translated: hit.tr, detected: hit.det, cached: true };

  const url =
    "https://translate.googleapis.com/translate_a/single?" +
    new URLSearchParams({ client: "gtx", sl: src || "auto", tl: dst || "vi", dt: "t", q: clean });

  const resp = await fetch(url);
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  const data = await resp.json();
  const translated = (data[0] || [])
    .map((seg) => (seg && seg[0] ? seg[0] : ""))
    .join("")
    .trim();
  const detected = data[2] ? String(data[2]) : src;
  cacheSet(key, { tr: translated, det: detected });
  return { ok: true, translated, detected };
}

async function gtxBatchTranslate(lines, src = "auto", dst = "vi") {
  const results = new Array(lines.length).fill("");
  const missingIdx = [];

  for (let i = 0; i < lines.length; i++) {
    const clean = (lines[i] || "").replace(/\s+/g, " ").trim();
    if (!clean) continue;
    const hit = cacheGet(`${src}|${dst}|${clean}`);
    if (hit) results[i] = hit.tr;
    else missingIdx.push(i);
  }
  if (!missingIdx.length) return { ok: true, results };

  const payload = missingIdx
    .map((idx) => `[#${idx}] ${(lines[idx] || "").replace(/\s+/g, " ").trim()}`)
    .join("\n");

  const res = await gtxTranslate(payload, src, dst);
  const parsed = new Map();
  const tagRe = /^\[\s*#\s*(\d+)\s*\]\s*(.*)$/;
  for (const ln of (res.translated || "").split(/\r?\n/)) {
    const m = ln.trim().match(tagRe);
    if (m) parsed.set(parseInt(m[1], 10), m[2].trim());
  }

  for (const idx of missingIdx) {
    const clean = (lines[idx] || "").replace(/\s+/g, " ").trim();
    let tr = parsed.get(idx) || "";
    if (!tr) {
      try {
        const single = await gtxTranslate(clean, src, dst);
        tr = single.translated || clean;
      } catch {
        tr = clean;
      }
    }
    results[idx] = tr;
    cacheSet(`${src}|${dst}|${clean}`, { tr, det: res.detected || src });
  }
  return { ok: true, results };
}

async function injectIntoTab(tabId, url) {
  if (!tabId || !url || !/^https?:\/\//i.test(url)) return false;
  try {
    await chrome.scripting.insertCSS({ target: { tabId }, files: ["overlay.css"] });
    if (/youtube\.com/i.test(url)) {
      await chrome.scripting.executeScript({ target: { tabId }, files: ["page_hook.js"], world: "MAIN" });
    }
    await chrome.scripting.executeScript({ target: { tabId }, files: ["content.js"] });
    return true;
  } catch {
    return false;
  }
}

// Automatically inject into all already-open YouTube tabs the moment user installs or reloads!
chrome.runtime.onInstalled.addListener(async () => {
  try {
    const tabs = await chrome.tabs.query({ url: ["https://www.youtube.com/*", "https://m.youtube.com/*"] });
    for (const tab of tabs) {
      if (tab.id) await injectIntoTab(tab.id, tab.url);
    }
  } catch {}
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || !msg.type) return false;

  if (msg.type === "TRANSLATE_ONE") {
    gtxTranslate(msg.text, msg.src || "auto", msg.dst || "vi")
      .then((r) => sendResponse(r))
      .catch((e) => sendResponse({ ok: false, error: String(e) }));
    return true;
  }

  if (msg.type === "TRANSLATE_BATCH") {
    gtxBatchTranslate(msg.lines || [], msg.src || "auto", msg.dst || "vi")
      .then((r) => sendResponse(r))
      .catch((e) => sendResponse({ ok: false, error: String(e) }));
    return true;
  }

  if (msg.type === "ENSURE_INJECTED") {
    injectIntoTab(msg.tabId, msg.url)
      .then((ok) => sendResponse({ ok }))
      .catch(() => sendResponse({ ok: false }));
    return true;
  }

  return false;
});
