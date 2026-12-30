/* Trùm Cuối: what all pages share, and Steps 1 to 3 */

const state = {
  activePage: "home",
  env: null,
  envText: "Đang kiểm tra máy…",

  // Step 1: YouTube Downloader
  options: {
    output_dir: "",
    quality: "1080p",
    subtitle_mode: "none",
    prefer_original_audio: true,
    include_playlist: false,
    embed_subs: false,
  },
  items: [],
  filter: "all",
  isDownloading: false,
  probingCount: 0,

  // Step 2: AI Watermark & Format Cleaner
  cleanerMode: "text", // "text" | "image" | "video"
  cleanerOutDir: "",
  textOptions: {
    remove_invisible: true,
    normalize_spaces: true,
    fix_homoglyphs: true,
    normalize_typography: true,
    strip_markdown: false,
    clean_whitespace: true,
  },
  textLeftView: "edit", // "edit" | "inspect"
  textLastResult: null,
  textLoadedName: "",

  imageOptions: {
    inpaint_mode: "texture",
    out_format: "same",
    refine_logo: false,
    pixel_hygiene: false,
    corner_preset: "none",
    corner_size_pct: 0.14,
  },
  imageFiles: [],
  activeImageIdx: -1,
  drawTool: "brush", // "brush" | "box"
  brushSize: 28,
  maskStrokes: [], // {tool, size, points}, in parts of the picture (0 to 1)
  previewCleanUrl: "",
  compareMode: false,
  imageBatchLast: "", // the last picture that a run over all of them has saved

  // Step 2C: Video Cleaner
  videoOptions: {
    removal_mode: "delogo",
    corner_preset: "none",
    corner_w_pct: 0.20,
    corner_h_pct: 0.11,
    crop_pct: 0.10,
    force_reencode: false,
  },
  videoFiles: [],
  activeVideoIdx: -1,
  videoBoxes: [], // normalized {x, y, w, h}
  videoCurTime: 0.0,
  videoPreviewCleanUrl: "",
  videoCompareMode: false,
  videoRunning: false,
  videoBatch: false, // the run goes over all videos
  videoStopped: false, // it was ended by "Dừng"

  // Step 3: Multi-format File Converter
  convFormats: {},
  convOptions: {
    output_dir: "",
    dpi: 180,
    pptx_mode: "image",
    page_range: "",
    merge_multi: false,
  },
  convItems: [],
  isConverting: false,

  // Logs
  logs: [],
  logOpen: false,
};

const STATUS_LABELS = {
  pending: "Chờ tải",
  reading: "Đang đọc link",
  downloading: "Đang tải",
  processing: "Đang xử lý",
  done: "Hoàn tất",
  error: "Lỗi",
  cancelled: "Đã dừng",
};

const $ = (id) => document.getElementById(id);

function api() {
  return window.pywebview && window.pywebview.api;
}

const icon = (name) => `<svg class="i" aria-hidden="true"><use href="#i-${name}"></use></svg>`;

// What this PC lacks, for example lacks("has_whisper"). While the tools are still being looked for: nothing
const lacks = (tool) => !!state.env && !state.env[tool];
// What changes on the pages once the tools are known, and whenever they change. Every step adds its own
const WHEN_TOOLS_KNOWN = [];

// What a step does with files that were dropped or chosen on the home page: number of the step -> (files: [{path, name, kind}]). Every step adds its own
const FILE_OPENERS = {};

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

window.addEventListener("unhandledrejection", (e) => showToast(`Có lỗi: ${(e.reason && e.reason.message) || e.reason}`, "err"));

function showToast(message, type = "info") {
  const stack = $("toastStack");
  if ([...document.querySelectorAll(".strip-text")].some((t) => t.offsetParent && t.textContent === String(message))) return; // the page says so already
  // The same message again: it stays longer instead of piling up
  let el = [...stack.children].find((t) => t.textContent === String(message));
  if (el) clearTimeout(el.timer);
  else {
    el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    stack.appendChild(el);
  }
  el.timer = setTimeout(() => el.remove(), type === "err" || type === "warn" ? 5000 : 2900);
}

// New content for a list that is being watched: it stays where it was scrolled to, the keyboard on the control where it was
function refill(list, html) {
  const top = list.scrollTop;
  const same = (el) => JSON.stringify({ id: el.id, ...el.dataset, size: "", force: "", folder: el.closest("[data-folder]")?.dataset.folder }); // which control it is, whatever it says now
  const held = list.contains(document.activeElement) && same(document.activeElement);
  if (Array.isArray(html)) refillRows(list, html);
  else list.innerHTML = html;
  const again = held && [...list.querySelectorAll("input, button, select")].find((el) => same(el) === held);
  if (again) again.focus({ preventScroll: true });
  list.scrollTop = top;
}

// A long list, as [key, html] of every row: only the rows that look different now are drawn again
function refillRows(list, rows) {
  const wanted = new Set(rows.map(([key]) => key));
  [...list.children].forEach((el) => wanted.has(el.key) || el.remove()); // first of all: else every row behind them would be moved
  const there = new Map([...list.children].map((el) => [el.key, el]));
  let at = list.firstElementChild;
  rows.forEach(([key, html]) => {
    let el = there.get(key);
    if (!el || el.html !== html) {
      const fresh = document.createRange().createContextualFragment(html.trim()).firstElementChild;
      Object.assign(fresh, { key, html });
      if (el === at && el) at = fresh;
      if (el) el.replaceWith(fresh);
      el = fresh;
    }
    if (el === at) at = at.nextElementSibling;
    else list.insertBefore(el, at);
  });
}

// Several files for a page that works on one: it says which one it takes
function onlyFirst(files, what) {
  if (files.length > 1) showToast(`Mỗi lần ${what} thôi. App lấy cái đầu tiên.`);
}

// Small panels that open from a button (data-pop="id of the panel"): one at a time, closed by a click elsewhere or Esc
function closePops(except) {
  document.querySelectorAll(".pop:not(.hidden)").forEach((pop) => {
    if (pop === except) return;
    const button = document.querySelector(`[data-pop="${pop.id}"]`);
    if (pop.contains(document.activeElement)) button.focus(); // else the keyboard would start again at the top
    pop.classList.add("hidden");
    button.setAttribute("aria-expanded", "false");
  });
}
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-pop]");
  if (btn) {
    const pop = $(btn.dataset.pop);
    closePops(pop);
    btn.setAttribute("aria-expanded", String(!pop.classList.toggle("hidden")));
  } else if (!e.target.closest(".pop") || e.target.closest(".menu-item")) closePops();
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePops(); });

// What is running stands at the foot of the menu, where else the tools of the app are named
function setStatus(text, busy = false) {
  $("btnEnv").classList.toggle("busy", busy);
  $("btnEnv").title = busy ? text : "";
  $("lblEnv").textContent = busy ? text : state.envText;
}

function appendLog(ts, text) {
  state.logs.push({ ts, text });
  if (state.logs.length > 300) state.logs.shift();

  const box = $("logContent");
  const div = document.createElement("div");
  let cls = "log-line";
  if (text.includes("✔") || text.includes("✓")) cls += " ok";
  else if (text.includes("⚠")) cls += " warn";
  else if (text.includes("✖")) cls += " err";
  div.className = cls;
  div.innerHTML = `<span class="log-ts">[${escapeHtml(ts)}]</span>${escapeHtml(text)}`;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

/* =====================================================================
   SIDEBAR NAVIGATION
   ===================================================================== */
function switchPage(pageId) {
  state.activePage = pageId;
  document.querySelectorAll("#sidebarNav .nav-item").forEach((btn, i) => {
    const open = btn.dataset.page === pageId;
    btn.classList.toggle("active", open);
    btn.toggleAttribute("aria-current", open);
    if (open) document.body.dataset.t = i; // the colours of the page
  });
  document.querySelectorAll("main.workspace").forEach((m) => {
    m.classList.toggle("hidden", m.id !== `page-${pageId}`);
  });
  tellLook();
  if (pageId === "home") lookAtHome();
  if (pageId === "step4_sys_driver") lookAtStep4();
  if (pageId === "step13_disk") lookAtDk();
  if (pageId === "step2_ai_cleaner") {
    if (state.cleanerMode === "image") requestAnimationFrame(() => syncCanvasSizeToImage());
    else if (state.cleanerMode === "video") requestAnimationFrame(() => syncVidCanvasSize());
  }
}

/* =====================================================================
   ENVIRONMENT DISPLAY
   ===================================================================== */
function renderEnv(env) {
  state.env = env;
  const applyRow = (id, ok, text, warnIfMissing = false) => {
    const row = $(id);
    if (!row) return;
    const dot = row.querySelector(".dot");
    const val = row.querySelector(".env-val");
    dot.className = `dot ${ok ? "ok" : warnIfMissing ? "warn" : "err"}`;
    val.textContent = text;
  };
  applyRow("envYtDlp", env.has_yt_dlp, env.has_yt_dlp ? (env.yt_dlp_version || "OK") : "Thiếu");
  applyRow("envFfmpeg", env.has_ffmpeg, env.has_ffmpeg ? "Sẵn sàng" : "Thiếu");
  applyRow("envJs", env.has_js_runtime, env.has_js_runtime ? env.js_runtime_name : "Không có", true);
  applyRow(
    "envWhisper",
    env.has_whisper,
    env.has_whisper ? (env.cuda_devices > 0 ? "Dùng card đồ họa" : "Dùng CPU") : "Thiếu",
    true
  );
  applyRow("envOnnx", env.has_onnxruntime, env.has_onnxruntime ? "Sẵn sàng" : "Thiếu", true);
  applyRow("envLiveAudio", env.has_live_audio, env.has_live_audio ? "Sẵn sàng" : "Thiếu", true);
  const missing = document.querySelectorAll("#popEnv .env-row .dot:not(.ok)").length;
  $("envDot").className = `dot ${!missing ? "ok" : document.querySelector("#popEnv .dot.err") ? "err" : "warn"}`;
  state.envText = missing ? `Thiếu ${missing} công cụ` : "Đủ công cụ";
  if (!$("btnEnv").classList.contains("busy")) $("lblEnv").textContent = state.envText;
  $("lblEnvWay").classList.toggle("hidden", !missing);
  WHEN_TOOLS_KNOWN.forEach((change) => change());
}

// A new version of the app itself. ready: the one that lies there, coming and percent: the one on its way, failed: it did not start
function renderUpdate({ ready, coming, percent, failed }) {
  const btn = $("btnUpdate");
  btn.classList.toggle("hidden", !ready && !coming);
  btn.disabled = !!coming;
  btn.lastElementChild.textContent = coming ? `Đang tải bản ${coming}: ${percent}%` : `Cập nhật bản ${ready}`;
  if (!failed) return;
  document.querySelector(".app-shell").inert = false;
  showToast(failed, "err");
}

let warnedAt = 0;
async function applyUpdate() {
  const unsaved = [...document.querySelectorAll("textarea")].some((t) => t.value.trim()) || extraState.liveSubs.length || (sv.lines || []).length;
  if (unsaved && Date.now() - warnedAt > 20000) {
    warnedAt = Date.now();
    return showToast("Cập nhật thì app mở lại, chữ chưa lưu sẽ mất. Lưu trước đã, hoặc bấm Cập nhật lần nữa.", "warn");
  }
  const { classList, lastElementChild: label } = $("btnUpdate"), text = label.textContent, shell = document.querySelector(".app-shell");
  classList.remove("hidden");
  label.textContent = "Đang mở bản mới…";
  shell.inert = true; // the new one closes this window in a moment
  const answer = await api().apply_update();
  if (answer.ok) return;
  shell.inert = false;
  label.textContent = text;
  showToast(answer.error, "warn");
}

/* =====================================================================
   STEP 1 — YOUTUBE DOWNLOADER
   ===================================================================== */
const SUBTITLE_NAMES = { vi: "phụ đề Việt", en: "phụ đề Anh", vi_en: "phụ đề Việt + Anh" };

function renderOptions() {
  const opts = state.options;
  $("lblOutputDir").textContent = opts.output_dir;
  $("btnChooseDir").title = `${opts.output_dir}\nBấm để đổi thư mục lưu`;

  document.querySelectorAll("#segQuality .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.value === opts.quality);
  });
  document.querySelectorAll("#segSubs .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.value === opts.subtitle_mode);
  });

  $("togOriginal").classList.toggle("active", !!opts.prefer_original_audio);
  $("togPlaylist").classList.toggle("active", !!opts.include_playlist);

  const canEmbed = opts.quality !== "mp3" && opts.subtitle_mode !== "none";
  const embedBtn = $("togEmbedSubs");
  embedBtn.disabled = !canEmbed;
  embedBtn.classList.toggle("active", canEmbed && !!opts.embed_subs);

  // What changes the result stays in sight while the panel is closed
  const set = [SUBTITLE_NAMES[opts.subtitle_mode], opts.include_playlist && "cả danh sách phát", !opts.prefer_original_audio && "không lấy tiếng gốc"];
  $("lblYtOpts").textContent = $("lblYtOpts").title = set.filter(Boolean).join(" · ");
}

async function saveOptions() {
  renderOptions();
  if (api()) await api().save_youtube_options(state.options);
}

function countInputUrls(raw) {
  // Same rules as parse_urls_from_text in tools/youtube_engine.py
  const lines = raw.replace(/(?<!\S)(\S{8,2000}?)\1+(?!\S)/g, "$1").replace(/([?&][^=&?\s]*=[^&?\s]+=)(?=https?:\/\/)/gi, "$1 ")
    .split(/\s+|(?<=[\w\/,;|?&#%).…!~-]|==|[,;|]["'])(?=https?:\/\/)/i).map((s) => s.trim()).filter(Boolean);
  const bare = /^([a-z0-9-]+\.)+(com|net|org|vn|tv|co|io|me|be|gg|cc|cn|jp|kr|tw|ru|uk|us|fr|de|it|in|ly|gl|ms|to|fm|xyz|app|live|video|watch|site|link|info|news|online|social)\/\S/i;
  const matches = lines.filter((s) => /https?:\/\//i.test(s) || bare.test(s));
  return new Set(matches).size;
}

function updateInputMetrics() {
  const ta = $("urlInput");
  const raw = ta.value.trim();
  $("btnClearInput").classList.toggle("hidden", !raw);

  const cnt = countInputUrls(raw);
  const pill = $("urlCountPill");
  if (cnt > 1) {
    pill.textContent = `${cnt} link`;
    pill.classList.remove("hidden");
  } else {
    pill.classList.add("hidden");
  }
  // Measured last: the clear button takes room from the text. Up to max-height in step1.css
  ta.style.height = "auto";
  ta.style.height = `${ta.scrollHeight}px`;
  markNextButton();
}

// One blue button at a time: "Tải ngay" as a rule, "Bắt đầu tải" when clips wait and the box is empty
function markNextButton() {
  const startNext = !$("btnStartAll").classList.contains("hidden") && !$("urlInput").value.trim();
  [[$("btnStartAll"), startNext], [$("btnAddAndDownload"), !startNext]].forEach(([btn, next]) => {
    btn.classList.toggle("btn-primary", next);
    btn.classList.toggle("btn-secondary", !next);
  });
}

const QUEUE_FILTERS = {
  all: () => true,
  pending: (it) => ["pending", "reading", "downloading", "processing"].includes(it.status),
  done: (it) => it.status === "done",
  error: (it) => ["error", "cancelled"].includes(it.status),
};

function renderQueue() {
  const items = state.items;
  const total = items.length;
  const doneCnt = items.filter(QUEUE_FILTERS.done).length;
  const errCnt = items.filter(QUEUE_FILTERS.error).length;
  const openCnt = items.filter(QUEUE_FILTERS.pending).length;

  $("cntAll").textContent = String(total);
  $("cntPending").textContent = String(openCnt);
  $("cntDone").textContent = String(doneCnt);
  $("cntError").textContent = String(errCnt);

  const navBadge = $("navStep1Badge");
  navBadge.textContent = String(openCnt);
  navBadge.classList.toggle("hidden", openCnt === 0);

  $("btnStartAll").classList.toggle("hidden", state.isDownloading || !items.some((i) => i.status === "pending"));
  $("btnStopAll").classList.toggle("hidden", !state.isDownloading);
  $("btnRetryAll").classList.toggle("hidden", state.isDownloading || errCnt === 0);
  markNextButton();

  const reading = state.probingCount > 0;
  $("probeBanner").classList.toggle("hidden", !reading);
  $("queueHead").classList.toggle("hidden", total === 0 && !reading);
  $("queueFilterTabs").classList.toggle("hidden", total === 0);
  $("queueList").classList.toggle("hidden", total === 0);
  $("emptyState").classList.toggle("hidden", total > 0 || reading);

  if (total === 0) state.filter = "all"; // the filters are out of sight now
  document.querySelectorAll("#queueFilterTabs .mini-seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.filter === state.filter);
  });
  // The same button clears what the open tab shows
  const [kind, name] = { error: ["error", "lỗi"], pending: ["pending", "chờ"] }[state.filter] || ["done", "xong"];
  const clear = $("btnClearDone");
  clear.dataset.kind = kind;
  clear.textContent = `Dọn mục ${name}`;
  clear.classList.toggle("hidden", !items.some(kind === "pending" ? (it) => it.status === kind : QUEUE_FILTERS[kind]));
  const rows = items.filter(QUEUE_FILTERS[state.filter]).map((it) => [it.id, renderMediaCard(it)]);
  refill($("queueList"), rows.length ? rows : [["none", `<div class="empty-state"><p>Không có mục nào ở đây.</p></div>`]]);
}

// Numbers of a clip that is coming in
function downloadNumbers(item) {
  const pct = Math.max(0, Math.min(100, item.progress || 0));
  const known = (text) => (text && !/unknown/i.test(text) ? text : "");
  const speed = known(item.speed).replace(/ *([KMG]?)iB\/s/, " $1B/s"); // yt-dlp writes 5.21MiB/s
  const eta = known(item.eta);
  const rate = [speed, eta && `còn ${eta}`].filter(Boolean).join(" · ");
  return { pct, percent: `${Math.floor(pct)}%`, rate: rate || (pct ? "" : "Đang bắt đầu…") };
}

function renderMediaCard(item) {
  const ready = item.status === "done" && !!item.output_path;
  const failed = item.status === "error" || item.status === "cancelled";
  const now = downloadNumbers(item);

  const length = item.duration_text === "--:--" ? "" : item.duration_text;
  const kind = { mp3: "music", jpg: "image" }[item.quality] || "film";
  const look = kind === "image" ? "image" : "play"; // the sign on what opens it
  const thumb = `
      <div class="dl-thumb" ${ready ? `data-action="open" data-id="${item.id}" title="Mở file"` : ""}>
        ${item.status === "reading" ? `<span class="spinner"></span>` : icon(kind)}
        ${item.thumbnail_url ? `<img src="${escapeHtml(item.thumbnail_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" />` : ""}
        ${ready ? `<span class="dl-play">${icon(look)}</span>` : ""}
        ${length ? `<span class="dl-length">${escapeHtml(length)}</span>` : ""}
      </div>`;

  // One line about the clip: how far it is, or its state and what is known. If it failed, the reason stands there instead
  let about;
  if (item.status === "downloading") {
    about = `<p class="dl-about"><b class="dl-percent">${now.percent}</b><i class="progress-track"><i class="progress-fill" style="width:${now.pct}%"></i></i><span class="dl-rate">${escapeHtml(now.rate)}</span></p>`;
  } else if (item.status === "processing") {
    about = `<p class="dl-about"><b class="dl-percent">${STATUS_LABELS.processing}</b><i class="progress-track"><i class="progress-fill processing"></i></i></p>`;
  } else {
    const [look, sign] = { done: ["done", "ok"], error: ["error", "alert"], pending: ["", "clock"], cancelled: ["", "clock"] }[item.status] || ["", ""];
    const chip = `<span class="pill${look && ` pill-${look}`}">${sign && icon(sign)}${escapeHtml(STATUS_LABELS[item.status] || item.status)}</span>`;
    const parts = [];
    if (item.status === "error" && item.error_message) {
      // "Sentence for the user. (original words of yt-dlp)": those are in the tooltip and in the log
      parts.push(`<span class="dl-error" title="${escapeHtml(item.error_message)}">${escapeHtml(item.error_message.replace(/([.!?…]) \(.*\)$/s, "$1"))}</span>`);
    } else {
      const facts = [{ best: "MP4 tốt nhất", mp3: "MP3", jpg: "Ảnh" }[item.quality] || `${escapeHtml(item.quality)} MP4`];
      const subs = item.subtitle_paths || [];
      if (subs.length) facts.push(`${subs.length} phụ đề .SRT`);
      else if (item.status !== "done" && SUBTITLE_NAMES[item.subtitle_mode]) facts.push(SUBTITLE_NAMES[item.subtitle_mode]);
      if (item.uploader) facts.push(escapeHtml(item.uploader));
      if (item.subtitle_warning) parts.push(`<span class="pill pill-warn" title="Video đã tải xong, chỉ phụ đề là chưa tải được">${escapeHtml(item.subtitle_warning)}</span>`);
      parts.push(`<span>${facts.join(" · ")}</span>`);
    }
    about = `<p class="dl-about">${chip}${parts.join("")}</p>`;
  }

  let side = "";
  if (item.status !== "downloading" && item.status !== "processing") {
    const small = (action, sign, name) => `<button class="icon-btn" data-action="${action}" data-id="${item.id}" title="${name}" aria-label="${name}">${icon(sign)}</button>`;
    const main = (action, sign, name, look = "btn-soft") => `<button class="btn btn-sm ${look}" data-action="${action}" data-id="${item.id}">${icon(sign)}<span>${name}</span></button>`;
    side = `<div class="row-actions">
        ${ready ? main("open", look, "Mở") + main("reveal", "folder", "Thư mục", "btn-secondary") : ""}
        ${failed ? main("retry", "refresh", "Thử lại") : ""}
        ${ready ? "" : small("copy", "copy", "Copy link")}
        ${small("remove", "close", ready ? "Bỏ khỏi danh sách, file vẫn còn" : "Bỏ khỏi danh sách")}
      </div>`;
  }

  return `
    <article class="list-row media-card status-${item.status}" data-id="${item.id}" style="--v:${now.pct}%">
      ${thumb}
      <div class="row-text"><strong title="${escapeHtml(item.title)}">${escapeHtml(item.title)}</strong>${about}</div>
      ${side}
    </article>`;
}

async function handlePaste() {
  if (!api()) return;
  const text = await api().read_clipboard();
  if (!text || !text.trim()) {
    showToast("Chưa có gì để dán. Copy link trước đã.", "warn");
    return;
  }
  const ta = $("urlInput");
  const current = ta.value.trim();
  ta.value = current ? `${current}\n${text.trim()}` : text.trim();
  dropSameLinks();
  ta.focus();
}

// Ctrl + V too often, or two links to one clip that do not look alike: Python knows
async function dropSameLinks() {
  const ta = $("urlInput");
  const raw = ta.value;
  updateInputMetrics();
  const tidy = api() && (await api().tidy_links(raw));
  if (!tidy || !tidy.same || ta.value !== raw) return;
  ta.value = tidy.text;
  updateInputMetrics();
  showToast(`Đã bỏ bớt ${tidy.same} link trùng.`, "ok");
}

// links: from the home page; without them it takes what stands in the box
let adding = false; // the last links are still on their way: Python may be looking for its tools yet
async function handleEnqueue(autoStart, links = "") {
  if (!api() || adding) return;
  const ta = $("urlInput");
  const raw = links || ta.value.trim();
  if (!raw) {
    showToast("Dán link vào ô ở trên trước đã.", "warn");
    ta.focus();
    return;
  }
  const waiting = (on) => { adding = $("btnAddQueue").disabled = $("btnAddAndDownload").disabled = on; };
  waiting(true);
  const res = await api().enqueue_urls(raw, state.options, !!autoStart).finally(() => waiting(false));
  if (res && res.ok) {
    if (ta.value.trim() === raw) ta.value = "";
    updateInputMetrics();
    state.filter = "all"; // the new clips are to be seen
    renderQueue();
  } else if (res && res.error) {
    showToast(res.error, "err");
    if (links) ta.value = `${ta.value.trim()}\n${links}`.trim(); // links from the home page are not lost
    updateInputMetrics();
  }
}

/* =====================================================================
   STEP 2 — CLEANER FOR TEXT, PICTURES AND VIDEOS
   ===================================================================== */
const CLEANER_DESC = {
  text: "Dọn ký tự ẩn và kiểu chữ mà AI để lại.",
  image: "Xóa logo và thông tin ẩn trong ảnh AI.",
  video: "Xóa logo và thông tin ẩn trong video AI.",
};

function switchCleanerMode(mode) {
  state.cleanerMode = mode;
  document.querySelectorAll("#cleanerModeTabs .mode-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === mode);
  });
  $("lblCleanerDesc").textContent = CLEANER_DESC[mode];
  $("cleanerTextPanel").classList.toggle("hidden", mode !== "text");
  $("cleanerImagePanel").classList.toggle("hidden", mode !== "image");
  $("cleanerVideoPanel").classList.toggle("hidden", mode !== "video");
}

/* --- 2A: text --- */
let _textDebounceTimer = null;
let _textRunNo = 0;

// What a text can hold: its category and count in the answer of Python, the switch that removes it, its name
const TEXT_TRACES = [
  { cat: "invisible", stat: "invisible", opt: "remove_invisible", name: "ký tự ẩn" },
  { cat: "space", stat: "spaces", opt: "normalize_spaces", name: "khoảng trắng lạ" },
  { cat: "homoglyph", stat: "homoglyphs", opt: "fix_homoglyphs", name: "chữ giả dạng" },
  { cat: "typography", stat: "typography", opt: "normalize_typography", name: "dấu câu kiểu AI" },
  { cat: "markdown", stat: "markdown", opt: "strip_markdown", name: "ký hiệu Markdown" },
];

function renderTextOptions() {
  const o = state.textOptions;
  $("txtOptInvisible").classList.toggle("active", !!o.remove_invisible);
  $("txtOptSpaces").classList.toggle("active", !!o.normalize_spaces);
  $("txtOptHomoglyph").classList.toggle("active", !!o.fix_homoglyphs);
  $("txtOptTypo").classList.toggle("active", !!o.normalize_typography);
  $("txtOptMarkdown").classList.toggle("active", !!o.strip_markdown);
  $("txtOptWhitespace").classList.toggle("active", !!o.clean_whitespace);
}

function scheduleTextClean() {
  clearTimeout(_textDebounceTimer);
  _textDebounceTimer = setTimeout(runTextClean, 140);
}

async function runTextClean() {
  const no = ++_textRunNo;
  const raw = $("txtRawInput").value;
  $("cleanerTextPanel").dataset.state = raw ? "ready" : "empty";
  $("btnTxtPaste").className = `btn btn-sm ${raw ? "btn-secondary" : "btn-primary"}`;
  $("txtSrcCount").textContent = `${raw.length.toLocaleString("vi-VN")} ký tự`;
  if (!raw) {
    state.textLastResult = null;
    $("txtCleanOutput").value = "";
    $("txtIssuesStrip").classList.add("hidden");
    setTextLeftView("edit");
    return;
  }

  if (!api()) return;
  const res = await api().clean_ai_text_api(raw, state.textOptions);
  if (no !== _textRunNo) return; // typed on, or another switch
  state.textLastResult = res;

  $("txtCleanOutput").value = res.cleaned_text || "";
  $("btnTxtCopy").disabled = !res.cleaned_text;
  $("btnTxtSaveFile").disabled = !res.cleaned_text;

  // Traces whose switch is off are found as well, but stay in the text
  const found = TEXT_TRACES.map((t) => {
    const kinds = (res.details || []).filter((d) => d.category === t.cat);
    const count = kinds.reduce((n, d) => n + d.count, 0) || (res.stats || {})[t.stat] || 0;
    return { ...t, count, kept: !state.textOptions[t.opt], title: kinds.map((d) => `${d.code} ${d.name}: ${d.count}`).join("\n") };
  }).filter((t) => t.count);
  const removed = found.reduce((n, t) => n + (t.kept ? 0 : t.count), 0);
  $("txtSummary").textContent = removed ? `Đã dọn ${removed.toLocaleString("vi-VN")} chỗ` : found.length ? "Chưa dọn gì" : "Không thấy dấu vết nào";

  $("txtIssuesStrip").classList.toggle("hidden", !found.length);
  $("txtIssuesPills").innerHTML = found
    .map((t) => `<span class="pill" title="${escapeHtml(t.title)}"><i class="wm-key ${t.cat}"></i>${t.count} ${t.name}${t.kept ? ", giữ lại" : ""}</span>`)
    .join("");

  let html = (res.annotated || [])
    .map((s) => (s.t === "mark" ? `<span class="wm-mark ${escapeHtml(s.k)}" title="${escapeHtml(s.n)}">${escapeHtml(s.v)}</span>` : escapeHtml(s.v)))
    .join("");
  if (res.annotated_truncated) {
    html += `<p class="note">Ở đây chỉ hiện 12.000 ký tự đầu. Bản đã làm sạch vẫn đủ cả bài.</p>`;
  }
  $("txtInspectView").innerHTML = html;
}

async function openTextFile(path = "") {
  if (!api()) return;
  const res = await api().load_text_file(path);
  if (res && res.ok) {
    state.textLoadedName = res.name || "";
    $("txtRawInput").value = res.content || "";
    setTextLeftView("edit");
    await runTextClean();
    showToast(`Đã mở ${res.name}`, "ok");
  } else if (res && res.error) {
    showToast(res.error, "err");
  }
}

FILE_OPENERS[2] = (files) => {
  const [{ kind }] = files;
  const paths = files.filter((f) => f.kind === kind).map((f) => f.path); // pictures or videos, not both at once
  const isText = kind === "text" || kind === "data";
  switchCleanerMode(isText ? "text" : kind);
  return isText ? openTextFile(paths[0]) : kind === "image" ? handlePickImages(paths) : handlePickVideos(paths);
};

function setTextLeftView(view) {
  state.textLeftView = view;
  document.querySelectorAll("#txtLeftViewSeg .mini-seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === view);
  });
  $("txtRawInput").classList.toggle("hidden", view !== "edit");
  $("txtInspectView").classList.toggle("hidden", view !== "inspect");
}

/* --- What pictures and videos share --- */
function formatBytes(b) {
  if (!b) return "0 B";
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  return `${(b / 1024 / 1024).toFixed(2)} MB`;
}

// The line above the picture: what is running, how it ended, and the file that was made
function cleanerStrip(id, text, { running = false, progress = 0, ok = false, file = "" } = {}) {
  const box = $(id);
  box.className = `strip${ok ? " done" : ""}${running ? "" : " ended"}${running || ok || /^Đã dừng/.test(text) ? "" : " failed"}`;
  box.dataset.file = file;
  const label = box.querySelector(".strip-text");
  label.textContent = text;
  label.title = text;
  box.querySelector(".progress-fill").style.width = `${Math.max(0, Math.min(100, progress))}%`;
  const shown = { reveal: !!file, open: !!file, stop: running, close: !running };
  box.querySelectorAll("[data-strip]").forEach((b) => b.classList.toggle("hidden", !shown[b.dataset.strip]));
}

// Another file: what the line said about the one before goes, unless it is still running
function hideEndedStrip(id) {
  if ($(id).classList.contains("ended")) $(id).classList.add("hidden");
}

// Several files: one button for each below the picture, and one that cleans them all
function renderFileChips(boxId, batchId, files, active, unit) {
  const many = files.length > 1;
  $(boxId).classList.toggle("hidden", !many);
  $(batchId).classList.toggle("hidden", !many);
  $(batchId).textContent = `Làm sạch cả ${files.length} ${unit}`;
  refill($(boxId), !many ? "" : files
    .map((f, i) => {
      const hidden = f.metadata_count > 0;
      return `<button class="wm-file ${i === active ? "active" : ""}" data-idx="${i}" title="${escapeHtml(f.path)}${hidden ? "\nCó thông tin ẩn" : ""}">${hidden ? `<span class="dot warn"></span>` : ""}<span>${escapeHtml(f.name)}</span></button>`;
    })
    .join(""));
}

// What is hidden in the file: its C2PA certificate first, then every other tag
function renderHiddenInfo(id, info) {
  const c2pa = info.c2pa_summary;
  const rows = !c2pa ? [] : [
    ["Công cụ AI", [c2pa.agent, c2pa.model].filter(Boolean).join(" · ")],
    ["Ký bởi", c2pa.issuer],
    ["Nhãn mà Facebook quét", c2pa.source_type],
    ["Tạo lúc", c2pa.created_at],
    ["Watermark ẩn", c2pa.has_unbound_watermark ? "c2pa.watermarked.unbound" : ""],
    ["Chứng thư C2PA", c2pa.chunk],
  ].filter((r) => r[1]).map(([key, value]) => ({ key, value, source: "C2PA" }));
  const tags = (info.metadata_tags || []).filter((t) => !c2pa || t.source !== "C2PA");
  const names = tags.filter((t) => t.source === "AI/Provenance").map((t) => t.key); // their value is only "found"
  tags.filter((t) => t.source !== "AI/Provenance").forEach((t) => {
    if (!rows.some((r) => r.key === t.key && r.value === t.value)) rows.push(t); // picture and sound often say the same
  });
  const count = rows.length + names.length;
  if (names.length) rows.push({ key: "Dấu hiệu của AI trong file", value: names.join(", "), source: "AI/Provenance" });

  const note = count
    ? "Bỏ hết khi lưu."
    : info.from_clipboard_bitmap
      ? "Ảnh copy trên web thường đã mất thông tin ẩn. Muốn xem đủ thì chọn thẳng file ảnh."
      : "";
  $(id).innerHTML = `
    <div class="insp-title"><span>Thông tin ẩn</span><span class="pill ${count ? "pill-warn" : "pill-done"}">${count ? `${count} mục` : "Không có"}</span></div>
    ${note ? `<p class="wm-note">${note}</p>` : ""}
    ${rows.map((r) => `<div class="wm-tag-row" title="${escapeHtml(`${r.source}: ${r.value}`)}"><span>${escapeHtml(r.key)}</span><p>${escapeHtml(r.value)}</p></div>`).join("")}`;
}

// The picture as large as its stage allows, never larger than it is, with the canvas exactly over it
function fitToStage(img, canvas, stage) {
  if (!img.naturalWidth || !stage.clientWidth) return false; // nothing loaded, or not on show
  const maxW = Math.max(120, stage.clientWidth - 28);
  const maxH = Math.max(120, stage.clientHeight - 28);
  const scale = Math.min(maxW / img.naturalWidth, maxH / img.naturalHeight, 1);
  canvas.width = Math.max(60, Math.round(img.naturalWidth * scale));
  canvas.height = Math.max(60, Math.round(img.naturalHeight * scale));
  img.style.width = `${canvas.width}px`;
  img.style.height = `${canvas.height}px`;
  return true;
}

// Where the mouse is, in parts of the picture (0 to 1): this holds at every size
function pointOnPicture(canvas, e) {
  const r = canvas.getBoundingClientRect();
  const part = (v) => Math.max(0, Math.min(1, v));
  return { x: part((e.clientX - r.left) / r.width), y: part((e.clientY - r.top) / r.height) };
}

function drawRegion(ctx, x, y, w, h) {
  ctx.save();
  ctx.fillStyle = "rgba(255, 59, 92, 0.36)";
  ctx.fillRect(x, y, w, h);
  ctx.strokeStyle = "rgba(255, 120, 145, 0.96)";
  ctx.lineWidth = 2;
  ctx.setLineDash([6, 4]);
  ctx.strokeRect(x + 1, y + 1, Math.max(1, w - 2), Math.max(1, h - 2));
  ctx.restore();
}

function cornerRegion(W, H, corner, bw, bh) {
  return [corner.endsWith("right") ? W - bw : 0, corner.startsWith("bottom") ? H - bh : 0, bw, bh];
}

// Before and after lie over each other: the line between them follows the mouse
function bindCompare(overlay) {
  const move = (e) => {
    const r = overlay.getBoundingClientRect();
    setCompareSplit(overlay, ((e.clientX - r.left) / r.width) * 100);
  };
  overlay.addEventListener("pointerdown", (e) => {
    overlay.setPointerCapture(e.pointerId);
    move(e);
  });
  overlay.addEventListener("pointermove", (e) => {
    if (overlay.hasPointerCapture(e.pointerId)) move(e);
  });
}

function setCompareSplit(overlay, pct) {
  overlay.style.setProperty("--split", `${Math.max(2, Math.min(98, pct))}%`);
}

// A button that waits for Python: it keeps its width and turns a wheel
async function whileBusy(id, work) {
  const btn = $(id);
  btn.disabled = true;
  btn.classList.add("wm-busy");
  try {
    return await work();
  } finally {
    btn.disabled = false;
    btn.classList.remove("wm-busy");
  }
}

/* --- 2B: pictures --- */
let _stroke = null; // what is being drawn right now
let _imageEditNo = 0; // goes up with every change: a preview that arrives later is out of date

// Word for word the summary that Python sends as a toast, so that it is not said twice
const batchImagesText = (count, errors) => `Đã làm sạch ${count}/${count + errors} ảnh${errors ? `, ${errors} ảnh lỗi. Xem Nhật ký.` : "."}`;

function renderImageOptions() {
  const io = state.imageOptions;
  const corner = io.corner_preset || "none";
  $("lblImgOutDir").textContent = state.cleanerOutDir;
  $("btnChooseImgDir").title = `Đổi thư mục lưu:\n${state.cleanerOutDir}`;
  $("selImgFormat").value = io.out_format;

  document.querySelectorAll("#segInpaintMode .seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.value === io.inpaint_mode);
  });
  document.querySelectorAll("#cornerGrid .seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.corner === corner);
  });
  $("btnCornerNone").classList.toggle("hidden", corner === "none");
  $("cornerSizeRow").classList.toggle("hidden", corner === "none");

  const pctInt = Math.round((io.corner_size_pct || 0.14) * 100);
  $("rngCornerSize").value = String(pctInt);
  $("lblCornerSize").textContent = `${pctInt}%`;
  $("togRefineLogo").classList.toggle("active", !!io.refine_logo);
  $("togPixelHygiene").classList.toggle("active", !!io.pixel_hygiene);
  renderImageTools();
}

// The row above the picture: the tools to draw with, or while comparing the way back to them
function renderImageTools() {
  const comparing = state.compareMode;
  const painted = state.maskStrokes.length > 0;
  const marked = painted || (state.imageOptions.corner_preset || "none") !== "none";
  document.querySelectorAll("#segDrawTool .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.tool === state.drawTool));
  $("segDrawTool").classList.toggle("hidden", comparing);
  $("brushSizeWrap").classList.toggle("hidden", comparing || state.drawTool !== "brush");
  $("btnMaskUndo").classList.toggle("hidden", comparing || !painted);
  $("btnMaskClear").classList.toggle("hidden", comparing || !marked);
  $("lblImgHint").textContent = comparing
    ? marked ? "Kéo vạch giữa để so trước và sau." : "Chưa chọn chỗ cần xóa nên hai bên giống nhau."
    : marked ? "" : state.drawTool === "brush" ? "Tô lên chỗ cần xóa." : "Kéo khung lên chỗ cần xóa.";
  const btn = $("btnToggleCompare");
  btn.classList.toggle("hidden", !state.previewCleanUrl);
  btn.textContent = comparing ? "Vẽ tiếp" : "So sánh";
}

async function saveImageOptions() {
  renderImageOptions();
  if (api()) await api().save_cleaner_options("image_options", state.imageOptions);
}

// Another region or another way to remove it: the preview made before no longer shows what will be saved
function imageEdited() {
  _imageEditNo++;
  state.previewCleanUrl = "";
  setCompareMode(false);
  drawMask();
}

function currentImage() {
  if (state.activeImageIdx < 0 || state.activeImageIdx >= state.imageFiles.length) return null;
  return state.imageFiles[state.activeImageIdx];
}

function setCompareMode(enabled) {
  state.compareMode = !!enabled && !!state.previewCleanUrl;
  $("compareOverlay").classList.toggle("hidden", !state.compareMode);
  $("maskCanvas").classList.toggle("hidden", state.compareMode);
  renderImageTools();
}

function syncCanvasSizeToImage() {
  if (fitToStage($("stageBaseImg"), $("maskCanvas"), $("stageViewport"))) drawMask();
}

// What was painted, or else the chosen corner
function drawMask() {
  const canvas = $("maskCanvas");
  const ctx = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  const io = state.imageOptions;
  if (!state.maskStrokes.length) {
    if (!io.corner_preset || io.corner_preset === "none") return;
    const pct = io.corner_size_pct || 0.14;
    drawRegion(ctx, ...cornerRegion(W, H, io.corner_preset, Math.max(18, Math.round(W * pct)), Math.max(16, Math.round(H * pct * 0.82))));
    return;
  }
  ctx.strokeStyle = "rgba(255, 59, 92, 0.55)";
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  state.maskStrokes.forEach(({ tool, size, points }) => {
    const [a] = points;
    const b = points[points.length - 1];
    if (tool === "box") {
      drawRegion(ctx, Math.min(a.x, b.x) * W, Math.min(a.y, b.y) * H, Math.abs(b.x - a.x) * W, Math.abs(b.y - a.y) * H);
      return;
    }
    ctx.lineWidth = size * W;
    ctx.beginPath();
    ctx.moveTo(a.x * W, a.y * H);
    points.forEach((p) => ctx.lineTo(p.x * W + 0.01, p.y * H)); // a mere click is a dot
    ctx.stroke();
  });
}

function bindCanvasDrawing() {
  const canvas = $("maskCanvas");

  canvas.addEventListener("pointerdown", (e) => {
    if (!currentImage() || state.compareMode || e.button) return;
    canvas.setPointerCapture(e.pointerId);
    state.imageOptions.corner_preset = "none"; // painted by hand instead
    renderImageOptions();
    _stroke = { tool: state.drawTool, size: state.brushSize / canvas.clientWidth, points: [pointOnPicture(canvas, e)] };
    state.maskStrokes.push(_stroke);
    imageEdited();
  });

  canvas.addEventListener("pointermove", (e) => {
    if (!_stroke) return;
    const at = pointOnPicture(canvas, e);
    if (_stroke.tool === "box") _stroke.points[1] = at;
    else _stroke.points.push(at);
    drawMask();
  });

  const endDraw = () => {
    if (!_stroke) return;
    const [a, b = a] = _stroke.points;
    const tiny = Math.abs(b.x - a.x) * canvas.width < 4 || Math.abs(b.y - a.y) * canvas.height < 4;
    if (_stroke.tool === "box" && tiny) state.maskStrokes.pop(); // a click, not a frame
    _stroke = null;
    renderImageTools();
    drawMask();
  };
  canvas.addEventListener("pointerup", endDraw);
  canvas.addEventListener("pointercancel", endDraw);

  bindCompare($("compareOverlay"));
}

async function openImages(files) {
  state.imageFiles = files;
  await selectActiveImage(0);
}

async function selectActiveImage(idx) {
  if (idx < 0 || idx >= state.imageFiles.length) return;
  state.activeImageIdx = idx;
  state.maskStrokes = []; // they belong to the picture before
  imageEdited();
  renderFileChips("imgFilmstrip", "btnBatchCleanImages", state.imageFiles, idx, "ảnh");
  let info = state.imageFiles[idx];
  if (!info.preview_url && api()) {
    setStatus(`Đang mở ${info.name}…`, true);
    $("stageViewport").classList.add("wm-wait");
    const loaded = await api().load_image_info(info.path);
    setStatus("Sẵn sàng");
    if (state.imageFiles[state.activeImageIdx] !== info) return; // another one was chosen meanwhile
    if (loaded && loaded.ok) {
      info = loaded.image;
      state.imageFiles[idx] = info;
    } else {
      showToast((loaded && loaded.error) || `Không mở được ${info.name}.`, "err");
    }
  }

  $("cleanerImagePanel").dataset.state = "ready";
  $("lblImgName").textContent = info.name;
  $("lblImgName").title = info.path;
  $("lblImgInfo").textContent = `${info.width}×${info.height} · ${info.format} · ${formatBytes(info.size_bytes)}`;
  hideEndedStrip("imgStrip");
  renderHiddenInfo("imgHidden", info);

  state.maskStrokes = []; // painted while the new picture was on its way
  imageEdited();
  $("stageViewport").classList.remove("wm-wait");
  $("stageBaseImg").src = info.preview_url || "";
  $("stageBeforeImg").src = info.preview_url || "";
}

function buildImageProcessPayload() {
  const info = currentImage();
  if (!info) return null;
  const painted = state.maskStrokes.length > 0;
  return {
    path: info.path,
    mask_data_url: painted ? $("maskCanvas").toDataURL("image/png") : "",
    corner_preset: painted ? "none" : state.imageOptions.corner_preset,
    corner_size_pct: state.imageOptions.corner_size_pct,
    inpaint_mode: state.imageOptions.inpaint_mode,
    refine_logo: state.imageOptions.refine_logo,
    pixel_hygiene: state.imageOptions.pixel_hygiene,
    out_format: state.imageOptions.out_format,
    output_dir: state.cleanerOutDir,
  };
}

// paths: files that were dropped; without them Windows asks for some
async function handlePickImages(paths = []) {
  if (!api()) return;
  const res = await api().pick_images(paths);
  if (res && res.ok && res.files && res.files.length) await openImages(res.files);
  else if (res && res.error) showToast(res.error, "err");
}

async function handlePasteImage() {
  if (!api()) return;
  const res = await api().paste_image_from_clipboard();
  if (res && res.ok && res.files && res.files.length) await openImages(res.files);
  else showToast((res && res.error) || "Chưa có ảnh nào được copy.", "warn");
}

function showCleanImage(url) {
  state.previewCleanUrl = url;
  $("stageCleanImg").src = url;
  setCompareMode(true);
}

async function handlePreviewCleanImage() {
  const payload = buildImageProcessPayload();
  if (!payload || !api()) return;
  const no = _imageEditNo;
  setStatus("Đang tạo bản xem trước…", true);
  const res = await whileBusy("btnPreviewClean", () => api().preview_clean_image(payload));
  setStatus("Sẵn sàng");
  if (no !== _imageEditNo) return;
  if (res && res.ok && res.preview_url) {
    setCompareSplit($("compareOverlay"), 50);
    showCleanImage(res.preview_url);
  } else {
    showToast((res && res.error) || "Không xử lý được ảnh này.", "err");
  }
}

async function handleSaveCleanImage() {
  const payload = buildImageProcessPayload();
  if (!payload || !api()) return;
  const no = _imageEditNo;
  setStatus("Đang lưu ảnh sạch…", true);
  const res = await whileBusy("btnSaveCleanImage", () => api().save_cleaned_image(payload));
  if (res && res.ok) {
    if (res.preview_url && no === _imageEditNo) showCleanImage(res.preview_url);
    cleanerStrip("imgStrip", `Đã lưu ${res.output_name}`, { ok: true, file: res.output_path });
  } else {
    setStatus("Chưa lưu được ảnh");
    showToast((res && res.error) || "Không lưu được ảnh này.", "err");
  }
}

async function handleBatchCleanImages() {
  if (!api() || state.imageFiles.length < 2) return;
  const paths = state.imageFiles.map((f) => f.path);
  // What was painted by hand counts for the picture that is shown, the corner for all of them
  const payload = { ...buildImageProcessPayload(), mask_path: currentImage().path, corner_preset: state.imageOptions.corner_preset };
  $("btnBatchCleanImages").disabled = true; // until "batch_image_done"
  cleanerStrip("imgStrip", `Đang làm sạch ${paths.length} ảnh…`, { running: true });
  const res = await api().batch_clean_images(paths, payload);
  if (res && res.ok) return;
  $("btnBatchCleanImages").disabled = false;
  cleanerStrip("imgStrip", (res && res.error) || "Không làm sạch được các ảnh này.");
}

/* --- 2C: videos --- */
let _vidDrag = null; // the frame that is being pulled open
let _videoEditNo = 0; // as with the pictures
let _vidSeekTimer = null;

// How a run ended. One video: word for word the toast that Python sends next, so that it is not said twice
function videoDoneText(ok, event) {
  const { videoBatch: batch, videoStopped: stopped } = state;
  if (batch && !stopped && event.text) return event.text;
  if (ok && batch) return stopped ? "Đã dừng. Các video làm xong trước đó nằm trong thư mục lưu." : "Đã làm xong, các video sạch nằm trong thư mục lưu.";
  if (ok) return `Đã lưu ${event.output_name}`;
  if (stopped) return "Đã dừng.";
  return batch ? "Chưa làm được video nào, xem Nhật ký để biết lý do." : `Không làm được video này: ${event.error || "không rõ lý do"}`;
}

function formatTimeSec(sec) {
  const total = Math.max(0, Math.round(sec || 0));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function currentVideo() {
  if (state.activeVideoIdx < 0 || state.activeVideoIdx >= state.videoFiles.length) return null;
  return state.videoFiles[state.activeVideoIdx];
}

const isVidCrop = () => state.videoOptions.removal_mode.startsWith("crop_");

function renderVideoOptions() {
  const vo = state.videoOptions;
  const corner = vo.corner_preset || "none";
  $("lblVidOutDir").textContent = state.cleanerOutDir;
  $("btnChooseVidDir").title = `Đổi thư mục lưu:\n${state.cleanerOutDir}`;

  document.querySelectorAll("#vidModeGrid .seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.vmode === vo.removal_mode);
  });
  $("vidCropRow").classList.toggle("hidden", !isVidCrop());
  $("vidCornerSection").classList.toggle("hidden", isVidCrop());

  document.querySelectorAll("#vidCornerGrid .seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.corner === corner);
  });
  $("btnVidCornerNone").classList.toggle("hidden", corner === "none");
  $("vidCornerSizes").classList.toggle("hidden", corner === "none");

  const wPct = Math.round((vo.corner_w_pct || 0.2) * 100);
  const hPct = Math.round((vo.corner_h_pct || 0.11) * 100);
  const cPct = Math.round((vo.crop_pct || 0.1) * 100);
  $("rngVidCornerW").value = String(wPct);
  $("lblVidCornerW").textContent = `${wPct}%`;
  $("rngVidCornerH").value = String(hPct);
  $("lblVidCornerH").textContent = `${hPct}%`;
  $("rngVidCropPct").value = String(cPct);
  $("lblVidCropPct").textContent = `${cPct}%`;
  $("togVidForceReencode").classList.toggle("active", !!vo.force_reencode);
  renderVideoTools();
  redrawVidOverlay();
}

// The row above the picture: what to do or what was marked, and while comparing the way back
function renderVideoTools() {
  const comparing = state.videoCompareMode;
  const boxes = state.videoBoxes.length;
  const cornerOn = (state.videoOptions.corner_preset || "none") !== "none";
  const marked = isVidCrop() || boxes > 0 || cornerOn;
  $("btnVidUndoBox").classList.toggle("hidden", comparing || isVidCrop() || !boxes);
  $("btnVidClearBox").classList.toggle("hidden", comparing || isVidCrop() || !(boxes || cornerOn));
  $("lblVidHint").textContent = comparing
    ? marked ? "Kéo vạch giữa để so trước và sau." : "Chưa chọn chỗ cần xóa nên hai bên giống nhau."
    : isVidCrop() ? "Dải màu đỏ sẽ bị cắt bỏ."
      : boxes ? `Đã khoanh ${boxes} chỗ, khoanh thêm cũng được.`
        : cornerOn ? `Vùng màu đỏ sẽ được ${state.videoOptions.removal_mode === "blur" ? "làm mờ" : "xóa"}.`
          : "Kéo chuột trên hình để khoanh logo.";
  const btn = $("btnVidToggleCompare");
  btn.classList.toggle("hidden", !state.videoPreviewCleanUrl);
  btn.textContent = comparing ? "Vẽ tiếp" : "So sánh";
}

function renderVideoButtons() {
  $("btnVidExport").disabled = state.videoRunning;
  $("btnVidBatchExport").disabled = state.videoRunning;
}

async function saveVideoOptions() {
  renderVideoOptions();
  if (api()) await api().save_cleaner_options("video_options", state.videoOptions);
}

// Another region, another way to remove it or another moment: the preview made before no longer fits
function videoEdited() {
  _videoEditNo++;
  state.videoPreviewCleanUrl = "";
  setVidCompareMode(false);
  redrawVidOverlay();
}

function setVidCompareMode(enabled) {
  state.videoCompareMode = !!enabled && !!state.videoPreviewCleanUrl;
  $("vidCompareOverlay").classList.toggle("hidden", !state.videoCompareMode);
  $("vidMaskCanvas").classList.toggle("hidden", state.videoCompareMode);
  renderVideoTools();
}

function syncVidCanvasSize() {
  if (fitToStage($("vidStageBaseImg"), $("vidMaskCanvas"), $("vidStageViewport"))) redrawVidOverlay();
}

function redrawVidOverlay() {
  const canvas = $("vidMaskCanvas");
  const ctx = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  const vo = state.videoOptions;

  if (isVidCrop()) {
    const cut = Math.round(H * (vo.crop_pct || 0.1));
    drawRegion(ctx, 0, vo.removal_mode === "crop_bottom" ? H - cut : 0, W, cut);
    return;
  }
  if (state.videoBoxes.length || _vidDrag) {
    [...state.videoBoxes, ...(_vidDrag ? [boxOf(_vidDrag)] : [])].forEach((b) => drawRegion(ctx, b.x * W, b.y * H, b.w * W, b.h * H));
  } else if (vo.corner_preset && vo.corner_preset !== "none") {
    drawRegion(ctx, ...cornerRegion(W, H, vo.corner_preset, Math.max(16, Math.round(W * (vo.corner_w_pct || 0.2))), Math.max(14, Math.round(H * (vo.corner_h_pct || 0.11)))));
  }
}

const boxOf = ({ a, b }) => ({ x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), w: Math.abs(b.x - a.x), h: Math.abs(b.y - a.y) });

function bindVidCanvasDrawing() {
  const canvas = $("vidMaskCanvas");

  canvas.addEventListener("pointerdown", (e) => {
    if (!currentVideo() || state.videoCompareMode || e.button) return;
    canvas.setPointerCapture(e.pointerId);
    if (isVidCrop()) state.videoOptions.removal_mode = "delogo";
    state.videoOptions.corner_preset = "none"; // marked by hand instead
    const at = pointOnPicture(canvas, e);
    _vidDrag = { a: at, b: at };
    videoEdited();
    renderVideoOptions();
  });

  canvas.addEventListener("pointermove", (e) => {
    if (!_vidDrag) return;
    _vidDrag.b = pointOnPicture(canvas, e);
    redrawVidOverlay();
  });

  const finishDrag = () => {
    if (!_vidDrag) return;
    const box = boxOf(_vidDrag);
    _vidDrag = null;
    if (box.w * canvas.width >= 8 && box.h * canvas.height >= 8) state.videoBoxes.push(box);
    renderVideoOptions();
  };
  canvas.addEventListener("pointerup", finishDrag);
  canvas.addEventListener("pointercancel", finishDrag);

  bindCompare($("vidCompareOverlay"));
}

async function openVideos(files) {
  state.videoFiles = files;
  state.videoBoxes = [];
  await selectActiveVideo(0);
}

async function selectActiveVideo(idx) {
  if (idx < 0 || idx >= state.videoFiles.length) return;
  state.activeVideoIdx = idx;
  renderFileChips("vidFilmstrip", "btnVidBatchExport", state.videoFiles, idx, "video");
  let info = state.videoFiles[idx];
  if (!info.preview_url && api()) {
    setStatus(`Đang mở ${info.name}…`, true);
    $("vidStageViewport").classList.add("wm-wait");
    const loaded = await api().load_video_info(info.path);
    setStatus("Sẵn sàng");
    if (state.videoFiles[state.activeVideoIdx] !== info) return; // another one was chosen meanwhile
    if (loaded && loaded.ok) {
      info = loaded.video;
      state.videoFiles[idx] = info;
    } else {
      showToast((loaded && loaded.error) || `Không mở được ${info.name}.`, "err");
    }
  }

  $("cleanerVideoPanel").dataset.state = "ready";
  $("lblVidName").textContent = info.name;
  $("lblVidName").title = info.path;
  $("lblVidInfo").textContent = `${info.width}×${info.height} · ${info.duration_text} · ${info.fps} fps · ${info.v_codec} · ${formatBytes(info.size_bytes)}`;

  state.videoCurTime = info.preview_time || 0;
  $("rngVidTime").max = String(Math.max(0.1, info.duration || 1));
  $("rngVidTime").value = String(state.videoCurTime);
  $("lblVidCurTime").textContent = formatTimeSec(state.videoCurTime);
  $("lblVidDurTime").textContent = info.duration_text || "0:00";

  hideEndedStrip("vidStrip");
  renderHiddenInfo("vidHidden", info);
  renderVideoButtons();
  videoEdited();
  renderVideoOptions();
  showVideoFrame(info.preview_url || "");
}

function showVideoFrame(url) {
  $("vidStageViewport").classList.remove("wm-wait");
  $("vidStageBaseImg").src = url;
  $("vidStageBeforeImg").src = url;
}

function buildVideoPayload() {
  const info = currentVideo();
  if (!info) return null;
  return {
    path: info.path,
    width: info.width,
    height: info.height,
    duration: info.duration,
    has_audio: info.has_audio,
    time_sec: state.videoCurTime,
    boxes: state.videoBoxes,
    corner_preset: state.videoBoxes.length > 0 ? "none" : state.videoOptions.corner_preset,
    corner_w_pct: state.videoOptions.corner_w_pct,
    corner_h_pct: state.videoOptions.corner_h_pct,
    removal_mode: state.videoOptions.removal_mode,
    crop_pct: state.videoOptions.crop_pct,
    force_reencode: state.videoOptions.force_reencode,
    output_dir: state.cleanerOutDir,
  };
}

async function handlePickVideos(paths = []) {
  if (!api()) return;
  const res = await api().pick_videos(paths);
  if (res && res.ok && res.files && res.files.length) await openVideos(res.files);
  else if (res && res.error) showToast(res.error, "err");
}

async function handlePasteVideo() {
  if (!api()) return;
  const res = await api().paste_video_from_clipboard();
  if (res && res.ok && res.files && res.files.length) await openVideos(res.files);
  else showToast((res && res.error) || "Chưa có file video nào được copy.", "warn");
}

async function handlePreviewVideoFrame() {
  const payload = buildVideoPayload();
  if (!payload || !api()) return;
  const no = _videoEditNo;
  setStatus("Đang tạo bản xem trước…", true);
  const res = await whileBusy("btnVidPreview", () => api().preview_clean_video_frame(payload));
  setStatus("Sẵn sàng");
  if (no !== _videoEditNo || state.videoCurTime !== payload.time_sec) return;
  if (res && res.ok && res.preview_url) {
    state.videoPreviewCleanUrl = res.preview_url;
    $("vidStageCleanImg").src = res.preview_url;
    $("vidCompareOverlay").dataset.cut = isVidCrop() ? payload.removal_mode : "";
    setCompareSplit($("vidCompareOverlay"), 50);
    setVidCompareMode(true);
  } else {
    showToast((res && res.error) || "Không tạo được bản xem trước.", "err");
  }
}

async function handleExportCleanVideo() {
  const payload = buildVideoPayload();
  if (!payload || !api()) return;
  state.videoStopped = false;
  const res = await api().export_clean_video(payload);
  if (res && !res.ok && res.error) {
    showToast(res.error, "err");
  }
}

async function handleBatchCleanVideos() {
  if (!api() || state.videoFiles.length < 2) return;
  const paths = state.videoFiles.map((f) => f.path);
  const payload = {
    boxes: state.videoBoxes,
    corner_preset: state.videoBoxes.length > 0 ? "none" : state.videoOptions.corner_preset,
    corner_w_pct: state.videoOptions.corner_w_pct,
    corner_h_pct: state.videoOptions.corner_h_pct,
    removal_mode: state.videoOptions.removal_mode,
    crop_pct: state.videoOptions.crop_pct,
    force_reencode: state.videoOptions.force_reencode,
    output_dir: state.cleanerOutDir,
  };
  state.videoBatch = true;
  state.videoStopped = false;
  const res = await api().batch_clean_videos(paths, payload);
  if (res && !res.ok) {
    state.videoBatch = false;
    if (res.error) showToast(res.error, "err");
  }
}

/* =====================================================================
   STEP 3 — FILE CONVERTER
   ===================================================================== */
const CONV_STATUS_LABELS = {
  pending: "Chờ",
  converting: "Đang chuyển",
  done: "Xong",
  error: "Lỗi",
  cancelled: "Đã dừng",
};

function renderConverterOptions() {
  const co = state.convOptions;
  $("lblConvOutDir").textContent = co.output_dir;
  $("btnChooseConvDir").title = `Đổi thư mục lưu\n${co.output_dir}`;
  if ($("inpConvPageRange").value !== (co.page_range || "")) {
    $("inpConvPageRange").value = co.page_range || "";
  }
  document.querySelectorAll("#segConvPptxMode .seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.value === co.pptx_mode);
  });
  document.querySelectorAll("#segConvDpi .seg-btn").forEach((b) => {
    b.classList.toggle("active", parseInt(b.dataset.value, 10) === Number(co.dpi));
  });
  $("togConvMergeMulti").classList.toggle("active", !!co.merge_multi);
}

async function saveConverterOptions() {
  renderConverterOptions();
  renderConverterQueue();
  if (api()) await api().save_converter_options(state.convOptions);
}

function renderConverterQueue() {
  const items = state.convItems;
  const total = items.length;
  const running = state.isConverting;
  const by = (status) => items.filter((i) => i.status === status);
  const waiting = by("pending");
  const done = by("done").length;
  const failed = by("error").length;
  const stopped = by("cancelled").length;
  const pdfs = items.filter((i) => i.category === "pdf").length;

  const left = items.filter((i) => ["pending", "converting"].includes(i.status)).length;
  $("navStep3Badge").textContent = String(left);
  $("navStep3Badge").classList.toggle("hidden", !left);
  $("convPanel").dataset.state = total ? "ready" : "empty";
  if (!total) $("convMergeStrip").classList.add("hidden");

  // Head: how many files, and how far they are once something has been done
  $("lblConvCount").textContent = `${total} file`;
  $("lblConvMeta").textContent = [[done, "xong"], [failed, "lỗi"], [stopped, "đã dừng"], [done + failed + stopped ? waiting.length : 0, "chờ"]]
    .filter(([n]) => n)
    .map(([n, word]) => `${n} ${word}`)
    .join(" · ");
  $("btnConvClearDone").classList.toggle("hidden", !done || done === total);
  $("btnConvClearAll").classList.toggle("hidden", running || total < 2); // one file has its own ×

  // Foot: one main button, the next thing to do
  const redo = !waiting.length && !failed && !stopped; // all done: the same files once more
  const goOn = !!stopped || (!waiting.length && !!failed); // it takes up what was stopped or went wrong
  $("btnConvStop").classList.toggle("hidden", !running);
  if (!running) $("btnConvStop").disabled = false;
  $("btnConvStop").textContent = $("btnConvStop").disabled ? "Đang dừng…" : "Dừng";
  $("btnConvStart").className = `btn ${redo ? "btn-secondary" : "btn-primary"}${running || goOn ? " hidden" : ""}`;
  $("btnConvStart").textContent = redo ? "Chuyển lại" : "Chuyển đổi";
  $("btnConvRetry").className = `btn ${goOn ? "btn-primary" : "btn-secondary"}${running || !(failed + stopped) ? " hidden" : ""}`;
  $("btnConvRetry").textContent = stopped ? "Chuyển tiếp" : "Thử lại file lỗi";
  $("btnConvMergePdfs").classList.toggle("hidden", running || pdfs < 2);
  $("btnConvMergePdfs").textContent = `Gộp ${pdfs} PDF thành 1`;

  // Only the settings that matter for the files that button will take
  const next = redo ? items : goOn ? items.filter((i) => i.status !== "done") : waiting;
  const pdf = (...targets) => next.some((i) => i.category === "pdf" && (!targets.length || targets.includes(i.target_format)));
  const asSlides = pdf("pptx");
  const oneTarget = next.length ? next[0].target_format : "";
  const imagesToOne = next.length > 1 && ["pdf", "pptx"].includes(oneTarget) && next.every((i) => i.category === "image" && i.target_format === oneTarget);
  $("convOpts").classList.toggle("hidden", running || !pdf());
  $("convPptxModeWrap").classList.toggle("hidden", !asSlides);
  $("convDpiWrap").classList.toggle(
    "hidden",
    !(pdf("png", "jpg") || (asSlides && state.convOptions.pptx_mode === "image") || next.some((i) => i.is_scanned && i.target_format === "docx"))
  );
  $("togConvMergeMulti").classList.toggle("hidden", running || !imagesToOne);
  $("lblConvMergeMulti").textContent = `Gộp ${next.length} ảnh thành 1 file ${oneTarget === "pptx" ? "PowerPoint" : "PDF"}`;

  refill($("convList"), total ? renderConvertAll(items) + items.map(renderConvertRow).join("") : "");
}

// One choice for the whole list. It offers what at least two files can become; the others keep their own.
function renderConvertAll(items) {
  const formats = new Map();
  items.forEach((it) => (state.convFormats[it.category] || []).forEach((f) => {
    formats.set(f.id, { label: f.label, count: (formats.get(f.id) || { count: 0 }).count + 1 });
  }));
  const shared = [...formats].filter(([, f]) => f.count > 1);
  if (!shared.length) return "";
  const same = items.every((i) => i.target_format === items[0].target_format) ? items[0].target_format : "";
  return `
    <div class="list-row conv-row conv-all">
      <label for="selConvAll">Đổi tất cả sang</label>
      <select id="selConvAll" ${state.isConverting ? "disabled" : ""}>
        ${same ? "" : `<option value="" selected hidden>Mỗi file một kiểu</option>`}
        ${shared.map(([id, f]) => `<option value="${escapeHtml(id)}" ${id === same ? "selected" : ""}>${escapeHtml(f.label)}${f.count < items.length ? ` · ${f.count} file` : ""}</option>`).join("")}
      </select>
    </div>`;
}

// Word and ffmpeg say nothing on the way: until there is a real number the bar only pulses
function convProgress(it) {
  const pct = Math.max(0, Math.min(100, it.progress || 0));
  return pct > 15 ? { pct, text: `${pct.toFixed(0)}%`, unknown: false } : { pct: 100, text: "Đang chuyển", unknown: true };
}

function renderConvertRow(it) {
  const type = (it.ext || "").replace(".", "").toUpperCase().slice(0, 4) || "FILE";
  const known = (t) => t.replace("JPEG", "JPG"); // the type stands in front already
  const facts = [...(it.detail_text || "").split(" • ").filter((t) => t && known(t) !== known(type)), formatBytes(it.size_bytes)];
  if (it.category === "pdf" && state.convOptions.page_range && it.status !== "done") facts.push(`chỉ lấy trang ${state.convOptions.page_range}`);

  let about = `<span>${escapeHtml(facts.join(" · "))}</span>`;
  if (it.status === "error") {
    about = `<span class="conv-error" title="${escapeHtml(it.error_message)}">${escapeHtml(it.error_message || "Không chuyển được file này.")}</span>`;
  } else if (it.status === "done") {
    const made = [it.output_name, it.note].filter((t, i, all) => t && !(i === 0 && (all[1] || "").includes(t)));
    about = `<span title="${escapeHtml(it.output_path)}">→ ${escapeHtml(made.join(" · "))}</span>`;
  }

  let end = `<span class="${it.status === "pending" ? "conv-wait" : `pill pill-${it.status}`}">${CONV_STATUS_LABELS[it.status] || escapeHtml(it.status)}</span>`;
  if (it.status === "converting") {
    const p = convProgress(it);
    end = `
      <div class="conv-run">
        <div class="progress-track"><div class="progress-fill ${p.unknown ? "processing" : ""}" style="width:${p.pct}%"></div></div>
        <span class="conv-pct">${p.text}</span>
      </div>`;
  } else {
    const isFolder = !/\.\w{2,4}$/.test(it.output_name); // the pages of a PDF as pictures
    end += `
      <div class="row-actions">
        ${it.status === "done" && it.output_path ? `
        <button class="btn btn-sm btn-ghost" data-caction="open" data-id="${it.id}">${isFolder ? "Mở thư mục" : "Mở file"}</button>
        ${isFolder ? "" : `<button class="icon-btn" data-caction="reveal" data-id="${it.id}" title="Mở thư mục chứa file" aria-label="Mở thư mục chứa file">${icon("folder")}</button>`}` : ""}
        <button class="icon-btn" data-caction="remove" data-id="${it.id}" title="Bỏ khỏi danh sách" aria-label="Bỏ khỏi danh sách">${icon("close")}</button>
      </div>`;
  }

  return `
    <div class="list-row conv-row" data-cid="${it.id}">
      <span class="pill conv-type">${escapeHtml(type)}</span>
      <div class="row-text"><strong title="${escapeHtml(it.path)}">${escapeHtml(it.name)}</strong>${about}</div>
      <select data-cselect="${it.id}" aria-label="Đổi sang" ${it.status === "converting" ? "disabled" : ""}>
        ${(state.convFormats[it.category] || []).map((f) => `<option value="${escapeHtml(f.id)}" title="${escapeHtml(f.desc)}" ${f.id === it.target_format ? "selected" : ""}>${escapeHtml(f.label)}</option>`).join("")}
      </select>
      ${end}
    </div>`;
}

function syncConverter(event) {
  const ended = state.isConverting && !event.is_converting;
  state.convItems = event.items || [];
  state.isConverting = !!event.is_converting;
  renderConverterQueue();
  const failed = ended && document.querySelector("#convList .conv-error");
  if (failed) failed.closest(".conv-row").scrollIntoView({ block: "nearest" });
}

// New rows speak for themselves, only what could not be added needs a word
function tellConvAdded(res) {
  if (!res) return;
  if (res.error) showToast(res.error, "warn");
  (res.errors || []).slice(0, 3).forEach((text) => showToast(text, "err"));
}

async function handlePickConvFiles(paths = []) {
  if (api()) tellConvAdded(await api().pick_convert_files(paths));
}
FILE_OPENERS[3] = (files) => handlePickConvFiles(files.map((f) => f.path));

async function handlePasteConvFiles() {
  if (api()) tellConvAdded(await api().paste_convert_files_from_clipboard());
}

async function handleStartConvert() {
  if (!api()) return;
  state.convOptions.page_range = $("inpConvPageRange").value.trim();
  const res = await api().start_convert_queue(state.convOptions);
  if (res && !res.ok && res.error) {
    showToast(res.error, "warn");
  }
}

// "Cắt trang" without page numbers would only copy the file: ask for them right away
function askPageRange(target) {
  if (target !== "pdf_split" || state.convOptions.page_range || $("convOpts").classList.contains("hidden")) return;
  closePops();
  document.querySelector('[data-pop="popConvOpts"]').click();
  $("inpConvPageRange").focus();
}

// All PDFs of the list in one file: the line above the foot says how it went
async function handleMergePdfs() {
  if (!api()) return;
  const strip = $("convMergeStrip");
  const tell = (text, { running = false, file = "" } = {}) => {
    strip.classList.remove("hidden");
    strip.classList.toggle("ended", !running);
    strip.classList.toggle("done", !!file);
    strip.dataset.file = file;
    $("lblConvMerge").textContent = text;
    $("btnConvMergeClose").classList.toggle("hidden", running);
    ["btnConvMergeOpen", "btnConvMergeReveal"].forEach((id) => $(id).classList.toggle("hidden", !file));
  };
  $("btnConvMergePdfs").disabled = true;
  tell("Đang gộp các file PDF…", { running: true });
  let res = null;
  try {
    res = await api().merge_convert_pdfs(state.convOptions.output_dir, state.convOptions.page_range);
  } finally {
    $("btnConvMergePdfs").disabled = false;
    if (res && res.ok) {
      tell(`Đã gộp thành ${res.output_name} · ${res.note.replace("Gộp ", "")}`, { file: res.output_path });
      [...$("toastStack").children].filter((t) => t.textContent.includes(res.output_name)).forEach((t) => t.remove()); // the line says it
    } else tell((res && res.error) || "Không gộp được các file PDF.");
  }
}

/* =====================================================================
   REAL-TIME EVENTS FROM PYTHON
   ===================================================================== */
window.__onAppEvent = function (event) {
  if (!event || !event.type) return;
  switch (event.type) {
    case "env":
      renderEnv(event.env);
      break;
    case "probe_state":
      state.probingCount = event.probing_count || 0;
      if (event.message) $("probeBannerText").textContent = event.message;
      renderQueue();
      break;
    case "queue_sync":
      state.items = event.items || [];
      state.isDownloading = !!event.is_downloading;
      renderQueue();
      break;
    case "item_update": {
      const updated = event.item;
      const idx = state.items.findIndex((x) => x.id === updated.id);
      const prev = idx >= 0 ? state.items[idx] : null;
      const sameStatus = prev && prev.status === updated.status && prev.output_path === updated.output_path;
      if (idx >= 0) state.items[idx] = updated;
      else state.items.push(updated);
      state.isDownloading = !!event.is_downloading;

      const now = downloadNumbers(updated);
      if (sameStatus && updated.status === "downloading") {
        const card = document.querySelector(`.media-card[data-id="${updated.id}"]`);
        if (card) {
          card.style.setProperty("--v", `${now.pct}%`); // the row itself fills up
          card.querySelector(".progress-fill").style.width = `${now.pct}%`;
          card.querySelector(".dl-percent").textContent = now.percent;
          card.querySelector(".dl-rate").textContent = now.rate;
        }
      } else {
        renderQueue();
      }

      if (updated.status === "downloading") {
        setStatus(`Đang tải ${now.percent} · ${updated.title}`, true);
      } else if (updated.status === "processing") {
        setStatus(`Đang xử lý: ${updated.title}`, true);
      }
      break;
    }
    case "update":
      renderUpdate(event);
      break;
    case "log":
      appendLog(event.ts, event.text);
      break;
    case "status":
      setStatus(event.text, !!event.busy);
      break;
    case "toast":
      showToast(event.text, event.level || "info");
      break;
    case "batch_image_progress": {
      const { current, total } = event;
      cleanerStrip("imgStrip", current < total ? `Đang làm sạch ảnh ${current + 1}/${total}…` : batchImagesText(total, 0), { running: true, progress: (current / total) * 100 });
      state.imageBatchLast = event.output_path;
      break;
    }
    case "batch_image_done":
      $("btnBatchCleanImages").disabled = false;
      cleanerStrip("imgStrip", batchImagesText(event.count, event.errors), { ok: event.count > 0, file: event.count ? state.imageBatchLast : "" });
      break;
    case "video_clean_state":
      state.videoRunning = !!event.running;
      cleanerStrip("vidStrip", event.text || "Đang xử lý video…", { running: state.videoRunning, progress: event.progress || 0 });
      renderVideoButtons();
      break;
    case "video_clean_done": {
      const ok = !!(event.ok && event.output_path);
      cleanerStrip("vidStrip", videoDoneText(ok, event), { ok, file: ok ? event.output_path : "" });
      state.videoRunning = false;
      state.videoBatch = false;
      renderVideoButtons();
      break;
    }
    case "convert_sync":
      syncConverter(event);
      break;
    case "convert_item_update": {
      const updated = event.item;
      const idx = state.convItems.findIndex((x) => x.id === updated.id);
      const prev = idx >= 0 ? state.convItems[idx] : null;
      const sameStatus = prev && prev.status === updated.status;
      if (idx >= 0) state.convItems[idx] = updated;
      else state.convItems.push(updated);
      state.isConverting = !!event.is_converting;
      if (sameStatus && updated.status === "converting") {
        const row = document.querySelector(`#convList [data-cid="${updated.id}"]`);
        if (row) {
          const p = convProgress(updated);
          row.querySelector(".progress-fill").classList.toggle("processing", p.unknown);
          row.querySelector(".progress-fill").style.width = `${p.pct}%`;
          row.querySelector(".conv-pct").textContent = p.text;
        }
      } else {
        renderConverterQueue();
      }
      break;
    }
    default:
      if (typeof window.__onExtraEvent === "function") {
        window.__onExtraEvent(event);
      }
      if (typeof window.__onMoreEvent === "function") {
        window.__onMoreEvent(event);
      }
      break;
  }
};

function toggleLogDrawer(forceState) {
  state.logOpen = typeof forceState === "boolean" ? forceState : !state.logOpen;
  $("logDrawer").classList.toggle("open", state.logOpen);
  $("btnToggleLog").classList.toggle("active", state.logOpen);
  if (state.activePage === "step2_ai_cleaner" && state.cleanerMode === "image") {
    setTimeout(() => syncCanvasSizeToImage(), 220);
  }
}

/* =====================================================================
   BIND ALL EVENTS
   ===================================================================== */
function bindEvents() {
  // Sidebar page switch
  $("sidebarNav").addEventListener("click", (e) => {
    const btn = e.target.closest(".nav-item[data-page]");
    if (!btn) return;
    switchPage(btn.dataset.page);
  });

  // --- Step 1 Events ---
  $("urlInput").addEventListener("input", updateInputMetrics);
  $("urlInput").addEventListener("paste", () => setTimeout(dropSameLinks)); // once the text is in the box
  $("urlInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      handleEnqueue(true);
    }
  });
  $("btnPaste").addEventListener("click", handlePaste);
  $("btnClearInput").addEventListener("click", () => {
    $("urlInput").value = "";
    updateInputMetrics();
    $("urlInput").focus();
  });
  $("btnAddQueue").addEventListener("click", () => handleEnqueue(false));
  $("btnAddAndDownload").addEventListener("click", () => handleEnqueue(true));

  $("segQuality").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.options.quality = btn.dataset.value;
    saveOptions();
  });
  $("segSubs").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.options.subtitle_mode = btn.dataset.value;
    saveOptions();
  });
  $("togOriginal").addEventListener("click", () => {
    state.options.prefer_original_audio = !state.options.prefer_original_audio;
    saveOptions();
  });
  $("togPlaylist").addEventListener("click", () => {
    state.options.include_playlist = !state.options.include_playlist;
    saveOptions();
  });
  $("togEmbedSubs").addEventListener("click", () => {
    if ($("togEmbedSubs").disabled) return;
    state.options.embed_subs = !state.options.embed_subs;
    saveOptions();
  });

  $("btnChooseDir").addEventListener("click", async () => {
    if (!api()) return;
    const chosen = await api().choose_folder("youtube");
    if (chosen) {
      state.options.output_dir = chosen;
      renderOptions();
      showToast(`Đã đổi thư mục lưu: ${chosen}`, "ok");
    }
  });
  $("btnOpenDir").addEventListener("click", () => api() && api().open_output_dir(state.options.output_dir));

  $("queueFilterTabs").addEventListener("click", (e) => {
    const btn = e.target.closest(".mini-seg-btn");
    if (!btn) return;
    state.filter = btn.dataset.filter;
    renderQueue();
  });
  $("btnStartAll").addEventListener("click", () => api() && api().start_downloads());
  $("btnStopAll").addEventListener("click", () => api() && api().stop_downloads());
  $("btnRetryAll").addEventListener("click", () => api() && api().retry_failed());
  $("btnClearDone").addEventListener("click", (e) => api() && api().clear_items(e.currentTarget.dataset.kind));

  $("queueList").addEventListener("click", async (e) => {
    const target = e.target.closest("[data-action]");
    if (!target || !api()) return;
    const { action, id } = target.dataset;
    if (action === "open") await api().open_item_file(id);
    else if (action === "reveal") await api().reveal_item_file(id);
    else if (action === "remove") await api().remove_item(id);
    else if (action === "retry") await api().retry_item(id);
    else if (action === "copy") {
      await api().copy_item_url(id);
      showToast("Đã copy link.", "ok");
    }
  });
  // A picture that cannot be loaded leaves the sign behind it in sight (this event does not bubble)
  $("queueList").addEventListener("error", (e) => e.target.tagName === "IMG" && e.target.remove(), true);

  // --- Step 2 Events ---
  $("cleanerModeTabs").addEventListener("click", (e) => {
    const btn = e.target.closest(".mode-tab");
    if (btn) switchCleanerMode(btn.dataset.mode);
  });
  switchCleanerMode(state.cleanerMode);

  // Text cleaner options
  const txtToggleMap = [
    ["txtOptInvisible", "remove_invisible"],
    ["txtOptSpaces", "normalize_spaces"],
    ["txtOptHomoglyph", "fix_homoglyphs"],
    ["txtOptTypo", "normalize_typography"],
    ["txtOptMarkdown", "strip_markdown"],
    ["txtOptWhitespace", "clean_whitespace"],
  ];
  txtToggleMap.forEach(([id, key]) => {
    $(id).addEventListener("click", () => {
      state.textOptions[key] = !state.textOptions[key];
      renderTextOptions();
      if (api()) api().save_cleaner_options("text_options", state.textOptions);
      runTextClean();
    });
  });

  $("txtRawInput").addEventListener("input", scheduleTextClean);
  $("txtLeftViewSeg").addEventListener("click", (e) => {
    const btn = e.target.closest(".mini-seg-btn");
    if (btn) setTextLeftView(btn.dataset.view);
  });

  $("btnTxtPaste").addEventListener("click", async () => {
    if (!api()) return;
    const clip = await api().read_clipboard();
    if (!clip) {
      showToast("Chưa có chữ nào được copy.", "warn");
      return;
    }
    $("txtRawInput").value = clip;
    setTextLeftView("edit");
    await runTextClean();
  });

  $("btnTxtClear").addEventListener("click", () => {
    $("txtRawInput").value = "";
    state.textLoadedName = "";
    runTextClean();
  });

  $("btnTxtLoadFile").addEventListener("click", () => openTextFile());

  $("btnTxtCopy").addEventListener("click", async () => {
    const cleaned = $("txtCleanOutput").value;
    if (!cleaned || !api()) return;
    await api().write_clipboard(cleaned);
    showToast("Đã copy chữ sạch.", "ok");
  });

  $("btnTxtSaveFile").addEventListener("click", async () => {
    const cleaned = $("txtCleanOutput").value;
    if (!cleaned || !api()) return;
    const sug = state.textLoadedName
      ? state.textLoadedName.replace(/(\.[^.]+)$/, "_clean$1")
      : "van_ban_sach.txt";
    const res = await api().save_text_file(cleaned, sug);
    if (res && res.ok) {
      showToast(`Đã lưu ${res.name}`, "ok");
    } else if (res && res.error) {
      showToast(res.error, "err");
    }
  });

  // Image cleaner controls
  $("btnPickImages").addEventListener("click", () => handlePickImages());
  $("btnImgChange").addEventListener("click", () => handlePickImages());
  $("btnPasteImage").addEventListener("click", handlePasteImage);
  $("btnImgPasteNew").addEventListener("click", handlePasteImage);

  // Global Ctrl+V support when in Step 2 (Image/Video) or Step 3 (File Converter)
  document.addEventListener("keydown", (e) => {
    if (!(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "v") return;
    const el = document.activeElement;
    const tag = (el && el.tagName || "").toLowerCase();
    if ((tag === "input" && el.type !== "range") || tag === "textarea") return; // nothing can be pasted into a slider
    if (state.activePage === "step2_ai_cleaner") {
      if (state.cleanerMode === "image") {
        e.preventDefault();
        handlePasteImage();
      } else if (state.cleanerMode === "video") {
        e.preventDefault();
        handlePasteVideo();
      }
    } else if (state.activePage === "step3_converter") {
      e.preventDefault();
      handlePasteConvFiles();
    }
  });

  // The buttons in the line above the picture
  ["imgStrip", "vidStrip"].forEach((id) => {
    $(id).addEventListener("click", (e) => {
      const btn = e.target.closest("[data-strip]");
      if (!btn) return;
      const { file } = $(id).dataset;
      if (btn.dataset.strip === "close") $(id).classList.add("hidden");
      else if (!api()) return;
      else if (btn.dataset.strip === "stop") {
        state.videoStopped = true;
        api().stop_video_clean();
      }
      else if (btn.dataset.strip === "open") api().open_file_path(file);
      else api().reveal_file_path(file);
    });
  });

  // --- Step 2C: Video Cleaner Events ---
  $("btnPickVideos").addEventListener("click", () => handlePickVideos());
  $("btnVidChange").addEventListener("click", () => handlePickVideos());
  $("btnPasteVideo").addEventListener("click", handlePasteVideo);
  $("btnVidPasteNew").addEventListener("click", handlePasteVideo);

  // Pictures and videos go into the same folder
  ["btnChooseImgDir", "btnChooseVidDir"].forEach((id) => {
    $(id).addEventListener("click", async () => {
      if (!api()) return;
      const chosen = await api().choose_folder("ai_cleaner");
      if (chosen) {
        state.cleanerOutDir = chosen;
        renderImageOptions();
        renderVideoOptions();
      }
    });
  });
  ["btnOpenImgDir", "btnOpenVidDir"].forEach((id) => {
    $(id).addEventListener("click", () => api() && api().open_output_dir(state.cleanerOutDir));
  });

  $("vidModeGrid").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-vmode]");
    if (!btn) return;
    state.videoOptions.removal_mode = btn.dataset.vmode;
    videoEdited();
    saveVideoOptions();
  });

  $("vidCornerGrid").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-corner]");
    if (!btn) return;
    state.videoBoxes = [];
    state.videoOptions.corner_preset = btn.dataset.corner;
    videoEdited();
    saveVideoOptions();
  });

  $("btnVidCornerNone").addEventListener("click", () => {
    state.videoOptions.corner_preset = "none";
    videoEdited();
    saveVideoOptions();
  });

  [
    ["rngVidCornerW", "corner_w_pct", "lblVidCornerW"],
    ["rngVidCornerH", "corner_h_pct", "lblVidCornerH"],
    ["rngVidCropPct", "crop_pct", "lblVidCropPct"],
  ].forEach(([id, key, label]) => {
    $(id).addEventListener("input", (e) => {
      state.videoOptions[key] = parseInt(e.target.value, 10) / 100;
      $(label).textContent = `${e.target.value}%`;
      videoEdited();
    });
    $(id).addEventListener("change", () => saveVideoOptions());
  });

  $("togVidForceReencode").addEventListener("click", () => {
    state.videoOptions.force_reencode = !state.videoOptions.force_reencode;
    saveVideoOptions();
  });

  $("btnVidUndoBox").addEventListener("click", () => {
    if (!state.videoBoxes.length) return;
    state.videoBoxes.pop();
    videoEdited();
  });
  $("btnVidClearBox").addEventListener("click", () => {
    state.videoBoxes = [];
    state.videoOptions.corner_preset = "none";
    videoEdited();
    saveVideoOptions();
  });
  $("btnVidToggleCompare").addEventListener("click", () => setVidCompareMode(!state.videoCompareMode));

  $("rngVidTime").addEventListener("input", (e) => {
    const t = parseFloat(e.target.value);
    state.videoCurTime = t;
    $("lblVidCurTime").textContent = formatTimeSec(t);
    $("vidStageViewport").classList.add("wm-wait");
    clearTimeout(_vidSeekTimer);
    _vidSeekTimer = setTimeout(async () => {
      const info = currentVideo();
      if (!info || !api()) return;
      const res = await api().get_video_frame(info.path, t);
      if (currentVideo() !== info || state.videoCurTime !== t) return; // scrubbed on
      $("vidStageViewport").classList.remove("wm-wait");
      if (res && res.ok && res.preview_url) {
        videoEdited();
        showVideoFrame(res.preview_url);
      } else {
        showToast("Không lấy được khung hình ở chỗ này, kéo lùi lại một chút.", "warn");
      }
    }, 180);
  });

  $("btnVidPreview").addEventListener("click", handlePreviewVideoFrame);
  $("btnVidExport").addEventListener("click", handleExportCleanVideo);
  $("btnVidBatchExport").addEventListener("click", handleBatchCleanVideos);

  $("vidFilmstrip").addEventListener("click", (e) => {
    const chip = e.target.closest("[data-idx]:not(.active)");
    if (chip) selectActiveVideo(parseInt(chip.dataset.idx, 10));
  });

  bindVidCanvasDrawing();

  // --- Step 3: Multi-Format File Converter Events ---
  $("btnPickConvFiles").addEventListener("click", () => handlePickConvFiles());
  $("btnEmptyPickConv").addEventListener("click", () => handlePickConvFiles());
  $("btnPasteConvFiles").addEventListener("click", handlePasteConvFiles);
  $("btnEmptyPasteConv").addEventListener("click", handlePasteConvFiles);

  $("btnChooseConvDir").addEventListener("click", async () => {
    if (!api()) return;
    const chosen = await api().choose_folder("converter");
    if (chosen) {
      state.convOptions.output_dir = chosen;
      renderConverterOptions();
    }
  });
  $("btnOpenConvDir").addEventListener("click", () => api() && api().open_output_dir(state.convOptions.output_dir));

  $("inpConvPageRange").addEventListener("change", () => {
    state.convOptions.page_range = $("inpConvPageRange").value.trim();
    saveConverterOptions();
  });
  $("inpConvPageRange").addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    $("inpConvPageRange").blur();
    closePops();
  });

  $("segConvPptxMode").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.convOptions.pptx_mode = btn.dataset.value;
    saveConverterOptions();
  });

  $("segConvDpi").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.convOptions.dpi = parseInt(btn.dataset.value, 10);
    saveConverterOptions();
  });

  $("togConvMergeMulti").addEventListener("click", () => {
    state.convOptions.merge_multi = !state.convOptions.merge_multi;
    saveConverterOptions();
  });

  $("btnConvStart").addEventListener("click", async () => {
    if (!api()) return;
    if (!state.convItems.some((i) => i.status === "pending")) { // "Chuyển lại": put the finished files in line again
      for (const it of [...state.convItems]) await api().set_convert_target_item(it.id, it.target_format);
    }
    handleStartConvert();
  });
  $("btnConvStop").addEventListener("click", () => {
    if (!api()) return;
    $("btnConvStop").disabled = true; // a PDF or Word file is finished first
    renderConverterQueue();
    api().stop_convert_queue();
  });
  $("btnConvRetry").addEventListener("click", async () => {
    if (!api()) return;
    const n = await api().retry_convert_failed();
    if (n > 0) handleStartConvert();
  });
  $("btnConvClearDone").addEventListener("click", () => api() && api().clear_convert_done());
  $("btnConvClearAll").addEventListener("click", () => api() && api().clear_convert_all());

  $("btnConvMergePdfs").addEventListener("click", handleMergePdfs);
  $("btnConvMergeOpen").addEventListener("click", () => api() && api().open_file_path($("convMergeStrip").dataset.file));
  $("btnConvMergeReveal").addEventListener("click", () => api() && api().reveal_file_path($("convMergeStrip").dataset.file));
  $("btnConvMergeClose").addEventListener("click", () => $("convMergeStrip").classList.add("hidden"));

  $("convList").addEventListener("change", async (e) => {
    const sel = e.target.closest("select");
    if (!sel || !api()) return;
    const target = sel.value;
    if (sel.id === "selConvAll") await api().set_convert_target_all(target);
    else await api().set_convert_target_item(sel.dataset.cselect, target);
    askPageRange(target);
  });

  $("convList").addEventListener("click", async (e) => {
    const target = e.target.closest("[data-caction]");
    if (!target || !api()) return;
    const { caction, id } = target.dataset;
    const it = state.convItems.find((x) => x.id === id);
    if (caction === "remove") await api().remove_convert_item(id);
    else if (caction === "open" && it && it.output_path) await api().open_file_path(it.output_path);
    else if (caction === "reveal" && it && it.output_path) await api().reveal_file_path(it.output_path);
  });

  // --- Step 2B: Image Cleaner Events ---
  $("selImgFormat").addEventListener("change", (e) => {
    state.imageOptions.out_format = e.target.value;
    saveImageOptions();
  });

  $("segInpaintMode").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.imageOptions.inpaint_mode = btn.dataset.value;
    imageEdited();
    saveImageOptions();
  });

  $("cornerGrid").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-corner]");
    if (!btn) return;
    state.maskStrokes = [];
    state.imageOptions.corner_preset = btn.dataset.corner;
    imageEdited();
    saveImageOptions();
  });

  $("btnCornerNone").addEventListener("click", () => {
    state.imageOptions.corner_preset = "none";
    imageEdited();
    saveImageOptions();
  });

  $("rngCornerSize").addEventListener("input", (e) => {
    state.imageOptions.corner_size_pct = parseInt(e.target.value, 10) / 100;
    $("lblCornerSize").textContent = `${e.target.value}%`;
    imageEdited();
  });
  $("rngCornerSize").addEventListener("change", () => saveImageOptions());

  [["togRefineLogo", "refine_logo"], ["togPixelHygiene", "pixel_hygiene"]].forEach(([id, key]) => {
    $(id).addEventListener("click", () => {
      state.imageOptions[key] = !state.imageOptions[key];
      imageEdited();
      saveImageOptions();
    });
  });

  $("segDrawTool").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.drawTool = btn.dataset.tool;
    renderImageTools();
  });

  $("rngBrushSize").addEventListener("input", (e) => {
    state.brushSize = parseInt(e.target.value, 10);
    $("lblBrushSize").textContent = `${state.brushSize}px`;
  });

  $("btnMaskUndo").addEventListener("click", () => {
    state.maskStrokes.pop();
    imageEdited();
  });
  $("btnMaskClear").addEventListener("click", () => {
    state.maskStrokes = [];
    state.imageOptions.corner_preset = "none";
    renderImageOptions();
    imageEdited();
  });
  $("btnToggleCompare").addEventListener("click", () => setCompareMode(!state.compareMode));

  $("btnPreviewClean").addEventListener("click", handlePreviewCleanImage);
  $("btnSaveCleanImage").addEventListener("click", handleSaveCleanImage);
  $("btnBatchCleanImages").addEventListener("click", handleBatchCleanImages);

  $("imgFilmstrip").addEventListener("click", (e) => {
    const chip = e.target.closest("[data-idx]:not(.active)");
    if (chip) selectActiveImage(parseInt(chip.dataset.idx, 10));
  });

  bindCanvasDrawing();

  // A new picture, or a stage of another size (window, log, the line above it, another tab): fit it again
  $("stageBaseImg").addEventListener("load", syncCanvasSizeToImage);
  $("vidStageBaseImg").addEventListener("load", syncVidCanvasSize);
  new ResizeObserver(syncCanvasSizeToImage).observe($("stageViewport"));
  new ResizeObserver(syncVidCanvasSize).observe($("vidStageViewport"));

  // --- Shared Environment & Log Drawer ---
  $("btnRecheckEnv").addEventListener("click", async () => {
    if (!api()) return;
    setStatus("Đang kiểm tra…", true);
    const [env, update] = await Promise.all([api().recheck_env(), api().look_for_update()]); // a tool may be there now, too
    renderEnv(env);
    setStatus("");
    showToast(update.text, update.ok ? "ok" : "warn");
  });

  $("btnUpdate").addEventListener("click", (e) => e.detail < 2 && applyUpdate()); // a double click is one press, not a yes to the warning

  $("btnToggleLog").addEventListener("click", () => toggleLogDrawer());
  $("btnCloseLog").addEventListener("click", () => toggleLogDrawer(false));
  $("btnClearLog").addEventListener("click", () => {
    state.logs = [];
    $("logContent").innerHTML = "";
  });
  $("btnCopyLog").addEventListener("click", async () => {
    const text = state.logs.map((l) => `[${l.ts}] ${l.text}`).join("\n");
    if (api() && text) {
      await api().write_clipboard(text);
      showToast("Đã copy toàn bộ nhật ký.", "ok");
    }
  });
}

let _initialized = false;

async function initApp() {
  if (_initialized) return;
  _initialized = true;
  bindEvents();
  if (!api()) return;
  tellLook();
  lookAtHome();

  const boot = await api().get_initial_state();
  $("lblVersion").textContent = `Phiên bản ${boot.version}`;
  renderUpdate(boot.update);
  if (boot.update.done) showToast(`Đã lên bản ${boot.version}.`, "ok");
  if (boot.env) renderEnv(boot.env);
  if (boot.options) {
    state.options = { ...state.options, ...boot.options };
    renderOptions();
  }
  if (boot.cleaner) {
    if (boot.cleaner.output_dir) state.cleanerOutDir = boot.cleaner.output_dir;
    if (boot.cleaner.text_options) state.textOptions = { ...state.textOptions, ...boot.cleaner.text_options };
    if (boot.cleaner.image_options) state.imageOptions = { ...state.imageOptions, ...boot.cleaner.image_options };
    if (boot.cleaner.video_options) state.videoOptions = { ...state.videoOptions, ...boot.cleaner.video_options };
  }
  renderTextOptions();
  renderImageOptions();
  renderVideoOptions();
  if (boot.converter_formats) state.convFormats = boot.converter_formats;
  if (boot.converter) state.convOptions = { ...state.convOptions, ...boot.converter };
  renderConverterOptions();
  state.convItems = boot.convert_items || [];
  state.isConverting = !!boot.is_converting;
  renderConverterQueue();
  state.items = boot.items || [];
  state.isDownloading = !!boot.is_downloading;
  renderQueue();
  if (typeof window.__initStudioExtra === "function") {
    window.__initStudioExtra(boot);
  }
  if (typeof window.__initMoreSteps === "function") {
    window.__initMoreSteps(boot);
  }
  if (state.env) WHEN_TOOLS_KNOWN.forEach((change) => change()); // after the saved settings
}
