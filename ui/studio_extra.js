/* Steps 4 to 8: drivers and programs, speech to subtitles, cut and join, cut out and resize, Vietsub and voice-over */

const extraState = {
  // Step 4
  sysMode: "driver",
  sysBackupDir: "",
  sysLastPath: "",
  sysTask: "", // backup | restore | drivers | apps: what is running now
  sysScanning: false,
  sysHardware: null,
  care: { // what the app has found by looking
    auto: true,
    drivers: { at: "", checking: false, error: "", updates: [], notes: [], skipped: 0 },
    apps: { at: "", checking: false, error: "", note: "", updates: [], apps: [] },
  },
  sysRows: {}, // how far a row is: key -> {part, state, percent, text}
  drvOff: new Set(), // unticked drivers
  wingetSelected: new Set(),

  // Step 5 (Whisper)
  whisperOutDir: "",
  whisperPath: "",
  whisperName: "",
  whisperTask: "transcribe",
  whisperView: "srt",
  whisperSegments: [],  // what is shown: live segments, then the short cues
  whisperRaw: [],       // Whisper's own segments with word times (Step 8 translates these)
  whisperTxt: "",       // plain text, one sentence per line
  whisperHeard: "",     // the language that was heard...
  whisperInto: "",      // ...and "en" when it was translated on the way
  whisperLength: 0,     // seconds of sound in the file that is running
  whisperFollow: true,  // the box stays at the newest line, until someone scrolls up to read
  whisperKept: null,    // what was written down of the file that was chosen before this one
  whisperAside: null,   // the last text while a new run has written nothing yet
  whisperRunning: false,

  // Step 6 (Cut, Join, Pictures)
  msMode: "cut", // cut | merge | frames
  msOutDir: "",
  msVideo: null,
  msCurTime: 0,
  msFrameTime: 0,    // the second of the picture on show: msCurTime, or a little earlier at the very end
  msCutMode: "copy", // copy | target_mb | crf
  msMaxHeight: 0,
  msFrameOne: false, // one picture (the one on show) instead of several
  msFrameFps: 1,
  msFrameFmt: "png",
  msMergeClips: [],
  msFastMerge: false,
  msRunning: false,
  msStripTab: "",    // the tab whose work the line on top speaks of
  msLastOut: "",

  // Step 7 (Image Studio)
  ipMode: "rembg", // rembg | resize
  ipOutDir: "",
  ipFiles: [],
  ipActiveIdx: -1,
  ipRembgMode: "ai", // ai | uniform
  ipTolerance: 26,
  ipFeather: 0.8,
  ipFit: "cover",
  ipFmt: "same",
  ipQuality: 90,
  ipJob: null,     // what runs now: { kind: preview | save | batch | resize, path, key, text }
  ipLastOut: {},   // what the last run made: { file } or { dir }
  resizePresets: [],

  // Step 8 (Vietnamese Translator, Auto-Vietsub & Live Web Video Vietsub)
  vsMode: "live", // live | vietsub | text | quick
  vsOutDir: "",
  vsVideoPath: "",
  vsVideoName: "",
  vsSrtPath: "",
  vsSrtName: "",
  vsSourceSegments: [], // loaded from .srt/.vtt or sent from Step 5
  vsResult: null,       // { vi_srt, bilingual_srt, vi_vtt, vi_txt, orig_srt, rows, count }
  vsView: "vi_srt",     // vi_srt | bilingual_srt | vi_txt | orig_srt
  vsBiOrder: "vi_top",  // vi_top | orig_top
  vsBurnSub: "vi",      // vi | bilingual
  vsEdits: {},          // tracks the user typed in, as typed (re-cutting starts from these)
  vsCarried: {},        // the last typed Vietnamese track whose words were put into the other tracks
  vsKept: null,         // the finished result of the clip that was chosen before this one
  vsTypedNo: 0,         // counts key presses in the box...
  vsRecutNo: 0,         // ...and requests for another cut: only the last answer counts
  vsResultFor: "",      // the clip the result was made from ("" = an .srt without a clip)
  vsResultLang: "",     // the language it was translated into
  vsAskedLang: "",      // the language of the translation that is running
  vsAside: null,        // the last finished result while a new one is being made
  vsSubScale: 100,      // burned-in text size, % of YouTube's default
  vsBoxStyle: true,
  vsDubVoice: "female", // female | male | google
  vsDubOrig: 15,        // % tiếng gốc còn lại lúc giọng lồng đang đọc (0 = tắt hẳn)
  vsDubDuck: true,      // tiếng gốc trở lại đủ âm lượng ở đoạn nghỉ
  vsDubSub: false,      // ghi cứng luôn phụ đề lên video lồng tiếng
  vsDubVoices: {},      // { vi: [{id, label}], en: [...] } từ backend
  vsDubPreviewBusy: false,
  vsRunning: false,
  vsLastOut: "",
  vsClipEnabled: false,
  vsTwoWay: true,
  vsClipHistory: [],

  // Step 8 Live Web Video Vietsub
  liveRunning: false,
  livePaused: false,
  liveSpeed: "balanced",
  liveBi: true,
  liveFontSize: 24,
  liveOpacity: 0.88,
  liveClickThrough: false,
  liveSubs: [],
  livePartial: null,
  liveDevicesLoaded: false,
};

function _fmtSrt(sec) {
  const ms = Math.max(0, Math.round((sec || 0) * 1000));
  const h = Math.floor(ms / 3600000);
  const m = Math.floor((ms % 3600000) / 60000);
  const s = Math.floor((ms % 60000) / 1000);
  const r = ms % 1000;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")},${String(r).padStart(3, "0")}`;
}

function _buildWhisperText(view, segments) {
  if (!segments || !segments.length) return "";
  if (view === "txt") return extraState.whisperTxt || segments.map((s) => s.text).filter(Boolean).join("\n");
  if (view === "vtt") {
    return "WEBVTT\n\n" + segments.map((s) => `${_fmtSrt(s.start).replace(",", ".")} --> ${_fmtSrt(s.end).replace(",", ".")}\n${s.text}`).join("\n\n") + "\n";
  }
  return segments.map((s, i) => `${i + 1}\n${_fmtSrt(s.start)} --> ${_fmtSrt(s.end)}\n${s.text}`).join("\n\n") + "\n";
}

/* =====================================================================
   STEP 4 — DRIVERS & SOFTWARE
   ===================================================================== */
const SYS_TABS = {
  driver: { panel: "sysDriverPanel", part: "drivers", desc: "Tự dò driver mới, không dùng Windows Update." },
  winget: { panel: "sysWingetPanel", part: "apps", desc: "Tìm phần mềm có bản mới, cập nhật một lượt." },
  check: { panel: "sysCheckPanel", desc: "Cấu hình máy, tuổi và tốc độ từng ổ." },
};
const OWN_DOWNLOADER = "@yt-dlp"; // the app's own video downloader among the programs

function switchSysMode(mode) {
  extraState.sysMode = mode;
  document.querySelectorAll("#sysModeTabs .mode-tab").forEach((b) => b.classList.toggle("active", b.dataset.mode === mode));
  $("lblSysModeDesc").textContent = SYS_TABS[mode].desc;
  Object.entries(SYS_TABS).forEach(([name, tab]) => $(tab.panel).classList.toggle("hidden", name !== mode));
  lookAtStep4();
}

// What the open tab shows is looked up when it is seen for the first time
function lookAtStep4() {
  if (!api() || state.activePage !== "step4_sys_driver") return;
  const part = SYS_TABS[extraState.sysMode].part;
  if (!part) return pc.running || pc.look();
  const found = extraState.care[part];
  if (part === "drivers" && !extraState.sysHardware) runHardwareScan();
  if (found.at || found.checking || found.error || (part === "drivers" && !extraState.care.auto)) return;
  api().step4_look(part);
}

// A pane without rows says why: sign ("" = none, "spinner" = busy), then one sentence
function sysNote(sign, text) {
  return `<div class="empty-state says-${sign}">${sign === "spinner" ? `<span class="spinner"></span>` : sign && icon(sign)}<p>${escapeHtml(text)}</p></div>`;
}

const roomText = (bytes) => {
  const gb = bytes / 1024 ** 3;
  const [n, unit] = gb >= 1000 ? [gb / 1024, "TB"] : gb >= 1 ? [gb, "GB"] : bytes >= 1024 ** 2 ? [bytes / 1024 ** 2, "MB"] : [bytes && Math.max(1, bytes / 1024), "KB"];
  return `${n.toLocaleString("vi-VN", { maximumFractionDigits: (unit === "GB" && n < 100) || unit === "TB" ? 1 : 0 })} ${unit}`;
};
const cleanPartName = (name) => String(name || "").replace(/\((R|TM)\)/g, "").trim(); // "Intel(R) Core(TM)" -> "Intel Core"
const dayFirst = (date) => String(date || "").split("-").reverse().join("/");

/* ----- One row: ticked or not, and how far it is ----- */
const sysRow = (key) => extraState.sysRows[key] || {};
const isDone = (key) => sysRow(key).state === "done";
const keepRows = (wanted) => (extraState.sysRows = Object.fromEntries(Object.entries(extraState.sysRows).filter(([, r]) => wanted(r))));
const isPicked = {
  drivers: (key) => !extraState.drvOff.has(key) && !isDone(key), // new drivers come ticked
  apps: (key) => extraState.wingetSelected.has(key) && !isDone(key),
};

function rowMark(key) {
  const { state: now, percent } = sysRow(key);
  if (now === "done") return `${icon("ok")}Đã cài`;
  if (now === "download" && percent != null) return `${Math.round(percent)}%`;
  return ["download", "check", "install", "wait", "working"].includes(now) ? `<span class="spinner"></span>` : "";
}

// name, line below it and the size on the right. `more`: what stands at the very end
function sysTickRow(part, key, name, about, side = "", more = "") {
  const { state: now, text } = sysRow(key);
  return `
    <label class="list-row tick-row" data-row="${escapeHtml(key)}">
      <input type="checkbox" ${isPicked[part](key) ? "checked" : ""} ${isDone(key) || extraState.sysTask ? "disabled" : ""} />
      <div class="row-text"><strong>${escapeHtml(name)}</strong>${now === "failed" ? `<span class="failed">${escapeHtml(text || "Chưa làm được, không rõ lý do.")}</span>` : `<span title="${about.replace(/<[^>]*>/g, "")}">${about}</span>`}</div>
      <span class="row-side">${side}</span>
      <span class="row-mark ${now === "done" ? "done" : ""}">${rowMark(key)}</span>
      ${more}
    </label>`;
}

// Programs of the app's own list that this PC does not have
function absentApps() {
  const { updates, apps } = extraState.care.apps;
  return apps.filter((a) => !a.installed && !updates.some((u) => u.id === a.id));
}

/* ----- The line above the page and the buttons ----- */
function renderSysButtons() {
  const { drivers, apps } = extraState.care;
  const busy = !!extraState.sysTask;
  ["btnSysBackupDrivers", "btnSysRestoreDrivers"].forEach((id) => { $(id).disabled = busy; });
  const looking = { btnSysLook: drivers.checking || extraState.sysScanning, btnWingetRefresh: apps.checking };
  Object.entries(looking).forEach(([id, on]) => {
    $(id).classList.toggle("looking", !!on);
    $(id).disabled = !!on || busy;
  });

  const drv = drivers.updates.filter((r) => isPicked.drivers(r.key)).length;
  $("btnSysInstall").disabled = busy || drivers.checking || !drv; // the list may change in a moment
  $("btnSysInstall").textContent = drv ? `Cài ${drv} driver` : "Cài driver đã chọn";

  const newer = apps.updates.filter((a) => isPicked.apps(a.id)).length;
  const picked = [...extraState.wingetSelected].filter((id) => !isDone(id)).length;
  $("btnWingetInstall").disabled = busy || apps.checking || !picked;
  $("btnWingetInstall").textContent = !picked ? "Cài mục đã chọn" : newer === picked ? `Cập nhật ${picked} phần mềm` : `Cài ${picked} mục đã chọn`;
  $("btnWingetClearSel").classList.toggle("hidden", !picked);
  $("btnWingetClearSel").disabled = busy;
  const allPicked = (rows) => rows.every((a) => isDone(a.id) || extraState.wingetSelected.has(a.id));
  $("btnWingetSelectAll").classList.toggle("hidden", !apps.updates.length);
  $("btnWingetSelectAll").disabled = busy || allPicked(apps.updates);
  const pickAbsent = document.querySelector("#wingetGrid [data-pick-absent]");
  if (pickAbsent) pickAbsent.classList.toggle("hidden", busy || allPicked(absentApps()));

  const waiting = drivers.updates.filter((r) => !isDone(r.key)).length;
  const old = apps.updates.filter((a) => !isDone(a.id)).length;
  [["cntSysDrivers", waiting], ["cntSysApps", old], ["navStep4Badge", waiting + (apps.updates.some((a) => a.id === OWN_DOWNLOADER && !isDone(a.id)) ? 1 : 0)]].forEach(([id, n]) => {
    $(id).textContent = String(n);
    $(id).classList.toggle("hidden", !n);
  });
}

async function startSysTask(task, call) {
  if (!api() || extraState.sysTask) return;
  extraState.sysTask = task;
  keepRows((r) => r.state === "done"); // an old fault is forgotten
  renderStep4();
  let res = null;
  try {
    res = await call(api());
    if (res && res.error) showToast(res.error, "warn");
  } finally {
    if (!res || !res.ok) { // refused, or the folder window was closed
      extraState.sysTask = "";
      renderStep4();
    }
  }
}

function showSysTask(text, { running = false, ok = false, path = "", percent = null } = {}) {
  const box = $("sysTaskBanner");
  box.classList.remove("hidden");
  box.classList.toggle("done", !running && ok);
  box.classList.toggle("ended", !running);
  box.classList.toggle("failed", !running && !ok && !/^Đã dừng/.test(text));
  $("sysTaskText").textContent = text;
  $("sysTaskFill").classList.toggle("processing", percent == null);
  $("sysTaskFill").style.width = `${percent || 0}%`;
  if (path) extraState.sysLastPath = path;
  $("btnSysOpenBackup").classList.toggle("hidden", running || !path || !ok);
  const canStop = running && ["drivers", "apps", "restore"].includes(extraState.sysTask);
  $("btnSysStop").classList.toggle("hidden", !canStop);
  if (!running) $("btnSysStop").disabled = false;
  $("btnSysTaskClose").classList.toggle("hidden", running);
}

function renderStep4() {
  const at = document.activeElement || document.body; // the lists are drawn anew, the keyboard stays where it was
  const row = at.closest("#page-step4_sys_driver [data-row]");
  const kind = !row || at.matches("input") ? "input" : "[data-skip]";
  renderDrivers();
  renderApps();
  renderSysButtons();
  const again = row && [...document.querySelectorAll("#page-step4_sys_driver [data-row]")].find((r) => r.dataset.row === row.dataset.row);
  if (again) (again.querySelector(kind) || again.querySelector("input")).focus({ preventScroll: true });
}

/* ----- 4A: the machine and its drivers ----- */
async function runHardwareScan() {
  if (!api() || extraState.sysScanning) return;
  extraState.sysScanning = true;
  renderSysButtons();
  try {
    const res = await api().step4_scan_hardware();
    if (res && res.ok) renderHardware(res.data);
    else {
      showToast((res && res.error) || "Không xem được cấu hình máy.", "err");
      if (!extraState.sysHardware) { // the search for drivers, backup and the other tabs work without it
        $("hwOs").textContent = "Không xem được cấu hình máy";
        $("hwOsSub").textContent = "Bấm Dò lại để thử lần nữa.";
      }
    }
  } finally {
    extraState.sysScanning = false;
    renderStep4();
  }
}

function renderHardware(d) {
  extraState.sysHardware = d;
  const part = (value, more) => `${escapeHtml(value || "Không rõ")}${more ? `<span>${escapeHtml(more)}</span>` : ""}`;
  const fact = (label, ...parts) => `<div><dt>${label}</dt><dd>${parts.map((p) => `<div>${p}</div>`).join("")}</dd></div>`;
  // NVIDIA's own number is in the last five digits: 32.0.16.2147 -> 621.47
  const version = (g) => (/nvidia/i.test(g.name) && g.driver_version.replace(/\D/g, "").slice(-5).replace(/^(\d{3})(\d\d)$/, "$1.$2")) || g.driver_version;
  const driver = (g) => (g.driver_version ? `Driver ${version(g)}${g.driver_date ? ` · ${dayFirst(g.driver_date)}` : ""}` : "");
  const gpus = (d.gpus || []).length ? d.gpus : [{}];
  const faults = (d.problems || []).length;
  $("hwOs").textContent = d.os_name || "Windows";
  $("hwOsSub").textContent = [`Bản ${d.os_version}`, d.driver_count ? `${d.driver_count} driver đã cài` : "", faults ? `${faults} thiết bị báo lỗi` : d.problems_known ? "không thiết bị nào lỗi" : "chưa xem được thiết bị lỗi", d.is_admin ? "đang chạy quyền quản trị" : ""].filter(Boolean).join(" · ");
  $("sysFacts").classList.remove("hidden");
  $("sysFacts").innerHTML = [
    fact("Bộ xử lý", part(cleanPartName(d.cpu_name), d.cpu_cores)),
    fact("Card đồ họa", ...gpus.slice(0, 2).map((g) => part(cleanPartName(g.name), driver(g))), ...(gpus.length > 2 ? [`và ${gpus.length - 2} card khác`] : [])),
    fact("Bo mạch chủ", part(d.mainboard)),
    fact("RAM", part(d.ram_gb ? `${String(d.ram_gb).replace(".", ",")} GB` : "")),
  ].join("");

  const vendors = { NVIDIA: "NVIDIA", AMD: "AMD", INTEL: "Intel" };
  $("sysVendorLinks").innerHTML = (d.vendor_links || [])
    .map((v) => `<button class="link" data-openurl="${escapeHtml(v.url)}" title="${escapeHtml(v.url)}">Trang driver ${escapeHtml(vendors[v.vendor] || v.vendor)}</button>`)
    .join("");
}

function renderDrivers() {
  const d = extraState.care.drivers;
  const first = d.checking && !d.at && !d.updates.length;
  $("togSysAuto").classList.toggle("active", !!extraState.care.auto);
  $("togSysAuto").setAttribute("aria-pressed", String(!!extraState.care.auto));
  $("sysDrvMeta").textContent = d.checking && !first ? "Đang dò…" : d.at ? `Dò lúc ${d.at}` : "";
  $("btnSysUnskip").classList.toggle("hidden", !d.skipped);
  $("btnSysUnskip").textContent = `Hiện lại ${d.skipped} bản đã bỏ qua`;

  // Devices with a fault come first. One for which a driver was found is a row to tick like the others.
  const helped = new Set(d.updates.flatMap((r) => r.devices || []).map((id) => id.toUpperCase()));
  const lost = new Set((d.missing || []).map((id) => id.toUpperCase())); // asked about, and nothing was found
  const faults = ((extraState.sysHardware || {}).problems || []).filter((p) => !helped.has(String(p.device_id).toUpperCase()));
  if (first && faults.length) $("sysDrvMeta").textContent = "Đang dò…"; // the sentence about it has no room then
  const rows = faults.map((p) => {
    const why = p.error_desc || "";
    const advice = lost.has(String(p.device_id).toUpperCase()) ? ". Chưa tìm được driver hợp với nó, xem ở trang hỗ trợ của hãng máy." : "";
    return `
      <div class="list-row" title="${escapeHtml(p.device_id)}">
        <span class="row-sign alert">${icon("alert")}</span>
        <div class="row-text wrap"><strong>${escapeHtml(p.name || "Thiết bị chưa rõ tên")}</strong><span>${escapeHtml(why.includes("Code") ? why : `${why} (Code ${p.error_code})`)}${advice}</span></div>
      </div>`;
  });
  [...d.updates].sort((a, b) => (b.kind === "missing") - (a.kind === "missing")).forEach((r) => {
    const now = escapeHtml(r.current);
    const from = r.kind !== "missing" ? `${now} →` : now ? `Đang lỗi, ${now} →` : "Đang thiếu driver, có bản";
    const about = [escapeHtml(r.maker), `${from} <b>${escapeHtml(r.version)}</b>`, /^(19|200)/.test(r.date) ? "" : dayFirst(r.date)].filter(Boolean).join(" · "); // Intel dates its chipset files 1968
    const skip = isDone(r.key) || extraState.sysTask ? "" : `<button class="icon-btn" data-skip="${escapeHtml(r.key)}" title="Bỏ qua bản này" aria-label="Bỏ qua bản này">${icon("close")}</button>`;
    rows.push(sysTickRow("drivers", r.key, cleanPartName(r.name) + (r.count > 1 ? ` (${r.count} thiết bị)` : ""), about, r.size ? roomText(r.size) : "", skip));
  });
  const notes = [...(d.notes || []), ...(rows.length && d.error ? [d.error] : [])].map((n) => `<p class="list-note">${escapeHtml(n)}</p>`).join("");
  $("sysDrvList").innerHTML = rows.length
    ? notes + rows.join("")
    : first ? sysNote("spinner", "Đang tìm ở trang NVIDIA và kho driver của Microsoft. Mất chừng 20 giây.")
    : d.error ? sysNote("alert", d.error)
    : d.at ? sysNote(notes ? "alert" : d.skipped ? "" : "check", d.skipped ? "Không còn driver mới nào khác." : "Chưa thấy driver nào mới hơn.") + notes
    : sysNote("", "Bấm Dò lại để tìm driver mới.");
}

/* ----- 4B: programs ----- */
function renderApps() {
  const c = extraState.care.apps;
  const group = (title, rows, link = "") => (rows.length ? `<div class="list-group">${title}${link}</div>${rows.join("")}` : "");
  const newer = c.updates.map((a) => sysTickRow("apps", a.id, a.name, `${a.current ? `${escapeHtml(a.current)} → ` : ""}<b>${escapeHtml(a.version)}</b>${a.note ? ` · ${escapeHtml(a.note)}` : ""}`));
  const more = absentApps().map((a) => sysTickRow("apps", a.id, a.name, escapeHtml(a.desc)));
  $("lblWingetCount").textContent = c.checking && c.at ? "Đang dò…" : c.at ? `Dò lúc ${c.at}` : "";
  $("wingetGrid").classList.toggle("two", !!(newer.length || more.length));
  const none = "Chưa thấy phần mềm nào có bản mới.";
  const notes = [c.error, c.note].filter(Boolean).map((n) => `<p class="list-note">${escapeHtml(n)}</p>`).join("");
  $("wingetGrid").innerHTML =
    newer.length || more.length
      ? notes + (newer.length ? group("Có bản mới", newer) : c.at && !c.error ? `<div class="list-group">${none}</div>` : "") + group("Phần mềm hay dùng, máy chưa có", more, `<button class="link" data-pick-absent>Chọn hết</button>`)
      : c.checking || !(c.at || c.error) ? sysNote("spinner", "Đang xem phần mềm nào có bản mới. Mất chừng 20 giây.")
      : c.error || c.note ? sysNote("alert", c.error || c.note)
      : sysNote("check", none);
}

/* =====================================================================
   STEP 5 — SPEECH TO SUBTITLES
   ===================================================================== */
function _toastSaved(r) {
  if (r && r.ok) showToast(`Đã lưu ${r.output_name}`, "ok");
  else showToast((r && r.error) || "Không lưu được file.", "err");
}

function renderWhisperView() {
  const ta = $("txtWhisperOutput");
  ta.value = _buildWhisperText(extraState.whisperView, extraState.whisperSegments);
  updateWhisperPage();
  if (extraState.whisperRunning && extraState.whisperFollow) ta.scrollTop = ta.scrollHeight;
}

const noEars = () => (lacks("has_whisper") ? state.env.no.ears : "");
const hearsWith = () => noEars() || ((state.env || {}).cuda_devices ? "Đang nghe bằng card đồ họa của máy." : "Đang nghe bằng CPU, chậm hơn card đồ họa.");

// The page shows what can be done now: choose a file, listen to it, or use the text
function updateWhisperPage() {
  const { whisperPath: path, whisperRunning: running, whisperHeard: heard } = extraState;
  const count = extraState.whisperSegments.length;
  const done = count > 0 && !running;
  $("whisperPanel").dataset.state = !path ? "empty" : done ? "done" : count ? "live" : "ready";

  const start = $("btnWhisperStart");
  start.textContent = done ? "Làm lại" : "Bắt đầu";
  start.className = `btn ${done ? "btn-secondary" : "btn-primary"}`;
  ["btnWhisperChange", "btnWhisperPick", "btnWhisperUseYt", "btnWhisperPaste", "selWhisperCut"].forEach((id) => { $(id).disabled = running; });

  const missing = noEars();
  start.disabled = running || !!missing;
  $("whisperGpuBadge").textContent = hearsWith();
  const ended = !running && !$("whisperStrip").classList.contains("hidden"); // stopped, refused or nothing found: the strip says which
  $("lblWhisperHint").textContent = missing || (ended
    ? "Đổi file, hoặc chọn lại tiếng trong file rồi bấm Bắt đầu."
    : `${running ? "Lời nói" : "Bấm Bắt đầu, lời nói"} sẽ hiện thành chữ ở đây, từng câu một.`);

  $("lblWhisperSegCount").textContent = running ? `${count} câu` : `${count} phụ đề${heard ? ` · nghe ra ${langNameOf(heard)}` : ""}`;
  $("btnWhisperSave").textContent = `Lưu .${extraState.whisperView.toUpperCase()}`;
  $("txtWhisperOutput").readOnly = running; // the next line that is heard writes the box anew

  // A sound file has no picture to put the text on
  const sound = /\.(mp3|wav|m4a|ogg|opus|flac|aac|wma)$/i.test(path);
  const video = /\.(mp4|mov|mkv|webm|avi|m4v)$/i.test(path);
  $("icoWhisperFile").setAttribute("href", sound ? "#i-music" : "#i-film");
  $("lblWhisperNoPicture").textContent = sound ? "File tiếng, không có hình để gắn phụ đề." : "Chưa gắn phụ đề vào loại file này được.";
  $("lblWhisperNoPicture").classList.toggle("hidden", video);
  $("btnWhisperEmbedSoft").classList.toggle("hidden", !video);

  // Next comes the translation in Step 8, or the video itself when the text is in that language already
  const goal = $("selVsDstLang").value;
  const same = (extraState.whisperInto || heard) === goal.split("-")[0];
  $("btnWhisperEmbedHard").className = `btn ${same ? "btn-primary" : "btn-secondary"}${video ? "" : " hidden"}`;
  const send = $("btnWhisperSendVietsub");
  send.className = `btn ${same ? "btn-secondary" : "btn-primary"}`;
  send.textContent = same ? "Mở ở Bước 8" : `Dịch sang ${langNameOf(goal)}`;
  send.title = same ? "Để đổi cỡ chữ, lồng tiếng hoặc dịch sang tiếng khác" : "Mở Bước 8 và dịch phụ đề này luôn";
}

function renderWhisperOutDir() {
  $("lblWhisperOutDir").textContent = extraState.whisperOutDir;
  $("btnWhisperChooseDir").title = `${extraState.whisperOutDir}\nBấm để đổi thư mục lưu`;
}

// The line under the file: what is running (with a bar and "Dừng"), or how it ended
function whisperStrip(text, { running = false, progress = -1, file = "" } = {}) {
  $("whisperStrip").classList.remove("hidden");
  $("whisperStrip").classList.toggle("ended", !running);
  $("whisperStrip").classList.toggle("done", !!file);
  $("whisperStrip").classList.toggle("failed", !running && !file && !/^Đã dừng/.test(text));
  if (file) extraState.whisperLastOut = file;
  $("btnWhisperOpenOut").classList.toggle("hidden", !file);
  $("btnWhisperRevealOut").classList.toggle("hidden", !file);
  $("lblWhisperProgress").textContent = text;
  $("lblWhisperProgress").title = running ? "" : text; // a long one ends in "…"
  $("whisperProgressFill").classList.toggle("processing", progress < 0); // the model is loading: no telling how long
  $("whisperProgressFill").style.width = `${Math.max(0, Math.min(100, progress))}%`;
  $("btnWhisperStop").classList.toggle("hidden", !running);
  $("btnWhisperStripClose").classList.toggle("hidden", running);
}

function showWhisperProgress(seconds) {
  const { whisperHeard: heard, whisperLength: length } = extraState;
  const what = `Đang nghe${heard ? ` ${langNameOf(heard)}` : ""}`;
  if (!length) whisperStrip(what, { running: true });
  else whisperStrip(`${what} · ${formatTimeSec(Math.min(seconds, length))} / ${formatTimeSec(length)}`, { running: true, progress: (seconds / length) * 100 });
}

// Takes away what was written down, in one piece that can be put back. null: there was nothing.
function takeWhisperText() {
  const { whisperSegments, whisperRaw, whisperTxt, whisperHeard, whisperInto } = extraState;
  Object.assign(extraState, { whisperSegments: [], whisperRaw: [], whisperTxt: "", whisperHeard: "", whisperInto: "" });
  return whisperSegments.length ? { whisperSegments, whisperRaw, whisperTxt, whisperHeard, whisperInto } : null;
}

function setWhisperMedia(res) {
  if (!res || !res.ok || extraState.whisperRunning) return;
  const { whisperPath, whisperSegments, whisperKept } = extraState;
  if (res.path !== whisperPath && whisperSegments.length) { // this text belongs to another clip
    extraState.whisperKept = { path: whisperPath, text: takeWhisperText() };
    showToast("Phụ đề của file trước đã được cất đi. Chọn lại file đó là có lại.");
  } else if (!whisperSegments.length && whisperKept && whisperKept.path === res.path) { // the other file was a mistake
    Object.assign(extraState, whisperKept.text, { whisperKept: null });
  }
  extraState.whisperPath = res.path;
  extraState.whisperName = res.name;
  $("lblWhisperFile").textContent = res.name;
  $("lblWhisperFile").title = res.path;
  $("lblWhisperFileMeta").textContent = formatBytes(res.size_bytes);
  $("whisperStrip").classList.add("hidden"); // it spoke of the file before
  renderWhisperView();
}

// A run is over. Refused, or ended before the first line: the text from before comes back.
function endWhisperRun(text) {
  extraState.whisperRunning = false;
  if (!extraState.whisperSegments.length) Object.assign(extraState, extraState.whisperAside);
  extraState.whisperAside = null;
  if (extraState.whisperExporting) { // the line goes on with the export
    if (text) showToast(text, "warn");
    whisperStrip("Đang gắn phụ đề vào video…", { running: true });
  } else if (text) whisperStrip(text);
  else $("whisperStrip").classList.add("hidden"); // the subtitles themselves are the answer
  renderWhisperView();
  $("txtWhisperOutput").scrollTop = 0; // it is read from the start
}

// The cues in the .srt box, with what the user has corrected in it
function _readSrt(text) {
  const seconds = (t) => t.replace(/;/g, ":").replace(",", ".").split(":").reduce((sum, part) => sum * 60 + parseFloat(part), 0);
  const rows = text.split(/\r?\n/).map((row) => row.trim());
  const arrow = /^(\d[\d:;.,]*)\s*[-–—]+\s*>\s*(\d[\d:;.,]*)(?:\s+\w+:\S+)*$/; // as Step 8 reads it: a cue goes on until the next time line. YouTube writes "align:start" behind the time
  const at = rows.flatMap((row, i) => (arrow.test(row) ? [i] : []));
  return at
    .map((i, k) => {
      const [start, end] = rows[i].match(arrow).slice(1).map(seconds);
      const body = rows.slice(i + 1, at[k + 1]);
      if (k + 1 < at.length && /^\d+$/.test(body[body.length - 1])) body.pop(); // the number of the next cue
      return { start, end, text: body.filter(Boolean).join("\n") };
    })
    .filter((cue) => cue.text && !Number.isNaN(cue.start) && !Number.isNaN(cue.end));
}

/* =====================================================================
   STEP 6 — CUT & COMPRESS, JOIN, PICTURES FROM A VIDEO
   ===================================================================== */
const MS_TABS = {
  cut: {
    desc: "Lấy một đoạn của video, hoặc nén cho nhẹ đi.",
    toy: "video clip",
    title: "Thả video cần cắt hoặc nén vào đây",
    text: "Lấy một đoạn mà vẫn giữ nguyên chất lượng, hoặc nén theo số MB bạn đặt.",
    pick: "Chọn video",
    failed: "Không xuất được video.",
  },
  merge: {
    desc: "Nối nhiều clip thành một video.",
    toy: "video clip video",
    title: "Thả các clip cần ghép vào đây",
    text: "Chọn từ hai clip trở lên, thứ tự sắp lại được sau. Clip khác cỡ vẫn ghép được.",
    pick: "Chọn clip",
    failed: "Không ghép được clip.",
  },
  frames: {
    desc: "Lưu khung hình của video thành ảnh.",
    toy: "image image image",
    title: "Thả video cần tách ảnh vào đây",
    text: "Lưu đúng khung hình đang xem, hoặc nhiều ảnh cách đều nhau trong một đoạn.",
    pick: "Chọn video",
    failed: "Không tách được ảnh.",
  },
};
let _msSeekTimer = null;

// The page shows what can be done now: choose a file, or work on it
function renderMs() {
  const { msMode: mode, msVideo: video, msMergeClips: clips, msRunning: running } = extraState;
  $("msPanel").dataset.mode = mode;
  $("msPanel").dataset.state = (mode === "merge" ? clips.length : video) ? "ready" : "empty";
  $("msProgressBox").classList.toggle("hidden", !running && extraState.msStripTab !== mode);
  const noEnd = !!video && !video.duration && !parseFloat($("inpMsEnd").value); // a recording that does not say how long it is
  $("btnMsRunCut").disabled = running || noEnd;
  $("btnMsRunFrames").disabled = running || (noEnd && !extraState.msFrameOne);
  $("btnMsRunMerge").disabled = running || clips.length < 2;
  if (video) renderMsClip(video);
}

function switchMsMode(mode) {
  extraState.msMode = mode;
  document.querySelectorAll("#mediaStudioTabs .mode-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === mode);
  });
  const tab = MS_TABS[mode];
  $("lblMsModeDesc").textContent = tab.desc;
  fillToy($("msToy"), tab.toy);
  $("lblMsStart").textContent = tab.title;
  $("lblMsStartText").textContent = tab.text;
  $("lblMsStartPick").textContent = tab.pick;
  renderMs();
}

// 62.54 -> "1:02.5"
function _msClock(sec) {
  const t = Math.round(Math.max(0, sec) * 10) / 10;
  const [h, m] = [Math.floor(t / 3600), Math.floor(t / 60) % 60];
  return `${h ? `${h}:${String(m).padStart(2, "0")}` : m}:${(t % 60).toFixed(1).padStart(4, "0")}`;
}

function setMsVideo(info) {
  if (!info) return;
  extraState.msVideo = info;
  extraState.msCurTime = extraState.msFrameTime = info.preview_time || 0;
  if (extraState.msStripTab !== "merge" && !extraState.msRunning) extraState.msStripTab = ""; // it spoke of the clip before
  $("lblMsName").textContent = info.name;
  $("lblMsName").title = info.path;
  $("lblMsInfo").textContent = `${info.width}×${info.height} · ${info.duration ? info.duration_text : "không rõ độ dài"} · ${formatBytes(info.size_bytes)}`;
  $("msPreviewImg").src = info.preview_url || "";
  $("msPreviewImg").classList.remove("old");
  $("rngMsTime").max = String(Math.ceil((info.duration || 1) * 10) / 10);
  $("rngMsTime").value = String(extraState.msCurTime);
  $("lblMsDurTime").textContent = info.duration ? info.duration_text : "";
  $("inpMsStart").value = "0";
  $("inpMsEnd").value = info.duration ? String(info.duration) : "";
  renderMs();
}

// What the page says about the chosen moment and the part to take. The two fields are read the way
// core reads them: an end that is not after the start means "to the end of the video".
function renderMsClip(video) {
  const total = video.duration;
  const one = extraState.msMode === "frames" && extraState.msFrameOne;
  const start = parseFloat($("inpMsStart").value) || 0;
  const asked = parseFloat($("inpMsEnd").value) || total;
  const end = asked > start ? asked : total;
  const length = Math.max(0, end - start);
  const say = (id, text) => {
    $(id).textContent = text;
    $(id).classList.toggle("hidden", !text);
  };

  $("lblMsCurTime").textContent = _msClock(extraState.msCurTime);
  $("lblMsOneAt").textContent = `Khung hình đang xem, ở ${_msClock(extraState.msCurTime)}`;
  $("lblMsManyCount").textContent = asked ? `Cách đều nhau, khoảng ${Math.max(1, Math.round(length * extraState.msFrameFps))} ảnh` : "Cách đều nhau";

  $("msRange").classList.toggle("hidden", one);
  $("lblMsLength").textContent = !asked ? "" : total && start <= 0 && end >= total ? "Cả video" : length < 60 ? `${length.toFixed(1)} giây` : _msClock(length);
  say("lblMsRangeHint", !asked ? "Video này không ghi độ dài. Bạn nhập giây cuối của đoạn cần lấy."
    : asked <= start ? "Điểm cuối chưa nằm sau điểm đầu, app sẽ lấy đến hết video." : "");
  const most = parseFloat($("rngMsTime").max);
  const at = (sec) => `calc(11px + ${Math.min(1, sec / most)} * (100% - 22px))`; // where the 22px knob stands at that second
  $("rngMsTime").style.setProperty("--from", start > 0 ? at(start) : "0%");
  $("rngMsTime").style.setProperty("--to", one || !asked ? "0%" : end < (total || most) ? at(end) : "100%");

  const mb = parseFloat($("inpMsTargetMb").value) || 8;
  const now = (video.size_bytes / 1048576) * (total ? Math.min(1, length / total) : 1);
  document.querySelectorAll("#msMbPresets .seg-btn").forEach((b) => b.classList.toggle("active", parseFloat(b.dataset.mb) === mb));
  const least = (length * (video.has_audio ? 256 : 160)) / 8192; // core never goes below 160 kbit/s for the picture and 96 for the sound
  const size = (n) => `${n < 10 ? n.toFixed(1) : Math.round(n)} MB`;
  say("lblMsMbHint", extraState.msCutMode !== "target_mb" ? ""
    : now <= Math.max(mb, least) ? `Đoạn này chỉ khoảng ${size(now)}, nén theo mức ${mb} MB sẽ không nhẹ đi.`
    : mb < least ? `Đoạn dài thế này nhẹ nhất cũng khoảng ${size(least)}, không xuống được ${mb} MB.` : "");
}

// The picture at the chosen second. The sound may run a little longer than the picture: then the last picture counts.
async function showMsFrame() {
  const { msVideo: video, msCurTime: t } = extraState;
  $("msPreviewImg").classList.add("old");
  for (const back of [0, 0.3, 1]) {
    const at = Math.max(0, +(t - back).toFixed(2));
    const r = await api().get_video_frame(video.path, at);
    if (extraState.msVideo !== video || extraState.msCurTime !== t) return; // wound on in the meantime
    if (r && r.ok && r.preview_url) {
      $("msPreviewImg").src = r.preview_url;
      extraState.msFrameTime = at;
      break;
    }
  }
  $("msPreviewImg").classList.remove("old");
}

function renderMsMergeList() {
  const clips = extraState.msMergeClips;
  const enough = clips.length > 1;
  const total = clips.reduce((sum, c) => sum + (c.duration || 0), 0);
  $("lblMsMergeCount").textContent = enough ? `${clips.length} clip · ${formatTimeSec(total)}` : "1 clip, cần thêm ít nhất một clip nữa";
  $("btnMsAddMergeClips").className = `btn btn-sm ${enough ? "btn-secondary" : "btn-primary"}`;
  $("btnMsRunMerge").className = `btn ${enough ? "btn-primary" : "btn-secondary"}`;
  $("btnMsRunMerge").textContent = enough ? `Ghép ${clips.length} clip` : "Ghép clip";

  const differ = (...keys) => new Set(clips.map((c) => keys.map((key) => c[key]).join())).size > 1;
  const risky = extraState.msFastMerge && differ("width", "height", "fps", "v_codec", "a_codec");
  $("togMsFastMerge").classList.toggle("active", extraState.msFastMerge);
  $("lblMsFastMerge").classList.toggle("ms-warn", risky);
  $("lblMsFastMerge").textContent = risky
    ? "Các clip này không cùng kích thước hoặc tốc độ khung hình, ghép nhanh dễ hỏng hình. Nên tắt."
    : !extraState.msFastMerge && differ("width", "height")
      ? "Clip khác cỡ được chỉnh theo khung hình của clip đầu, chỗ thừa là viền đen."
      : "Chỉ dùng được khi các clip cùng kích thước và tốc độ khung hình.";

  const button = (act, i, sign, label, off) =>
    `<button class="icon-btn" data-mact="${act}" data-idx="${i}" title="${label}" aria-label="${label}"${off ? " disabled" : ""}>${icon(sign)}</button>`;
  $("msMergeList").innerHTML = clips
    .map(
      (c, i) => `
      <div class="list-row">
        <span class="ms-num">${i + 1}</span>
        <div class="row-text">
          <strong title="${escapeHtml(c.path)}">${escapeHtml(c.name)}</strong>
          <span>${c.width}×${c.height} · ${escapeHtml(c.duration_text)} · ${formatBytes(c.size_bytes)}</span>
        </div>
        <div class="row-actions">
          ${button("up", i, "chevron", "Đưa lên", i === 0)}
          ${button("down", i, "chevron", "Đưa xuống", i === clips.length - 1)}
          ${button("del", i, "close", "Bỏ khỏi danh sách")}
        </div>
      </div>`
    )
    .join("");
  renderMs();
}

// The line on top: what is running (with a bar and "Dừng"), how it ended, and what came out of it
function msStrip(text, { progress = 0, file = "" } = {}) {
  const running = extraState.msRunning;
  const failed = !running && !file && !/^Đã dừng/.test(text) ? MS_TABS[extraState.msStripTab || extraState.msMode].failed : "";
  const box = $("msProgressBox");
  box.classList.toggle("done", !!file);
  box.classList.toggle("failed", !!failed);
  box.classList.toggle("ended", !running);
  $("lblMsFailed").textContent = failed;
  $("lblMsFailed").classList.toggle("hidden", !failed);
  if (!running) setStatus(failed || text); // core leaves the status line at "Đang ghép…"
  $("lblMsProgress").textContent = text;
  $("lblMsProgress").title = running ? "" : text; // what ffmpeg says can be longer than the line
  $("msProgressFill").style.width = `${Math.max(0, Math.min(100, progress))}%`;
  $("btnMsStop").classList.toggle("hidden", !running);
  $("btnMsProgressClose").classList.toggle("hidden", running);
  // Many pictures lie in a folder of their own: opening that one is all there is to do
  const kind = /\.mp4$/i.test(file) ? "video" : /\.(png|jpg)$/i.test(file) ? "ảnh" : "";
  if (file) extraState.msLastOut = file;
  $("btnMsOpenOut").textContent = kind ? `Xem ${kind}` : "Mở thư mục";
  $("btnMsOpenOut").classList.toggle("hidden", !file);
  $("btnMsRevealOut").classList.toggle("hidden", !kind);
  renderMs();
}

/* =====================================================================
   STEP 7 — IMAGE STUDIO (REMOVE BG & BATCH RESIZE)
   ===================================================================== */
const IP_MODE_DESC = {
  rembg: "Xóa phông nền, lưu ảnh thành PNG trong suốt.",
  resize: "Đổi kích thước, loại file và độ nén của ảnh.",
};
const IP_FIT_DESC = {
  cover: "Đúng cỡ này, phần thừa ở mép bị cắt.",
  contain: "Không cắt, thu phóng cho vừa cỡ này.",
  width_only: "Không cắt, chiều cao theo tỉ lệ ảnh.",
};

function switchIpMode(mode) {
  extraState.ipMode = mode;
  document.querySelectorAll("#imgProTabs .mode-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === mode);
  });
  $("lblIpModeDesc").textContent = IP_MODE_DESC[mode];
  $("ipPanel").dataset.mode = mode;
  if (!extraState.ipJob) ipStrip(""); // it told how the other kind of work ended
  renderIpStage();
}

function setIpOutDir(dir) {
  extraState.ipOutDir = dir;
  $("lblIpOutDir").textContent = dir;
  $("btnIpChooseDir").title = `${dir}\nBấm để đổi thư mục lưu`;
}

function currentIpFile() {
  if (extraState.ipActiveIdx < 0 || extraState.ipActiveIdx >= extraState.ipFiles.length) return null;
  return extraState.ipFiles[extraState.ipActiveIdx];
}

function renderIpFiles() {
  const files = extraState.ipFiles;
  const f = currentIpFile();
  const many = files.length > 1;
  $("ipPanel").dataset.state = f ? "ready" : "empty";
  $("btnIpBatchRembg").classList.toggle("hidden", !many);
  $("btnIpBatchRembg").textContent = `Tách cả ${files.length} ảnh`;
  $("btnIpRunResize").textContent = many ? `Đổi cỡ ${files.length} ảnh` : "Đổi cỡ ảnh";
  ["btnIpPreviewRembg", "btnIpBatchRembg", "btnIpSaveRembg", "btnIpRunResize"].forEach((id) => { $(id).disabled = !!extraState.ipJob; });

  $("ipFiles").classList.toggle("hidden", !many);
  refill($("ipChips"), files
    .map(
      (x, i) => `
      <div class="ip-chip ${x === f ? "active" : ""}">
        <button class="ip-chip-name" data-ipidx="${i}" title="${escapeHtml(x.name)}">${escapeHtml(x.name)}</button>
        <button class="icon-btn" data-ipdel="${i}" title="Bỏ ảnh này" aria-label="Bỏ ảnh này">${icon("close")}</button>
      </div>`
    )
    .join(""));
  if (!f) return;
  $("lblIpName").textContent = $("lblIpName").title = f.name;
  $("lblIpMeta").textContent = `${f.width}×${f.height} · ${f.format || ""} · ${formatBytes(f.size_bytes)}`;
  renderIpResize();
}

// The settings a picture is cut out with. A result made with other settings is out of date.
function ipCutoutKey() {
  const { ipRembgMode, ipTolerance, ipFeather } = extraState;
  return [ipRembgMode, ipRembgMode === "uniform" ? ipTolerance : "", ipFeather].join(" ");
}

function _setIpImg(id, url) {
  if (!url) $(id).removeAttribute("src");
  else if ($(id).getAttribute("src") !== url) $(id).src = url;
}

// The chosen picture, and beside it the one without its background or what to press to see it.
// A running preview is reported right there; other work, or a preview of a picture that is not on the screen, in the strip.
function renderIpStage() {
  const f = currentIpFile();
  if (!f) return;
  const job = extraState.ipJob;
  const here = !!job && job.path === f.path;
  const busy = here && (job.kind === "preview" || job.key !== f.cutoutKey);
  if (job) ipStrip(here && job.kind === "preview" && extraState.ipMode === "rembg" ? "" : job.text, { running: true });
  const old = !!f.cutoutUrl && f.cutoutKey !== ipCutoutKey();
  $("ipStage").style.setProperty("--ratio", f.width / f.height);
  $("ipStage").style.setProperty("--own-width", `${Math.max(240, f.width)}px`);
  _setIpImg("ipOrigImg", f.preview_url);
  $("ipOrig").classList.toggle("made", !!f.preview_url);
  $("lblIpOrigHint").textContent = f.unread ? "Không mở được ảnh này" : "";
  _setIpImg("ipResultImg", f.cutoutUrl);
  $("ipResult").classList.toggle("made", !!f.cutoutUrl);
  $("ipResult").classList.toggle("busy", busy);
  $("ipResult").classList.toggle("old", old);
  $("lblIpHint").textContent = busy
    ? job.kind === "preview" ? job.text : "Đang tách nền…"
    : old ? "Cài đặt đã đổi, bấm Xem trước" : "Bấm Xem trước để xem kết quả";

  // Resizing: the new size, and the part that is cropped to get there
  const { size, cropX, cropY } = ipNewSize(f);
  const crops = Math.max(cropX, cropY) > 0.001;
  $("lblIpOrig").textContent = extraState.ipMode === "rembg" ? "Ảnh gốc" : `Cỡ mới: ${size.join(" × ")}${crops ? " · phần tối bị cắt" : ""}`;
  $("ipKeep").classList.toggle("hidden", !crops);
  $("ipKeep").style.inset = `${cropY * 50}% ${cropX * 50}%`;
}

function ipWantedSize() {
  return [["inpIpW", 1280], ["inpIpH", 720]].map(([id, usual]) => Math.max(16, Math.min(8192, parseInt($(id).value, 10) || usual)));
}

// What becomes of one picture, by the rules of batch_resize_images: its size, and the share of width and height that is lost
function ipNewSize(f) {
  const [w, h] = ipWantedSize();
  const has = f.width / f.height;
  const wants = w / h;
  if (extraState.ipFit === "cover") return { size: [w, h], cropX: Math.max(0, 1 - wants / has), cropY: Math.max(0, 1 - has / wants) };
  const size = has > wants || extraState.ipFit === "width_only" ? [w, Math.max(1, Math.round(w / has))] : [Math.round(h * has), h];
  return { size, cropX: 0, cropY: 0 };
}

// The settings of "Đổi cỡ ảnh"; those that mean nothing for the chosen pictures are left out
function renderIpResize() {
  const { ipFit, ipFmt, ipFiles } = extraState;
  document.querySelectorAll("#segIpFit .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.value === ipFit));
  document.querySelectorAll("#segIpFmt .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.value === ipFmt));
  $("lblIpFit").textContent = IP_FIT_DESC[ipFit];
  $("inpIpH").classList.toggle("hidden", ipFit === "width_only");
  $("lblIpHAuto").classList.toggle("hidden", ipFit !== "width_only");
  $("ipOrig").classList.toggle("on-white", ipFmt === "jpg");
  $("lblIpNoAlpha").classList.toggle("hidden", ipFmt !== "jpg" || !ipFiles.some((f) => /a$/i.test(f.mode || "")));
  // PNG keeps every pixel as it is: there is no quality to choose
  $("ipQualSection").classList.toggle("hidden", ipFmt === "png" || (ipFmt === "same" && !ipFiles.some((f) => /\.(jpe?g|webp)$/i.test(f.name))));
  renderIpStage();
}

async function selectIpImage(idx) {
  const f = extraState.ipFiles[idx];
  if (!f) return;
  extraState.ipActiveIdx = idx;
  renderIpFiles();
  if (f.preview_url || !api()) return;
  const loaded = await api().load_image_info(f.path); // only the first of several comes with its picture
  if (loaded && loaded.ok) Object.assign(f, loaded.image);
  f.unread = !f.preview_url;
  if (currentIpFile() === f) renderIpFiles();
}

// The line above the buttons: files being made, how it ended, and the file or folder that came out
function ipStrip(text, { running = false, ok = false, file = "", dir = "" } = {}) {
  const box = $("ipStrip");
  box.classList.toggle("hidden", !text);
  box.classList.toggle("ended", !running);
  box.classList.toggle("done", ok);
  box.classList.toggle("failed", !running && !ok);
  $("lblIpStrip").textContent = $("lblIpStrip").title = text;
  const nth = /(\d+)\/(\d+):/.exec(text); // "2/5: name": the second of five pictures
  $("ipStripFill").classList.toggle("processing", !nth);
  $("ipStripFill").style.width = nth ? `${((nth[1] - 0.5) / nth[2]) * 100}%` : "";
  extraState.ipLastOut = { file, dir };
  $("btnIpRevealOut").classList.toggle("hidden", !file && !dir);
  $("btnIpOpenOut").classList.toggle("hidden", !file);
  $("btnIpStripClose").classList.toggle("hidden", running);
}

// One piece of work at a time
function startIpJob(job) {
  extraState.ipJob = job;
  renderIpFiles();
}

function endIpJob(text, how) {
  extraState.ipJob = null;
  ipStrip(text, how);
  renderIpFiles();
}

/* =====================================================================
   STEP 8 — VIETSUB & VOICE-OVER
   ===================================================================== */
const VS_MODE_DESC = {
  live: "Phụ đề nổi cho video đang phát trong trình duyệt.",
  vietsub: "Tạo phụ đề tiếng Việt và lồng tiếng cho video có trong máy.",
  text: "Dịch một đoạn chữ.",
  quick: "Copy chữ ở bất cứ đâu, bản dịch hiện ngay.",
};

function switchVsMode(mode) {
  extraState.vsMode = mode;
  document.querySelectorAll("#vsModeTabs .mode-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === mode);
  });
  $("lblVsModeDesc").textContent = VS_MODE_DESC[mode];
  $("vsLivePanel").classList.toggle("hidden", mode !== "live");
  $("vsVietsubPanel").classList.toggle("hidden", mode !== "vietsub");
  $("vsTextPanel").classList.toggle("hidden", mode !== "text");
  $("vsQuickPanel").classList.toggle("hidden", mode !== "quick");
  if (mode === "live" && !extraState.liveDevicesLoaded) {
    refreshLiveAudioDevices();
  }
}

function updateNavStep8Tag() {
  const text = extraState.liveRunning ? "LIVE" : extraState.vsClipEnabled ? "Ctrl C" : "";
  $("navStep8Tag").textContent = text;
  $("navStep8Tag").title = extraState.liveRunning ? "Phụ đề trên web đang bật" : "Dịch khi copy đang bật";
  $("navStep8Tag").classList.toggle("hidden", !text);
  $("navStep8Tag").classList.toggle("live-red", !!extraState.liveRunning);
}

async function refreshLiveAudioDevices() {
  if (!api()) return;
  try {
    const res = await api().step8_list_audio_devices();
    if (res && res.ok && Array.isArray(res.devices) && res.devices.length) {
      const sel = $("selLiveAudioDev");
      const prev = sel.value;
      sel.innerHTML = res.devices
        .map((d) => `<option value="${d.index}">${escapeHtml(d.name)}</option>`)
        .join("");
      if (Array.from(sel.options).some((o) => o.value === prev)) sel.value = prev;
      extraState.liveDevicesLoaded = true;
    }
  } catch (e) {}
}

function renderLiveState(statusText) {
  const on = !!extraState.liveRunning;
  const paused = !!extraState.livePaused;
  $("vsLiveHero").classList.toggle("active", on && !paused);
  $("lblLiveHeading").textContent = !on ? "Đang tắt" : paused ? "Đang tạm dừng" : "Đang dịch";
  if (statusText) $("lblLiveDesc").textContent = statusText;
  else if (!on) $("lblLiveDesc").textContent = noEars() || "Bật lên rồi mở video trên Chrome hoặc Edge.";
  const btn = $("btnLiveToggle");
  btn.disabled = !on && !!noEars();
  btn.textContent = on ? "Tắt phụ đề" : "Bật phụ đề";
  btn.className = on ? "btn btn-danger" : "btn btn-primary";
  const pBtn = $("btnLivePause");
  pBtn.classList.toggle("hidden", !on);
  pBtn.textContent = paused ? "Chạy tiếp" : "Tạm dừng";
  if (!on) $("liveVuFill").style.width = "0%";
  updateNavStep8Tag();
}

function renderLiveStyleControls() {
  $("rngLiveFontSize").value = String(extraState.liveFontSize);
  $("lblLiveFontSize").textContent = `${extraState.liveFontSize}px`;
  const opPct = Math.round(extraState.liveOpacity * 100);
  $("rngLiveOpacity").value = String(opPct);
  $("lblLiveOpacity").textContent = `${opPct}%`;
  $("togLiveBi").classList.toggle("active", !!extraState.liveBi);
  $("togLiveClickThrough").classList.toggle("active", !!extraState.liveClickThrough);
}

function _liveRow(s, head, latest) {
  return `
    <div class="live-sub-row ${latest ? "latest" : ""}">
      <div class="sub-head">${head}</div>
      <div class="sub-text">${escapeHtml(s.vi || "")}</div>
      ${s.orig && s.orig !== s.vi ? `<div class="sub-orig">${escapeHtml(s.orig)}</div>` : ""}
    </div>`;
}

function renderLiveSubFeed() {
  const box = $("liveSubFeed");
  const list = extraState.liveSubs;
  const part = extraState.livePartial;
  $("lblLiveSubCount").textContent = `${list.length} câu`;
  $("btnLiveCopyAll").disabled = list.length === 0;
  $("btnLiveSaveViSrt").disabled = list.length === 0;
  $("btnLiveSaveBiSrt").disabled = list.length === 0;
  $("liveFeedHead").classList.toggle("hidden", !list.length && !part);
  if (!list.length && !part) {
    box.innerHTML = `<div class="empty-state"><p>Câu nào nghe được sẽ hiện ở đây, xong thì lưu thành file phụ đề.</p></div>`;
    return;
  }
  const langs = (s) => `${escapeHtml(String(s.src_lang || "auto").toUpperCase())} → ${escapeHtml(String(s.dst_lang || "vi").toUpperCase())}`;
  let html = part ? _liveRow(part, `<span>Đang nói · ${langs(part)} · chậm ${((part.latency_ms || 0) / 1000).toFixed(1)} giây</span>`, true) : "";
  html += list
    .map((s, i) => ({ s, i }))
    .reverse()
    .map(({ s, i }, row) => _liveRow(s, `<span>${escapeHtml(s.ts || "")} · ${langs(s)}</span><button class="btn-mini" data-livecopy="${i}">Copy</button>`, !part && row === 0))
    .join("");
  box.innerHTML = html;
}

const isVsVideoFile = () => /\.(mp4|mov|mkv|webm|avi|m4v)$/i.test(extraState.vsVideoPath || "");

function updateVsActionButtons() {
  const hasVid = !!extraState.vsVideoPath;
  const hasSrt = extraState.vsSourceSegments.length > 0;
  const running = extraState.vsRunning;
  const hasRes = !!extraState.vsResult;
  const isVideoFile = isVsVideoFile();

  // The page shows what can be done now: choose a file, make the subtitles, or use them
  $("vsVietsubPanel").dataset.state = hasRes ? "done" : hasVid || hasSrt ? "ready" : "empty";
  $("vsExport").dataset.picture = isVideoFile ? "yes" : "no";

  const auto = $("btnVsRunAuto");
  auto.classList.toggle("hidden", !hasVid);
  auto.disabled = running || !!noEars();
  auto.textContent = hasRes ? "Làm lại" : hasSrt ? "Nghe lại từ video" : "Tạo Vietsub";
  auto.className = `btn ${hasRes || hasSrt ? "btn-secondary" : "btn-primary"}${hasVid ? "" : " hidden"}`;
  const srt = $("btnVsRunSrt");
  srt.disabled = running;
  srt.textContent = hasRes ? "Dịch lại phụ đề" : "Dịch phụ đề";
  srt.className = `btn ${hasRes ? "btn-secondary" : "btn-primary"}${hasSrt ? "" : " hidden"}`;

  $("lblVsHint").textContent = running
    ? "Phụ đề sẽ hiện ở đây để bạn đọc và sửa lại."
    : noEars() && !hasSrt ? `${noEars()} Có sẵn phụ đề .SRT thì bấm Đổi file để mở.`
    : `Bấm ${hasSrt ? "Dịch phụ đề" : "Tạo Vietsub"} để bắt đầu. Phụ đề hiện ở đây cho bạn sửa, rồi ghép vào video hoặc lồng tiếng.`;

  $("btnVsChange").disabled = running;
  $("selVsCut").disabled = running;
  ["btnVsPickMedia", "btnVsUseYt", "btnVsPickSrt", "btnVsPaste"].forEach((id) => { $(id).disabled = running; });
  document.querySelectorAll("#segVsBiOrder .seg-btn").forEach((b) => { b.disabled = running; });

  $("btnVsCopy").disabled = !hasRes;
  document.querySelectorAll("#vsEditor [data-for]").forEach((b) => {
    b.disabled = !hasRes;
    b.classList.toggle("hidden", b.dataset.for !== extraState.vsView);
  });
  $("btnVsBurnSoft").disabled = running || !isVideoFile || !hasRes;
  $("btnVsBurnHard").disabled = running || !isVideoFile || !hasRes;
  $("btnVsDub").disabled = running || !isVideoFile || !hasRes;
}

// The line under the file: what is running (with a bar and "Dừng"), how it ended, and the video that was made
function vsStrip(text, { running = false, progress = 0, ok = false, file = "" } = {}) {
  const box = $("vsProgressBox");
  box.classList.remove("hidden");
  box.classList.toggle("done", ok);
  box.classList.toggle("ended", !running);
  box.classList.toggle("failed", !running && !ok && !/^Đã dừng/.test(text));
  $("lblVsProgress").textContent = text;
  $("vsProgressFill").style.width = `${Math.max(0, Math.min(100, progress))}%`;
  $("btnVsProgressStop").classList.toggle("hidden", !running);
  $("btnVsProgressClose").classList.toggle("hidden", running);
  if (file) extraState.vsLastOut = file;
  $("btnVsOpenOut").classList.toggle("hidden", !file);
  $("btnVsRevealOut").classList.toggle("hidden", !file);
}

// Voice menu follows the "Dịch sang" language (Hoài My / Nam Minh for Vietnamese, Aria / Guy for English...)
// The voices that this PC can use: Microsoft's need a helper of their own
const voicesFor = (lang) => (extraState.vsDubVoices[lang] || []).filter((v) => v.id === "google" || !lacks("has_edge_voices"));

function renderVsDubVoices() {
  const key = String($("selVsDstLang").value || "vi").toLowerCase().split("-")[0];
  const list = voicesFor(key).length ? voicesFor(key) : voicesFor("vi");
  if (!list.length) return;
  const sel = $("selVsDubVoice");
  sel.innerHTML = list.map((v) => `<option value="${escapeHtml(v.id)}">${escapeHtml(v.label)}</option>`).join("");
  if (!list.some((v) => v.id === extraState.vsDubVoice)) extraState.vsDubVoice = list[0].id;
  sel.value = extraState.vsDubVoice;
}

function renderVsDubOptions() {
  $("rngVsDubOrig").value = String(extraState.vsDubOrig);
  $("lblVsDubOrig").textContent = extraState.vsDubOrig > 0 ? `${extraState.vsDubOrig}%` : "Tắt";
  $("togVsDubDuck").classList.toggle("active", extraState.vsDubDuck);
  // Ducking only means something while part of the original is kept
  $("togVsDubDuck").disabled = extraState.vsDubOrig <= 0 || extraState.vsDubOrig >= 100;
  $("togVsDubSub").classList.toggle("active", extraState.vsDubSub);
}

function vsTranslatePayload() {
  extraState.vsAskedLang = $("selVsDstLang").value;
  return {
    segments: extraState.vsSourceSegments,
    video_path: extraState.vsVideoPath,
    src_lang: $("selVsSrcLang").value,
    dst_lang: $("selVsDstLang").value,
    bilingual_order: extraState.vsBiOrder,
    cut_style: $("selVsCut").value,
  };
}

// Another cutting style or bilingual order: cut what we have again, keeping the user's own edits
async function recutVs() {
  if (!api() || extraState.vsRunning) return;
  const no = ++extraState.vsRecutNo;
  const typed = extraState.vsTypedNo;
  const r = await api().step8_recut({
    video_path: extraState.vsVideoPath,
    cut_style: $("selVsCut").value,
    bilingual_order: extraState.vsBiOrder,
    edited: extraState.vsEdits,
  });
  if (no === extraState.vsRecutNo && r && !r.ok && r.error) showToast(r.error, "err");
  if (no !== extraState.vsRecutNo || !extraState.vsResult || !r || !r.ok) return; // a later choice counts
  if (typed !== extraState.vsTypedNo) { // words typed while the answer was on its way
    recutVs();
    return;
  }
  extraState.vsResult = { ...extraState.vsResult, ...r };
  extraState.vsCarried = { typed: extraState.vsEdits.vi_srt, ok: r.corrected };
  renderVsOutput();
  if (extraState.vsEdits.bilingual_srt) showToast("Bản song ngữ bạn đã sửa tay nên được giữ nguyên.", "warn");
}

// Words corrected in the translated track belong into the bilingual track and the plain text as well.
// The translated track itself stays exactly as typed. False: cues were moved, the others keep the old words.
async function carryVsEdits() {
  const result = extraState.vsResult;
  result[extraState.vsView] = $("txtVsOutput").value;
  const typed = extraState.vsEdits.vi_srt;
  if (!typed) return true;
  if (extraState.vsCarried.typed === typed) return extraState.vsCarried.ok;
  const r = await api().step8_recut({
    video_path: extraState.vsVideoPath,
    cut_style: $("selVsCut").value,
    bilingual_order: extraState.vsBiOrder,
    edited: { vi_srt: typed },
  });
  if (r && !r.ok && r.error) {
    showToast(r.error, "err"); // a mistyped time line
    return null;
  }
  if (!r || !r.ok || extraState.vsResult !== result) return true;
  if (r.corrected) {
    ["bilingual_srt", "vi_txt"].forEach((key) => { if (!extraState.vsEdits[key]) result[key] = r[key]; });
  }
  extraState.vsCarried = { typed, ok: r.corrected };
  return r.corrected;
}

function warnVsNotCarried(carried) {
  if (carried || extraState.vsEdits.bilingual_srt) return;
  showToast("Bạn đã đổi mốc thời gian ở mục Bản dịch nên bản song ngữ vẫn là chữ cũ. Sửa thẳng ở mục Song ngữ nhé.", "warn");
}

function renderVsOutput() {
  const r = extraState.vsResult;
  if (r) {
    $("txtVsOutput").value = r[extraState.vsView] || "";
    $("lblVsSegCount").textContent = `${r.count || 0} phụ đề${r.detected_lang ? ` · nghe ra ${langNameOf(r.detected_lang)}` : ""}`;
  }
  updateVsActionButtons();
}

// "en" -> "tiếng Anh", from the menu of languages
function langNameOf(code) {
  const wanted = String(code).toLowerCase();
  const found = [...$("selVsSrcLang").options].find((o) => o.value.toLowerCase() === wanted || o.value.toLowerCase().split("-")[0] === wanted);
  return (found ? found.text : new Intl.DisplayNames(["vi"], { type: "language" }).of(code) || code).replace(/^T/, "t");
}

function clearVsResult() {
  extraState.vsResult = null;
  extraState.vsEdits = {};
  extraState.vsCarried = {};
  extraState.vsRecutNo++;
  extraState.vsResultFor = "";
  extraState.vsAside = null; // another source: nothing old may come back
  $("txtVsOutput").value = "";
}

// A new run that is refused, stopped or fails gives the finished (and corrected) text back
function putVsAside() {
  const { vsResult, vsEdits, vsResultFor, vsResultLang } = extraState;
  if (vsResult) vsResult[extraState.vsView] = $("txtVsOutput").value;
  clearVsResult();
  extraState.vsAside = vsResult ? { vsResult, vsEdits, vsResultFor, vsResultLang } : null;
}

function bringVsBack() {
  if (!extraState.vsAside) return;
  Object.assign(extraState, extraState.vsAside);
  extraState.vsAside = null;
  renderVsOutput();
}

// Text made from a sound file goes with its video, and the text of a clip with Step 2's cleaned copy of it
function _sameSpeech(was, now) {
  const [a, b] = [was, now].map((path) => path.replace(/^.*[\\/]/, "").replace(/( \(\d+\))?\.\w+$/, ""));
  const cleaned = (x, y) => x === `${y}_clean` || (x.length > 150 && x.endsWith("_clean") && y.startsWith(x.slice(0, -6))); // a long name was cut to make room for the ending
  return /\.(mp3|wav|m4a|ogg|opus|flac|aac)$/i.test(was) || cleaned(a, b) || cleaned(b, a);
}

// The file the page works on: its name, and what is known about it
function renderVsSource(meta) {
  const video = extraState.vsVideoName;
  $("lblVsSource").textContent = video || extraState.vsSrtName;
  $("lblVsSource").title = extraState.vsVideoPath || extraState.vsSrtPath;
  $("lblVsSourceMeta").textContent = meta;
  $("icoVsSource").setAttribute("href", isVsVideoFile() ? "#i-film" : video ? "#i-music" : "#i-file-text");
}

// What was corrected by hand goes into the save folder before another clip or .srt takes its place
async function saveVsEdits() {
  const { vsEdits, vsResultFor, vsSrtPath, vsOutDir } = extraState;
  const saved = [], lost = [];
  for (const [key, ext, suffix] of [["vi_srt", "srt", "_vi"], ["bilingual_srt", "srt", "_songngu"], ["vi_txt", "txt", "_vi"]]) {
    if (!vsEdits[key]) continue;
    const r = await api().step8_save_file(vsEdits[key], ext, vsResultFor || vsSrtPath, suffix, vsOutDir);
    if (r.ok) saved.push(r.output_name);
    else lost.push(vsEdits[key]);
  }
  if (lost.length) {
    await api().write_clipboard(lost.join("\n\n"));
    showToast("Chưa lưu được bản bạn sửa tay nên app đã copy nó. Dán ra chỗ khác để giữ lại nhé.", "err");
  }
  if (saved.length) showToast(`Bản bạn sửa tay đã được lưu thành ${saved.join(", ")}.`, "ok");
}

function setVsVideoSource(res) {
  if (!res || !res.ok || extraState.vsRunning) return;
  const { vsResultFor, vsKept } = extraState;
  if (vsResultFor && vsResultFor !== res.path && !_sameSpeech(vsResultFor, res.path)) { // these lines belong to another clip
    saveVsEdits();
    putVsAside();
    extraState.vsKept = extraState.vsAside;
    extraState.vsAside = null;
    if (extraState.vsKept) showToast("Phụ đề của clip trước đã được cất đi. Chọn lại clip đó là có lại.");
  } else if (!extraState.vsResult && vsKept && vsKept.vsResultFor === res.path) { // the other clip was a mistake
    Object.assign(extraState, vsKept);
    extraState.vsKept = null;
  }
  $("vsProgressBox").classList.add("hidden"); // it spoke of the clip before
  if (extraState.vsResult) extraState.vsResultFor = res.path;
  if (!extraState.vsResult && !extraState.vsVideoPath && extraState.vsSrtPath) { // the .srt was opened first, now its clip
    extraState.vsVideoPath = res.path;
    extraState.vsVideoName = res.name;
    setVsSrtSource(extraState.vsSrtName, extraState.vsSrtPath, extraState.vsSourceSegments, true);
    return;
  }
  extraState.vsVideoPath = res.path;
  extraState.vsVideoName = res.name;
  extraState.vsSrtPath = "";
  extraState.vsSrtName = "";
  extraState.vsSourceSegments = [];
  renderVsSource(formatBytes(res.size_bytes));
  renderVsOutput();
  if (extraState.vsResult) recutVs(); // a tall clip needs shorter lines than a wide one
}

function setVsSrtSource(name, path, segments, keepVideo = false, count = segments.length) {
  saveVsEdits();
  clearVsResult();
  if (!keepVideo) {
    extraState.vsVideoPath = "";
    extraState.vsVideoName = "";
  }
  extraState.vsSrtPath = path || "";
  extraState.vsSrtName = name || "subtitles.srt";
  extraState.vsSourceSegments = segments || [];
  renderVsSource(extraState.vsVideoName ? `Kèm phụ đề: ${extraState.vsSrtName}, ${count} câu` : `${count} câu, chưa dịch`);
  updateVsActionButtons();
}

function renderVsClipState() {
  const on = !!extraState.vsClipEnabled;
  $("vsClipHero").classList.toggle("active", on);
  $("lblVsClipHeading").textContent = on ? "Đang bật" : "Đang tắt";
  const btn = $("btnVsToggleClip");
  btn.textContent = on ? "Tắt" : "Bật dịch khi copy";
  btn.className = on ? "btn btn-danger" : "btn btn-primary";
  $("togVsTwoWay").classList.toggle("active", !!extraState.vsTwoWay);
  updateNavStep8Tag();
}

function renderVsClipHistory() {
  const items = extraState.vsClipHistory;
  $("lblVsClipCount").textContent = `${items.length} câu`;
  $("clipHistHead").classList.toggle("hidden", !items.length);
  $("vsClipHistory").innerHTML = !items.length
    ? `<div class="empty-state"><p>Bản dịch gần đây sẽ hiện ở đây.</p></div>`
    : items
        .map(
          (it, idx) => `
      <div class="live-sub-row ${idx === 0 ? "latest" : ""}">
        <div class="sub-head"><span>${escapeHtml(it.ts || "")} · ${escapeHtml(String(it.src_lang || "auto").toUpperCase())} → ${escapeHtml(String(it.dst_lang || "vi").toUpperCase())}</span><button class="btn-mini" data-vscopy="${idx}">Copy</button></div>
        <div class="sub-text">${escapeHtml(it.translated || "")}</div>
        <div class="sub-orig">${escapeHtml(it.original || "")}</div>
      </div>`
        )
        .join("");
}

/* =====================================================================
   EVENT RECEIVER & INITIALIZATION FOR STEPS 4-7
   ===================================================================== */
window.__onExtraEvent = function (event) {
  switch (event.type) {
    case "sys_task_state": {
      const before = extraState.sysTask;
      if (event.running && event.task) extraState.sysTask = event.task;
      showSysTask(event.text || "", { running: !!event.running, ok: !!event.ok, path: event.path || "", percent: event.percent });
      if (!event.running) {
        extraState.sysTask = "";
        keepRows((r) => r.state === "done" || r.state === "failed"); // no row goes on turning
      }
      if (before !== extraState.sysTask) renderStep4();
      if (!event.running && ["drivers", "restore"].includes(event.task)) runHardwareScan(); // the machine now shows another version
      break;
    }
    case "care": {
      const looked = extraState.care[event.part].checking && !event.data.checking;
      extraState.care[event.part] = event.data;
      if (event.part === "apps" && looked) { // a program that is not offered any more is not picked either
        const offered = [...event.data.updates, ...absentApps()].map((a) => a.id);
        extraState.wingetSelected.forEach((id) => offered.includes(id) || extraState.wingetSelected.delete(id));
      }
      if (looked && extraState.sysTask !== event.part) keepRows((r) => r.part !== event.part);
      renderStep4();
      break;
    }
    case "care_row": {
      const before = sysRow(event.key).state;
      extraState.sysRows[event.key] = event;
      if (event.state === "done") extraState.wingetSelected.delete(event.key);
      const row = [...document.querySelectorAll("#page-step4_sys_driver [data-row]")].find((el) => el.dataset.row === event.key);
      if (before !== event.state) renderStep4();
      else if (row) row.querySelector(".row-mark").innerHTML = rowMark(event.key);
      break;
    }
    case "care_news":
      if (state.activePage !== "step4_sys_driver") showToast(event.text, "info");
      break;
    case "whisper_state":
      extraState.whisperRunning = !!event.running;
      if (event.running) whisperStrip(event.text || "Đang mở bộ nghe…", { running: true });
      renderWhisperView();
      break;
    case "whisper_event": {
      const ev = event.ev || {};
      if (ev.event === "status" && ev.text) {
        whisperStrip(ev.text, { running: true });
      } else if (ev.event === "info") {
        extraState.whisperHeard = ev.language || "";
        extraState.whisperLength = ev.duration || 0;
        showWhisperProgress(0);
      } else if (ev.event === "segment") {
        if (ev.index === 1) extraState.whisperSegments = []; // started over on the CPU
        extraState.whisperSegments.push(ev);
        showWhisperProgress(ev.end);
        renderWhisperView();
      }
      break;
    }
    case "whisper_done": {
      const r = event.result || {};
      if (r.cues) { // a stopped run keeps what it has so far
        extraState.whisperRaw = r.segments || [];
        extraState.whisperTxt = r.txt || "";
        extraState.whisperSegments = r.cues;
      }
      const count = extraState.whisperSegments.length;
      if (count) extraState.whisperKept = null; // "Cắt câu" now works on this one
      if (event.ok && count) endWhisperRun("");
      else endWhisperRun(r.cancelled && count ? `Đã dừng. Giữ lại ${count} phụ đề đã chép.` : event.error || event.text || "Đã dừng.");
      break;
    }
    case "whisper_embed_state":
      extraState.whisperExporting = true;
      if (!extraState.whisperRunning) whisperStrip(event.text, { running: true, progress: event.progress });
      break;
    case "whisper_embed_done":
      extraState.whisperExporting = !!event.more;
      if (!extraState.whisperRunning && !event.more) whisperStrip(event.text, { file: event.output_path || "" }); // else the line belongs to what still runs
      break;
    case "media_studio_state":
      extraState.msRunning = !!event.running;
      msStrip(event.text || "Đang xử lý…", { progress: event.progress || 0 });
      break;
    case "media_studio_done":
      extraState.msRunning = false;
      msStrip(event.text || (event.ok ? "Đã xong." : "Đã dừng."), { file: (event.ok && event.output_path) || "" });
      break;
    case "rembg_state": {
      const job = extraState.ipJob;
      if (!job || !event.text) break;
      job.text = event.text;
      renderIpStage();
      break;
    }
    case "rembg_done": {
      const job = extraState.ipJob || {};
      const f = extraState.ipFiles.find((x) => x.path === job.path);
      if (event.ok && event.preview_url && f) Object.assign(f, { cutoutUrl: event.preview_url, cutoutKey: job.key });
      if (job.kind === "batch") endIpJob(event.text, { ok: event.ok, dir: event.output_path });
      else if (!event.ok) endIpJob(event.error || "Không tách được nền.");
      else if (event.saved) endIpJob(`Đã lưu ${event.output_name}`, { ok: true, file: event.output_path });
      else endIpJob(""); // the picture itself is the answer
      break;
    }
    case "vietsub_state":
    case "vietsub_burn_state":
      extraState.vsRunning = !!event.running;
      vsStrip(event.text || "Đang xử lý…", { running: !!event.running, progress: event.progress || 0 });
      updateVsActionButtons();
      break;
    case "vietsub_done":
      extraState.vsRunning = false;
      if (event.ok && event.result) {
        extraState.vsResult = event.result;
        extraState.vsResultFor = extraState.vsVideoPath;
        extraState.vsAside = null;
        extraState.vsKept = null; // the voice now has the sentences of this translation
        extraState.vsResultLang = extraState.vsAskedLang || $("selVsDstLang").value;
        extraState.vsEdits = {};
        extraState.vsCarried = {};
        $("vsProgressBox").classList.add("hidden"); // the subtitles themselves are the answer
        renderVsOutput();
      } else {
        vsStrip(event.error || "Đã dừng.");
        if (event.segments && event.segments.length) {
          // The speech is already written down, only the translation is missing
          const aside = extraState.vsAside;
          setVsSrtSource("bản nghe được, chưa dịch", "", event.segments, true);
          extraState.vsAside = aside;
        }
        bringVsBack();
        updateVsActionButtons();
      }
      break;
    case "vietsub_burn_done":
      extraState.vsRunning = false;
      if (event.ok && event.output_path) vsStrip(event.text || "Đã xuất video", { ok: true, file: event.output_path });
      else vsStrip(event.text || "Đã dừng.");
      updateVsActionButtons();
      break;
    case "clip_translate_state":
      extraState.vsClipEnabled = !!event.enabled;
      extraState.vsTwoWay = !!event.auto_vi_to_en;
      renderVsClipState();
      break;
    case "clip_translate_item":
      if (event.item) {
        extraState.vsClipHistory.unshift(event.item);
        if (extraState.vsClipHistory.length > 40) extraState.vsClipHistory.length = 40;
        renderVsClipHistory();
      }
      break;
    case "clip_translate_cleared":
      extraState.vsClipHistory = [];
      renderVsClipHistory();
      break;
    case "live_vietsub_state":
      extraState.liveRunning = !!event.running;
      extraState.livePaused = !!event.paused;
      renderLiveState(event.text || "");
      break;
    case "live_vietsub_status":
      if (event.text) $("lblLiveDesc").textContent = event.text;
      break;
    case "live_vietsub_ready":
      extraState.liveRunning = true;
      renderLiveState(event.text || `Đang nghe trực tiếp (${event.device || "AI"})!`);
      break;
    case "live_vietsub_level":
      $("liveVuFill").style.width = `${Math.max(4, Math.min(100, Math.round((event.rms || 0) * 100)))}%`;
      break;
    case "live_vietsub_paused":
      extraState.livePaused = !!event.paused;
      renderLiveState();
      break;
    case "live_vietsub_sub":
      if (event.sub) {
        if (event.sub.partial) {
          extraState.livePartial = event.sub;
        } else {
          extraState.livePartial = null;
          extraState.liveSubs.push(event.sub);
          if (extraState.liveSubs.length > 400) extraState.liveSubs.shift();
        }
        renderLiveSubFeed();
      }
      break;
    case "live_vietsub_style":
      extraState.liveBi = !!event.bilingual;
      extraState.liveFontSize = event.font_size || extraState.liveFontSize;
      extraState.liveOpacity = event.opacity || extraState.liveOpacity;
      extraState.liveClickThrough = !!event.clickthrough;
      renderLiveStyleControls();
      break;
    case "live_vietsub_cleared":
      extraState.liveSubs = [];
      extraState.livePartial = null;
      renderLiveSubFeed();
      break;
  }
};

function setIpRembgMode(mode) {
  extraState.ipRembgMode = mode;
  document.querySelectorAll("#ipRembgModeGroup [data-rmode]").forEach((x) => x.classList.toggle("active", x.dataset.rmode === mode));
  $("ipTolSection").classList.toggle("hidden", mode !== "uniform");
}

WHEN_TOOLS_KNOWN.push(() => {
  const cutter = document.querySelector('#ipRembgModeGroup [data-rmode="ai"]');
  cutter.disabled = lacks("has_onnxruntime");
  cutter.lastElementChild.textContent = cutter.disabled ? state.env.no.cutter : "Hợp với người, con vật, đồ vật";
  if (cutter.disabled) setIpRembgMode("uniform");
  $("vsGpuBadge").textContent = hearsWith();
  updateWhisperPage();
  updateVsActionButtons();
  renderLiveState();
  renderVsDubVoices();
});

window.__initStudioExtra = function (boot) {
  if (boot.sys_driver && boot.sys_driver.backup_dir) extraState.sysBackupDir = boot.sys_driver.backup_dir;
  $("lblSysBackupDir").textContent = extraState.sysBackupDir;
  $("lblSysModeDesc").textContent = SYS_TABS[extraState.sysMode].desc;
  if (boot.care) extraState.care = boot.care;
  renderStep4();

  if (boot.whisper) {
    if (boot.whisper.output_dir) extraState.whisperOutDir = boot.whisper.output_dir;
    if (boot.whisper.model) $("selWhisperModel").value = boot.whisper.model;
    if (boot.whisper.language) $("selWhisperLang").value = boot.whisper.language;
    if (boot.whisper.task) extraState.whisperTask = boot.whisper.task;
    document.querySelectorAll("#segWhisperTask .seg-btn").forEach((x) => x.classList.toggle("active", x.dataset.value === extraState.whisperTask));
    if (boot.whisper.cut_style) $("selWhisperCut").value = boot.whisper.cut_style;
  }
  renderWhisperOutDir();
  updateWhisperPage();

  if (boot.media_studio && boot.media_studio.output_dir) extraState.msOutDir = boot.media_studio.output_dir;
  $("lblMsOutDir").textContent = extraState.msOutDir;
  switchMsMode(extraState.msMode);

  setIpOutDir((boot.image_studio && boot.image_studio.output_dir) || extraState.ipOutDir);
  if (boot.resize_presets) extraState.resizePresets = boot.resize_presets;
  switchIpMode(extraState.ipMode);
  renderIpFiles();

  // Step 8 boot state
  if (boot.vietsub) {
    if (boot.vietsub.output_dir) extraState.vsOutDir = boot.vietsub.output_dir;
    if (boot.vietsub.whisper_model) $("selVsModel").value = boot.vietsub.whisper_model;
    if (boot.vietsub.src_lang) $("selVsSrcLang").value = boot.vietsub.src_lang;
    if (boot.vietsub.dst_lang) $("selVsDstLang").value = boot.vietsub.dst_lang;
    if (boot.vietsub.bilingual_order) extraState.vsBiOrder = boot.vietsub.bilingual_order;
    if (boot.vietsub.cut_style) $("selVsCut").value = boot.vietsub.cut_style;
    if (boot.vietsub.sub_scale) {
      $("rngVsSubScale").value = String(boot.vietsub.sub_scale);
      extraState.vsSubScale = parseInt($("rngVsSubScale").value, 10);
      $("lblVsSubScale").textContent = `${extraState.vsSubScale}%`;
    }
    extraState.vsBoxStyle = boot.vietsub.box_style !== false;
    $("togVsBoxStyle").classList.toggle("active", extraState.vsBoxStyle);
    extraState.vsTwoWay = boot.vietsub.auto_vi_to_en !== false;
    if (boot.vietsub.dub_voice) extraState.vsDubVoice = boot.vietsub.dub_voice;
    if (boot.vietsub.dub_orig_volume != null) {
      const pct = parseInt(boot.vietsub.dub_orig_volume, 10);
      extraState.vsDubOrig = Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : 15;
    }
    extraState.vsDubDuck = boot.vietsub.dub_duck !== false;
    extraState.vsDubSub = boot.vietsub.dub_with_sub === true;
    if (boot.vietsub.live_model) $("selLiveModel").value = boot.vietsub.live_model;
    if (boot.vietsub.live_src_lang) $("selLiveSrcLang").value = boot.vietsub.live_src_lang;
    if (boot.vietsub.live_dst_lang) $("selLiveDstLang").value = boot.vietsub.live_dst_lang;
    if (boot.vietsub.live_speed) extraState.liveSpeed = boot.vietsub.live_speed;
    extraState.liveBi = boot.vietsub.live_bilingual !== false;
    if (boot.vietsub.live_font_size) extraState.liveFontSize = parseInt(boot.vietsub.live_font_size, 10) || 24;
    if (boot.vietsub.live_opacity) extraState.liveOpacity = parseFloat(boot.vietsub.live_opacity) || 0.88;
  }
  if (boot.dub_voices) extraState.vsDubVoices = boot.dub_voices;
  renderVsDubVoices();
  renderVsDubOptions();
  $("lblVsOutDir").textContent = extraState.vsOutDir;
  document.querySelectorAll("#segVsBiOrder .seg-btn").forEach((x) => x.classList.toggle("active", x.dataset.value === extraState.vsBiOrder));
  document.querySelectorAll("#segLiveSpeed .seg-btn").forEach((x) => x.classList.toggle("active", x.dataset.value === extraState.liveSpeed));
  extraState.vsClipEnabled = !!boot.clip_translate_enabled;
  extraState.vsClipHistory = boot.clip_history || [];
  extraState.liveRunning = !!boot.live_running;
  extraState.livePaused = !!boot.live_paused;
  extraState.liveSubs = boot.live_subs || [];
  $("lblVsModeDesc").textContent = VS_MODE_DESC[extraState.vsMode];
  updateVsActionButtons();
  renderVsClipState();
  renderVsClipHistory();
  renderLiveState();
  renderLiveStyleControls();
  renderLiveSubFeed();
  refreshLiveAudioDevices();

  // --- Bind Step 4 Events ---
  $("sysModeTabs").addEventListener("click", (e) => {
    const btn = e.target.closest(".mode-tab");
    if (btn) switchSysMode(btn.dataset.mode);
  });
  $("btnSysLook").addEventListener("click", () => {
    if (!api()) return;
    api().step4_look("drivers");
    runHardwareScan();
  });
  $("togSysAuto").addEventListener("click", () => {
    if (!api()) return;
    extraState.care.auto = !extraState.care.auto;
    api().step4_set_auto(extraState.care.auto);
    renderDrivers();
    lookAtStep4();
  });
  $("btnSysWayBack").addEventListener("click", () => api() && api().step4_device_manager());
  $("btnSysUnskip").addEventListener("click", () => api() && api().step4_unskip_drivers());
  $("sysDrvList").addEventListener("click", (e) => {
    const skip = e.target.closest("[data-skip]");
    if (!skip || !api()) return;
    e.preventDefault(); // it stands inside the row's label
    if (e.detail < 2) api().step4_skip_driver(skip.dataset.skip); // the second press of a double click would hit the next row
  });
  const onTick = (list, change) =>
    $(list).addEventListener("change", (e) => {
      const row = e.target.closest("[data-row]");
      if (!row) return;
      change(row.dataset.row, e.target.checked);
      renderSysButtons();
    });
  const putOff = (off) => (key, on) => (on ? off.delete(key) : off.add(key));
  onTick("sysDrvList", putOff(extraState.drvOff));
  onTick("wingetGrid", (key, on) => (on ? extraState.wingetSelected.add(key) : extraState.wingetSelected.delete(key)));
  $("btnSysInstall").addEventListener("click", () => {
    const keys = extraState.care.drivers.updates.map((r) => r.key).filter(isPicked.drivers);
    startSysTask("drivers", (a) => a.step4_install_drivers(keys));
  });
  $("btnSysStop").addEventListener("click", () => {
    if (!api()) return;
    $("btnSysStop").disabled = true;
    $("sysTaskText").textContent = "Đang dừng…";
    api().step4_stop();
  });
  $("btnSysChooseBackupDir").addEventListener("click", async () => {
    if (!api()) return;
    const d = await api().choose_folder("sys_driver");
    if (d) {
      extraState.sysBackupDir = d;
      $("lblSysBackupDir").textContent = d;
    }
  });
  $("btnSysOpenBackupDir").addEventListener("click", () => api() && api().open_output_dir(extraState.sysBackupDir));
  $("btnSysBackupDrivers").addEventListener("click", () => startSysTask("backup", (a) => a.step4_backup_drivers(extraState.sysBackupDir)));
  $("btnSysRestoreDrivers").addEventListener("click", () => startSysTask("restore", (a) => a.step4_restore_drivers()));
  $("btnSysOpenBackup").addEventListener("click", () => api() && extraState.sysLastPath && api().open_output_dir(extraState.sysLastPath));
  $("btnSysTaskClose").addEventListener("click", () => {
    $("sysTaskBanner").classList.add("hidden");
  });
  $("sysVendorLinks").addEventListener("click", (e) => {
    const b = e.target.closest("[data-openurl]");
    if (b && api()) api().step4_open_url(b.dataset.openurl);
  });

  $("btnWingetRefresh").addEventListener("click", () => api() && api().step4_look("apps"));
  $("btnWingetSelectAll").addEventListener("click", () => {
    extraState.care.apps.updates.forEach((a) => extraState.wingetSelected.add(a.id));
    renderStep4();
  });
  $("wingetGrid").addEventListener("click", (e) => {
    if (!e.target.closest("[data-pick-absent]")) return;
    absentApps().forEach((a) => isDone(a.id) || extraState.wingetSelected.add(a.id));
    renderStep4();
  });
  $("btnWingetClearSel").addEventListener("click", () => {
    extraState.wingetSelected.clear();
    renderStep4();
  });
  $("btnWingetInstall").addEventListener("click", () => {
    const ids = [...extraState.wingetSelected].filter((id) => !isDone(id));
    startSysTask("apps", (a) => a.step4_install_apps(ids));
  });

  // --- Bind Step 5 (Whisper) Events ---
  $("btnWhisperChooseDir").addEventListener("click", async () => {
    if (!api()) return;
    const d = await api().choose_folder("whisper");
    if (d) {
      extraState.whisperOutDir = d;
      renderWhisperOutDir();
    }
  });
  $("btnWhisperOpenDir").addEventListener("click", () => api() && api().open_output_dir(extraState.whisperOutDir));
  // Where the file comes from. The start page and the "Đổi file" menu offer the same three ways.
  const _pickWhisper = {
    media: async (paths) => setWhisperMedia(await api().step5_pick_media(paths)),
    yt: async () => {
      const r = await api().step5_use_last_youtube();
      if (r && r.ok) setWhisperMedia(r);
      else showToast((r && r.error) || "Chưa có video từ Bước 1.", "warn");
    },
    paste: async () => {
      const r = await api().step5_paste_media();
      if (r && r.ok) setWhisperMedia(r);
      else showToast((r && r.error) || "Chưa có file nào được copy.", "warn");
    },
  };
  document.querySelectorAll("[data-whisper-pick]").forEach((b) => b.addEventListener("click", () => api() && _pickWhisper[b.dataset.whisperPick]([])));
  FILE_OPENERS[5] = (files) => {
    if (extraState.whisperRunning) return showToast("Đang nghe dở file trước. Đợi xong hoặc bấm Dừng rồi thả lại.", "warn");
    onlyFirst(files, "nghe một file");
    return _pickWhisper.media([files[0].path]);
  };
  $("segWhisperTask").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    extraState.whisperTask = b.dataset.value;
    document.querySelectorAll("#segWhisperTask .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
  });
  $("segWhisperView").addEventListener("click", (e) => {
    const b = e.target.closest(".mini-seg-btn");
    if (!b) return;
    extraState.whisperView = b.dataset.view;
    document.querySelectorAll("#segWhisperView .mini-seg-btn").forEach((x) => x.classList.toggle("active", x === b));
    renderWhisperView();
  });
  $("btnWhisperStart").addEventListener("click", async () => {
    if (!api() || !extraState.whisperPath || extraState.whisperRunning) return;
    extraState.whisperAside = takeWhisperText();
    extraState.whisperInto = extraState.whisperTask === "translate" ? "en" : "";
    extraState.whisperRunning = true; // at once: the second half of a double click must not start it again
    extraState.whisperFollow = true;
    whisperStrip("Đang mở bộ nghe…", { running: true });
    renderWhisperView();
    let r = null;
    try {
      r = await api().step5_start_transcribe({
        path: extraState.whisperPath,
        model: $("selWhisperModel").value,
        language: $("selWhisperLang").value,
        task: extraState.whisperTask,
        cut_style: $("selWhisperCut").value,
      });
    } finally {
      if (!r || !r.ok) endWhisperRun((r && r.error) || "Chưa bắt đầu được, bấm lại lần nữa nhé.");
    }
  });
  $("btnWhisperStop").addEventListener("click", () => api() && (extraState.whisperRunning ? api().step5_stop_transcribe() : api().step5_stop_embed()));
  $("btnWhisperOpenOut").addEventListener("click", () => api() && api().open_file_path(extraState.whisperLastOut));
  $("btnWhisperRevealOut").addEventListener("click", () => api() && api().reveal_file_path(extraState.whisperLastOut));
  $("btnWhisperStripClose").addEventListener("click", () => {
    $("whisperStrip").classList.add("hidden");
    updateWhisperPage();
  });
  $("selWhisperCut").addEventListener("change", async (e) => {
    if (!api() || extraState.whisperRunning) return;
    const r = await api().step5_recut(e.target.value);
    if (r && r.ok && extraState.whisperRaw.length) {
      extraState.whisperSegments = r.cues;
      renderWhisperView();
    } else if (r && r.ok && extraState.whisperSegments.length) {
      showToast("Bạn đã sửa tay phụ đề nên cách cắt câu được giữ nguyên.", "warn");
    } else if (extraState.whisperSegments.length) {
      showToast("Phụ đề này giữ cách cắt cũ. Bấm Làm lại để cắt kiểu mới.", "warn");
    }
  });
  $("txtWhisperOutput").addEventListener("input", () => {
    if (extraState.whisperView === "txt") {
      extraState.whisperTxt = $("txtWhisperOutput").value; // still there after a look at another view
      return;
    }
    const cues = _readSrt($("txtWhisperOutput").value);
    if (!cues.length) return;
    extraState.whisperSegments = cues;
    extraState.whisperRaw = []; // Step 8 and the other views take the corrected lines
    extraState.whisperTxt = "";
    updateWhisperPage();
  });
  $("txtWhisperOutput").addEventListener("scroll", ({ target: ta }) => {
    extraState.whisperFollow = ta.scrollHeight - ta.scrollTop - ta.clientHeight < 40;
  });
  $("btnWhisperCopy").addEventListener("click", async () => {
    if (!api()) return;
    await api().write_clipboard($("txtWhisperOutput").value);
    showToast("Đã copy.", "ok");
  });
  // A time line typed wrong takes its whole subtitle away: say so instead of writing the file without it
  const twoClocks = /^\s*\d{1,3}\s*:\s*\d{2}\s*:\s*\d{2}\S*\W{1,8}\d{1,3}\s*:\s*\d{2}\s*:\s*\d{2}/; // as Step 8 finds them
  const _wrongTime = () => {
    const row = extraState.whisperView !== "txt" && $("txtWhisperOutput").value.split("\n").find((r) => (r.includes("-->") || twoClocks.test(r)) && !_readSrt(`${r}\nx`).length);
    if (row) showToast(`Dòng thời gian “${row.trim().slice(0, 60)}” bị sai. Đúng dạng là 00:00:04,000 --> 00:00:06,000. Sửa lại rồi bấm lần nữa.`, "warn");
    return !!row;
  };
  $("btnWhisperSave").addEventListener("click", async () => {
    if (!api() || _wrongTime()) return;
    const view = extraState.whisperView;
    const text = view === "txt" ? $("txtWhisperOutput").value : _buildWhisperText(view, extraState.whisperSegments);
    _toastSaved(await api().step5_save_output(text, view, extraState.whisperPath, extraState.whisperOutDir));
  });
  const _embedWhisper = async (hard) => {
    if (!api() || _wrongTime()) return;
    const srt = _buildWhisperText("srt", extraState.whisperSegments);
    const r = await api().step5_embed_srt(extraState.whisperPath, srt, hard, extraState.whisperOutDir);
    if (r && !r.ok && r.error) showToast(r.error, r.busy ? "warn" : "err");
  };
  $("btnWhisperEmbedSoft").addEventListener("click", () => _embedWhisper(false));
  $("btnWhisperEmbedHard").addEventListener("click", () => _embedWhisper(true));
  $("btnWhisperSendVietsub").addEventListener("click", async () => {
    if (!api() || !extraState.whisperSegments.length) return;
    if (extraState.vsRunning) {
      showToast("Bước 8 đang chạy. Đợi xong hoặc bấm Dừng rồi chuyển sang.", "warn");
      return;
    }
    if (extraState.whisperPath) {
      extraState.vsVideoPath = extraState.whisperPath;
      extraState.vsVideoName = extraState.whisperName || "video";
    }
    const segments = extraState.whisperRaw.length ? extraState.whisperRaw : extraState.whisperSegments;
    setVsSrtSource("vừa bóc băng", "", segments.slice(), !!extraState.whisperPath, extraState.whisperSegments.length);
    switchPage("step8_vietsub");
    switchVsMode("vietsub");
    extraState.vsEdits = {};
    const r = await api().step8_translate_segments(vsTranslatePayload());
    if (r && !r.ok && r.error) showToast(r.error, "err");
  });

  $("selVsDstLang").addEventListener("change", updateWhisperPage); // the main button names it

  // --- Bind Step 6 (Cut, Join, Pictures) Events ---
  $("mediaStudioTabs").addEventListener("click", (e) => {
    const b = e.target.closest(".mode-tab");
    if (b) switchMsMode(b.dataset.mode);
  });
  $("btnMsChooseDir").addEventListener("click", async () => {
    if (!api()) return;
    const d = await api().choose_folder("media_studio");
    if (d) {
      extraState.msOutDir = d;
      $("lblMsOutDir").textContent = d;
    }
  });
  $("btnMsOpenDir").addEventListener("click", () => api() && api().open_output_dir(extraState.msOutDir));

  // Where clips come from. The start page, the "Đổi video" menu and the head of the list offer the same two ways.
  const _openMs = async (how, paths = []) => {
    if (!api()) return;
    const mode = extraState.msMode;
    const r = how === "paste" ? await api().paste_video_from_clipboard() : await api().pick_videos(paths);
    const files = (r && r.ok && r.files) || [];
    if (!files.length) {
      if (r && r.error) showToast(r.error, "warn");
    } else if (mode === "merge") {
      extraState.msMergeClips.push(...files);
      renderMsMergeList();
    } else {
      setMsVideo(files[0]);
      if (files.length > 1) showToast(`Mục này làm từng video một, app mở ${files[0].name}.`, "warn");
    }
  };
  document.querySelectorAll("[data-ms-pick]").forEach((b) => b.addEventListener("click", () => _openMs(b.dataset.msPick)));
  FILE_OPENERS[6] = (files) => {
    if (files.length > 1) switchMsMode("merge");
    return _openMs("files", files.map((f) => f.path));
  };

  const _seekMs = (t) => {
    extraState.msCurTime = extraState.msFrameTime = Math.min(t, extraState.msVideo.duration || t);
    renderMs();
    clearTimeout(_msSeekTimer);
    _msSeekTimer = setTimeout(() => api() && showMsFrame(), 180);
  };
  $("rngMsTime").addEventListener("input", (e) => _seekMs(parseFloat(e.target.value)));
  const _markMs = (id, sec) => {
    const most = (extraState.msVideo.duration || Infinity) - (id === "inpMsStart" ? 0.2 : 0); // core takes at least 0.2 seconds
    $(id).value = String(+Math.max(0, Math.min(sec, most)).toFixed(2));
    renderMs();
  };
  $("btnMsSetStart").addEventListener("click", () => _markMs("inpMsStart", Math.round(extraState.msCurTime * 10) / 10));
  $("btnMsSetEnd").addEventListener("click", () => _markMs("inpMsEnd", Math.round(extraState.msCurTime * 10) / 10));
  ["inpMsStart", "inpMsEnd"].forEach((id) => {
    $(id).addEventListener("input", renderMs);
    $(id).addEventListener("change", () => { // a typed second: the picture shows where it cuts
      _markMs(id, parseFloat($(id).value) || (id === "inpMsEnd" ? extraState.msVideo.duration : 0));
      const sec = parseFloat($(id).value);
      if (!extraState.msVideo.duration) $("rngMsTime").max = String(Math.max(1, sec, parseFloat($("inpMsEnd").value))); // now there is a length to wind through
      $("rngMsTime").value = String(sec);
      _seekMs(sec);
    });
  });

  $("msCutModeGroup").addEventListener("click", (e) => {
    const b = e.target.closest(".choice");
    if (!b) return;
    extraState.msCutMode = b.dataset.cmode;
    document.querySelectorAll("#msCutModeGroup .choice").forEach((x) => x.classList.toggle("active", x === b));
    const mb = extraState.msCutMode === "target_mb";
    b.after($("msCutFields")); // the settings stand under the way they belong to
    $("msCutFields").classList.toggle("hidden", extraState.msCutMode === "copy");
    $("msTargetMbBox").classList.toggle("hidden", !mb);
    $("selMsMaxHeight").options[0].text = mb ? "Tự chọn" : "Giữ nguyên"; // core goes down to 720p when the MB are few
    renderMs();
    $("msCutFields").scrollIntoView({ block: "nearest" });
  });
  $("msMbPresets").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn[data-mb]");
    if (!b) return;
    $("inpMsTargetMb").value = b.dataset.mb;
    renderMs();
  });
  $("inpMsTargetMb").addEventListener("input", renderMs);
  $("inpMsTargetMb").addEventListener("change", (e) => {
    e.target.value = String(Math.min(2000, Math.max(1, parseFloat(e.target.value) || 8))); // core takes at least 1 MB
    renderMs();
  });
  $("selMsMaxHeight").addEventListener("change", (e) => {
    extraState.msMaxHeight = parseInt(e.target.value, 10);
  });
  $("msFramePick").addEventListener("click", (e) => {
    const b = e.target.closest(".choice");
    if (!b) return;
    extraState.msFrameOne = b.dataset.frames === "one";
    document.querySelectorAll("#msFramePick .choice").forEach((x) => x.classList.toggle("active", x === b));
    $("msFpsRow").classList.toggle("hidden", extraState.msFrameOne);
    $("btnMsRunFrames").textContent = extraState.msFrameOne ? "Lưu ảnh" : "Tách ảnh";
    renderMs();
  });
  $("segMsFrameFps").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    extraState.msFrameFps = parseFloat(b.dataset.value);
    document.querySelectorAll("#segMsFrameFps .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
    renderMs();
  });
  $("segMsFrameFmt").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    extraState.msFrameFmt = b.dataset.value;
    document.querySelectorAll("#segMsFrameFmt .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
  });

  // One job at a time for the three tabs
  const _runMs = async (start) => {
    if (!api() || extraState.msRunning) return;
    extraState.msRunning = true;
    extraState.msStripTab = extraState.msMode;
    msStrip("Đang chuẩn bị…");
    const r = await start().catch((e) => ({ ok: false, error: e.message || String(e) }));
    if (r && !r.ok) { // refused before it began
      extraState.msRunning = false;
      msStrip(r.error || "Chưa làm được.");
    }
  };
  $("btnMsRunCut").addEventListener("click", () => _runMs(() => api().step6_cut_compress({
    path: extraState.msVideo.path,
    duration: extraState.msVideo.duration,
    start_sec: parseFloat($("inpMsStart").value) || 0,
    end_sec: parseFloat($("inpMsEnd").value) || extraState.msVideo.duration,
    mode: extraState.msCutMode,
    target_mb: parseFloat($("inpMsTargetMb").value) || 8,
    max_height: extraState.msMaxHeight,
    output_dir: extraState.msOutDir,
  })));
  $("btnMsRunFrames").addEventListener("click", () => _runMs(() => api().step6_extract_frames({
    path: extraState.msVideo.path,
    duration: extraState.msVideo.duration,
    start_sec: extraState.msFrameOne ? extraState.msFrameTime : (parseFloat($("inpMsStart").value) || 0),
    end_sec: parseFloat($("inpMsEnd").value) || extraState.msVideo.duration,
    fps: extraState.msFrameOne ? 0 : extraState.msFrameFps,
    img_format: extraState.msFrameFmt,
    output_dir: extraState.msOutDir,
  })));
  $("btnMsRunMerge").addEventListener("click", () => _runMs(() =>
    api().step6_merge_clips(extraState.msMergeClips.map((c) => c.path), extraState.msFastMerge, extraState.msOutDir)));

  $("togMsFastMerge").addEventListener("click", () => {
    extraState.msFastMerge = !extraState.msFastMerge;
    renderMsMergeList();
  });
  $("btnMsClearMerge").addEventListener("click", () => {
    extraState.msMergeClips = [];
    renderMsMergeList();
  });
  $("msMergeList").addEventListener("click", (e) => {
    const b = e.target.closest("[data-mact]");
    if (!b) return;
    const i = parseInt(b.dataset.idx, 10);
    const act = b.dataset.mact;
    const arr = extraState.msMergeClips;
    if (act === "del") arr.splice(i, 1);
    else if (act === "up" && i > 0) [arr[i - 1], arr[i]] = [arr[i], arr[i - 1]];
    else if (act === "down" && i < arr.length - 1) [arr[i], arr[i + 1]] = [arr[i + 1], arr[i]];
    renderMsMergeList();
    // The keyboard stays with the clip that was moved, or with the one that took the place of the removed one
    const at = act === "up" ? i - 1 : act === "down" ? i + 1 : Math.min(i, arr.length - 1);
    const button = (which) => $("msMergeList").querySelector(`${which}[data-idx="${at}"]:enabled`);
    (button(`[data-mact="${act}"]`) || button(""))?.focus();
  });
  $("btnMsStop").addEventListener("click", () => api() && api().step6_stop());
  $("btnMsProgressClose").addEventListener("click", () => {
    extraState.msStripTab = "";
    renderMs();
  });
  $("btnMsOpenOut").addEventListener("click", () => api() && extraState.msLastOut && api().open_file_path(extraState.msLastOut));
  $("btnMsRevealOut").addEventListener("click", () => api() && extraState.msLastOut && api().reveal_file_path(extraState.msLastOut));

  // --- Bind Step 7 (Image Studio) Events ---
  $("imgProTabs").addEventListener("click", (e) => {
    const b = e.target.closest(".mode-tab");
    if (b) switchIpMode(b.dataset.mode);
  });
  $("btnIpChooseDir").addEventListener("click", async () => {
    if (!api()) return;
    const d = await api().choose_folder("image_studio");
    if (d) setIpOutDir(d);
  });
  $("btnIpOpenDir").addEventListener("click", () => api() && api().open_output_dir(extraState.ipOutDir));

  // Where the pictures come from. The start page and the "Đổi ảnh" menu offer the same ways.
  const _loadIp = async (res) => {
    if (!res || !res.ok || !res.files || !res.files.length) return;
    extraState.ipFiles = res.files;
    if (!extraState.ipJob) ipStrip(""); // it was about the pictures before
    await selectIpImage(0);
  };
  const _pasteIp = async () => {
    if (!api()) return;
    const r = await api().paste_image_from_clipboard();
    if (r && r.ok) await _loadIp(r);
    else showToast((r && r.error) || "Chưa có ảnh nào được copy.", "warn");
  };
  const _dropIp = (idx) => {
    const files = extraState.ipFiles;
    const shown = currentIpFile();
    files.splice(idx, 1);
    extraState.ipActiveIdx = files.includes(shown) ? files.indexOf(shown) : Math.min(idx, files.length - 1);
    if (files.length) return selectIpImage(extraState.ipActiveIdx);
    if (!extraState.ipJob) ipStrip("");
    renderIpFiles();
  };
  const _pickIp = {
    files: async (paths = []) => _loadIp(await api().pick_images(paths)),
    paste: _pasteIp,
    drop: () => _dropIp(extraState.ipActiveIdx),
  };
  document.querySelectorAll("[data-ip-pick]").forEach((b) => b.addEventListener("click", () => api() && _pickIp[b.dataset.ipPick]()));
  FILE_OPENERS[7] = (files) => _pickIp.files(files.map((f) => f.path));
  $("ipChips").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.ipdel) _dropIp(parseInt(b.dataset.ipdel, 10));
    else selectIpImage(parseInt(b.dataset.ipidx, 10));
  });

  $("ipRembgModeGroup").addEventListener("click", (e) => {
    const b = e.target.closest("[data-rmode]");
    if (!b) return;
    setIpRembgMode(b.dataset.rmode);
    renderIpStage();
  });
  $("rngIpTol").addEventListener("input", (e) => {
    extraState.ipTolerance = parseInt(e.target.value, 10);
    $("lblIpTol").textContent = String(extraState.ipTolerance);
    renderIpStage();
  });
  $("rngIpFeather").addEventListener("input", (e) => {
    extraState.ipFeather = parseInt(e.target.value, 10) / 10;
    $("lblIpFeather").textContent = `${extraState.ipFeather.toFixed(1).replace(".", ",")} px`;
    renderIpStage();
  });

  // Python answers at once whether it can begin; the rest comes as rembg_state and rembg_done
  const _cutoutIp = async (kind, begin) => {
    const f = currentIpFile();
    if (!f || !api() || extraState.ipJob) return;
    const how = { mode: extraState.ipRembgMode, tolerance: extraState.ipTolerance, feather: extraState.ipFeather };
    startIpJob({ kind, path: kind === "batch" ? "" : f.path, key: ipCutoutKey(), text: "Đang tách nền…" });
    const r = await begin(f, how).catch((err) => ({ ok: false, error: err.message }));
    if (!r || !r.ok) endIpJob((r && r.error) || "Không bắt đầu được.");
  };
  $("btnIpPreviewRembg").addEventListener("click", () => _cutoutIp("preview", (f, how) => api().step7_rembg_preview({ path: f.path, ...how })));
  $("btnIpSaveRembg").addEventListener("click", () => _cutoutIp("save", (f, how) => api().step7_rembg_save({ path: f.path, ...how, output_dir: extraState.ipOutDir })));
  $("btnIpBatchRembg").addEventListener("click", () => {
    if (extraState.ipFiles.length < 2) return;
    _cutoutIp("batch", (f, how) => api().step7_rembg_batch(extraState.ipFiles.map((x) => x.path), { ...how, output_dir: extraState.ipOutDir }));
  });

  $("selIpPreset").addEventListener("change", (e) => {
    const preset = extraState.resizePresets.find((p) => p.id === e.target.value);
    if (preset && preset.id !== "custom") {
      $("inpIpW").value = String(preset.w);
      $("inpIpH").value = String(preset.h);
    } else {
      $("inpIpW").focus();
      $("inpIpW").select();
    }
    renderIpStage();
  });
  ["inpIpW", "inpIpH"].forEach((id, i) => {
    $(id).addEventListener("input", () => {
      const [w, h] = ipWantedSize();
      const preset = extraState.resizePresets.find((p) => p.id !== "custom" && p.w === w && p.h === h);
      $("selIpPreset").value = preset ? preset.id : "custom";
      renderIpStage();
    });
    $(id).addEventListener("change", () => { $(id).value = String(ipWantedSize()[i]); }); // left empty or too large: what is really used
  });
  $("segIpFit").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    extraState.ipFit = b.dataset.value;
    renderIpResize();
  });
  $("segIpFmt").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    extraState.ipFmt = b.dataset.value;
    renderIpResize();
  });
  $("rngIpQual").addEventListener("input", (e) => {
    extraState.ipQuality = parseInt(e.target.value, 10);
    $("lblIpQual").textContent = `${extraState.ipQuality}%`;
  });
  $("btnIpRunResize").addEventListener("click", async () => {
    const paths = extraState.ipFiles.map((f) => f.path);
    if (!api() || !paths.length || extraState.ipJob) return;
    const [width, height] = ipWantedSize();
    startIpJob({ kind: "resize", text: paths.length > 1 ? `Đang đổi cỡ ${paths.length} ảnh…` : "Đang đổi cỡ ảnh…" });
    const res = await api().step7_batch_resize(paths, {
      width,
      height,
      fit_mode: extraState.ipFit,
      out_format: extraState.ipFmt,
      quality: extraState.ipQuality,
      output_dir: extraState.ipOutDir,
    }).catch((err) => ({ ok: false, error: err.message }));
    const { ok, files = [], errors = [], error, output_dir: dir } = res || {};
    if (!ok) endIpJob(error || errors[0] || "Không đổi cỡ được ảnh.");
    else if (files.length < paths.length) endIpJob(`Đổi cỡ được ${files.length}/${paths.length} ảnh.${errors.length ? ` Lỗi: ${errors[0]}` : ""}`, { dir });
    else if (files.length === 1) endIpJob(`Đã lưu ${files[0].name} (${formatBytes(files[0].size_bytes)})`, { ok, file: files[0].output_path });
    else endIpJob(`Đã đổi cỡ ${files.length} ảnh.`, { ok, dir });
  });

  $("btnIpRevealOut").addEventListener("click", () => {
    const { file, dir } = extraState.ipLastOut;
    if (api()) file ? api().reveal_file_path(file) : api().open_output_dir(dir);
  });
  $("btnIpOpenOut").addEventListener("click", () => api() && api().open_file_path(extraState.ipLastOut.file));
  $("btnIpStripClose").addEventListener("click", () => ipStrip(""));

  // --- Bind Step 8 (Live Web Video Vietsub, Auto-Vietsub, Text & Clipboard) Events ---
  $("vsModeTabs").addEventListener("click", (e) => {
    const b = e.target.closest(".mode-tab");
    if (b) switchVsMode(b.dataset.mode);
  });

  // 8A: Live Web Video Vietsub
  $("btnLiveRefreshDevs").addEventListener("click", async () => {
    await refreshLiveAudioDevices();
    showToast("Đã làm mới danh sách loa / tai nghe.", "info");
  });
  $("segLiveSpeed").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    extraState.liveSpeed = b.dataset.value;
    document.querySelectorAll("#segLiveSpeed .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
  });
  const _pushLiveStyle = () => {
    renderLiveStyleControls();
    if (api()) {
      api().step8_update_live_style({
        bilingual: extraState.liveBi,
        font_size: extraState.liveFontSize,
        opacity: extraState.liveOpacity,
        clickthrough: extraState.liveClickThrough,
      });
    }
  };
  $("rngLiveFontSize").addEventListener("input", (e) => {
    extraState.liveFontSize = parseInt(e.target.value, 10) || 24;
    _pushLiveStyle();
  });
  $("rngLiveOpacity").addEventListener("input", (e) => {
    extraState.liveOpacity = (parseInt(e.target.value, 10) || 88) / 100;
    _pushLiveStyle();
  });
  $("togLiveBi").addEventListener("click", () => {
    extraState.liveBi = !extraState.liveBi;
    _pushLiveStyle();
  });
  $("togLiveClickThrough").addEventListener("click", () => {
    extraState.liveClickThrough = !extraState.liveClickThrough;
    _pushLiveStyle();
    showToast(
      extraState.liveClickThrough
        ? "Chuột bấm xuyên qua thanh phụ đề, xuống video ở dưới."
        : "Giờ bấm và kéo được thanh phụ đề.",
      "info"
    );
  });
  let asked = false; // the answer is on its way: the app may still be looking for its tools
  $("btnLiveToggle").addEventListener("click", async () => {
    if (!api() || asked) return;
    if (extraState.liveRunning) {
      await api().step8_stop_live_vietsub(false);
    } else {
      asked = true;
      $("lblLiveDesc").textContent = "Đang khởi động…";
      const r = await api().step8_start_live_vietsub({
        model: $("selLiveModel").value,
        src_lang: $("selLiveSrcLang").value,
        dst_lang: $("selLiveDstLang").value,
        speed: extraState.liveSpeed,
        device_index: parseInt($("selLiveAudioDev").value, 10),
        bilingual: extraState.liveBi,
        font_size: extraState.liveFontSize,
        opacity: extraState.liveOpacity,
        open_overlay: true,
      }).finally(() => (asked = false));
      if (r && !r.ok && r.error) showToast(r.error, "err");
      renderLiveState();
    }
  });
  $("btnLivePause").addEventListener("click", () => {
    if (!api() || !extraState.liveRunning) return;
    api().step8_pause_live_vietsub(!extraState.livePaused);
  });
  $("btnLiveOpenOverlay").addEventListener("click", async () => {
    if (!api()) return;
    const r = await api().step8_open_live_overlay();
    if (r && !r.ok && r.error) showToast(r.error, "err");
  });
  $("btnLiveOpenExt").addEventListener("click", async () => {
    if (!api()) return;
    const r = await api().step8_open_extension_folder();
    if (r && r.ok) {
      $("vsExtBanner").classList.remove("hidden");
      $("lblVsExtBanner").innerHTML = r.opened_chrome
        ? "Ở trang vừa mở: bật <b>Chế độ dành cho nhà phát triển</b> (Developer mode) → bấm <b>Tải tiện ích đã giải nén</b> (Load unpacked) → dán (Ctrl + V) đường dẫn đã copy sẵn → chọn thư mục."
        : "Đường dẫn đã copy sẵn. Mở <b>chrome://extensions</b> hoặc <b>edge://extensions</b> → bật <b>Chế độ dành cho nhà phát triển</b> (Developer mode) → <b>Tải tiện ích đã giải nén</b> (Load unpacked) → dán (Ctrl + V).";
      closePops();
    } else if (r && r.error) {
      showToast(r.error, "err");
    }
  });
  $("btnCloseExtBanner").addEventListener("click", () => {
    $("vsExtBanner").classList.add("hidden");
  });
  $("btnLiveCopyAll").addEventListener("click", async () => {
    if (!api() || !extraState.liveSubs.length) return;
    const txt = extraState.liveSubs.map((s) => s.vi || s.orig).filter(Boolean).join("\n");
    await api().write_clipboard(txt);
    showToast(`Đã copy ${extraState.liveSubs.length} câu phụ đề.`, "ok");
  });
  $("btnLiveSaveViSrt").addEventListener("click", async () => {
    if (!api()) return;
    const r = await api().step8_save_live_srt(false, extraState.vsOutDir);
    if (r && r.ok) showToast(`Đã lưu ${r.output_name}`, "ok");
    else if (r && r.error) showToast(r.error, "warn");
  });
  $("btnLiveSaveBiSrt").addEventListener("click", async () => {
    if (!api()) return;
    const r = await api().step8_save_live_srt(true, extraState.vsOutDir);
    if (r && r.ok) showToast(`Đã lưu ${r.output_name}`, "ok");
    else if (r && r.error) showToast(r.error, "warn");
  });
  $("btnLiveClear").addEventListener("click", () => api() && api().step8_clear_live_subs());
  $("liveSubFeed").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-livecopy]");
    if (!b || !api()) return;
    const s = extraState.liveSubs[parseInt(b.dataset.livecopy, 10)];
    if (s) {
      await api().write_clipboard(s.vi || s.orig || "");
      showToast("Đã copy câu phụ đề.", "ok");
    }
  });
  $("btnVsChooseDir").addEventListener("click", async () => {
    if (!api()) return;
    const d = await api().choose_folder("vietsub");
    if (d) {
      extraState.vsOutDir = d;
      $("lblVsOutDir").textContent = d;
    }
  });
  $("btnVsOpenDir").addEventListener("click", () => api() && api().open_output_dir(extraState.vsOutDir));

  // Where the file comes from. The start page and the "Đổi file" menu offer the same four ways.
  const _pickVs = {
    media: async (paths = []) => {
      const r = await api().step5_pick_media(paths);
      if (r && r.ok) setVsVideoSource(r);
    },
    yt: async () => {
      const r = await api().step5_use_last_youtube();
      if (r && r.ok) setVsVideoSource(r);
      else showToast((r && r.error) || "Chưa có video từ Bước 1.", "warn");
    },
    srt: async (path = "") => {
      const r = await api().step8_load_srt_file(path);
      if (r && r.ok) setVsSrtSource(r.name, r.path, r.segments, !!extraState.vsVideoPath);
      else if (r && r.error) showToast(r.error, "warn");
    },
    paste: () => _pasteVs(),
  };
  document.querySelectorAll("[data-vs-pick]").forEach((b) => b.addEventListener("click", () => api() && _pickVs[b.dataset.vsPick]()));
  FILE_OPENERS[8] = async (files) => {
    switchVsMode("vietsub");
    if (extraState.vsRunning) return showToast("Bước 8 đang chạy. Đợi xong hoặc bấm Dừng rồi thả lại.", "warn");
    const subtitles = files.find((f) => f.kind.endsWith("subtitle")); // a clip and its .srt may come together
    const media = files.find((f) => !f.kind.endsWith("subtitle"));
    if (media) await _pickVs.media([media.path]);
    if (subtitles) await _pickVs.srt(subtitles.path);
  };
  const _pasteVs = async () => {
    if (!api()) return;
    if (extraState.vsRunning) {
      showToast("Bước 8 đang chạy. Đợi xong hoặc bấm Dừng rồi dán.", "warn");
      return;
    }
    const r = await api().step8_paste_media_or_srt();
    if (r && r.ok) {
      if (r.kind === "srt") {
        setVsSrtSource(r.name, r.path, r.segments, !!extraState.vsVideoPath);
      } else {
        setVsVideoSource(r);
      }
    } else if (r && r.error) {
      showToast(r.error, "warn");
    }
  };
  $("segVsBiOrder").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    extraState.vsBiOrder = b.dataset.value;
    document.querySelectorAll("#segVsBiOrder .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
    recutVs();
  });
  $("selVsCut").addEventListener("change", recutVs);
  $("segVsView").addEventListener("click", async (e) => {
    const b = e.target.closest(".mini-seg-btn");
    if (!b) return;
    // Keeps what is in the box in its own track before the view changes
    const carrying = extraState.vsResult ? carryVsEdits() : null;
    extraState.vsView = b.dataset.view;
    document.querySelectorAll("#segVsView .mini-seg-btn").forEach((x) => x.classList.toggle("active", x === b));
    renderVsOutput();
    if (!carrying) return;
    const typed = extraState.vsTypedNo;
    const carried = await carrying;
    if (extraState.vsView !== b.dataset.view || typed !== extraState.vsTypedNo) return;
    renderVsOutput();
    if (b.dataset.view === "bilingual_srt" && carried !== null) warnVsNotCarried(carried);
  });
  $("txtVsOutput").addEventListener("input", () => {
    extraState.vsTypedNo++;
    if (extraState.vsResult) {
      extraState.vsResult[extraState.vsView] = $("txtVsOutput").value;
      extraState.vsEdits[extraState.vsView] = $("txtVsOutput").value;
    }
  });

  $("btnVsRunAuto").addEventListener("click", async () => {
    if (!api() || !extraState.vsVideoPath || extraState.vsRunning) return;
    putVsAside();
    extraState.vsAskedLang = $("selVsDstLang").value;
    const r = await api().step8_auto_vietsub_video({
      path: extraState.vsVideoPath,
      whisper_model: $("selVsModel").value,
      src_lang: $("selVsSrcLang").value,
      dst_lang: $("selVsDstLang").value,
      bilingual_order: extraState.vsBiOrder,
      cut_style: $("selVsCut").value,
    });
    if (r && !r.ok) { bringVsBack(); if (r.error) showToast(r.error, "err"); }
  });
  $("btnVsRunSrt").addEventListener("click", async () => {
    if (!api() || !extraState.vsSourceSegments.length || extraState.vsRunning) return;
    putVsAside();
    const r = await api().step8_translate_segments(vsTranslatePayload());
    if (r && !r.ok) { bringVsBack(); if (r.error) showToast(r.error, "err"); }
  });
  $("btnVsProgressStop").addEventListener("click", () => api() && api().step8_stop());
  $("btnVsProgressClose").addEventListener("click", () => $("vsProgressBox").classList.add("hidden"));
  $("btnVsOpenOut").addEventListener("click", () => api() && extraState.vsLastOut && api().open_file_path(extraState.vsLastOut));
  $("btnVsRevealOut").addEventListener("click", () => api() && extraState.vsLastOut && api().reveal_file_path(extraState.vsLastOut));

  $("btnVsCopy").addEventListener("click", async () => {
    if (!api()) return;
    await api().write_clipboard($("txtVsOutput").value);
    showToast("Đã copy phụ đề.", "ok");
  });
  $("btnVsSaveViSrt").addEventListener("click", async () => {
    if (!api() || !extraState.vsResult) return;
    extraState.vsResult[extraState.vsView] = $("txtVsOutput").value;
    const srcRef = extraState.vsVideoPath || extraState.vsSrtPath || "";
    _toastSaved(await api().step8_save_file(extraState.vsResult.vi_srt || "", "srt", srcRef, "_vi", extraState.vsOutDir));
  });
  $("btnVsSaveBiSrt").addEventListener("click", async () => {
    if (!api() || !extraState.vsResult) return;
    const carried = await carryVsEdits();
    if (carried === null) return;
    const srcRef = extraState.vsVideoPath || extraState.vsSrtPath || "";
    _toastSaved(await api().step8_save_file(extraState.vsResult.bilingual_srt || "", "srt", srcRef, "_songngu", extraState.vsOutDir));
    warnVsNotCarried(carried);
  });
  $("btnVsSaveTxt").addEventListener("click", async () => {
    if (!api() || !extraState.vsResult) return;
    if ((await carryVsEdits()) === null) return;
    const srcRef = extraState.vsVideoPath || extraState.vsSrtPath || "";
    _toastSaved(await api().step8_save_file(extraState.vsResult.vi_txt || "", "txt", srcRef, "_vi", extraState.vsOutDir));
  });

  $("segVsExport").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    document.querySelectorAll("#segVsExport .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
    document.querySelectorAll("#vsExport [data-export]").forEach((row) => row.classList.toggle("hidden", row.dataset.export !== b.dataset.value));
  });
  $("segVsBurnSub").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    extraState.vsBurnSub = b.dataset.value;
    document.querySelectorAll("#segVsBurnSub .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
  });
  $("rngVsSubScale").addEventListener("input", (e) => {
    extraState.vsSubScale = parseInt(e.target.value, 10) || 100;
    $("lblVsSubScale").textContent = `${extraState.vsSubScale}%`;
  });
  $("togVsBoxStyle").addEventListener("click", () => {
    extraState.vsBoxStyle = !extraState.vsBoxStyle;
    $("togVsBoxStyle").classList.toggle("active", extraState.vsBoxStyle);
  });

  const _runVsBurn = async (mode) => {
    if (!api() || !extraState.vsVideoPath || !extraState.vsResult) return;
    const isBi = extraState.vsBurnSub === "bilingual";
    const carried = await carryVsEdits();
    if (carried === null) return;
    if (isBi) warnVsNotCarried(carried);
    const srtContent = isBi ? (extraState.vsResult.bilingual_srt || "") : (extraState.vsResult.vi_srt || "");
    const r = await api().step8_burn_video({
      video_path: extraState.vsVideoPath,
      srt_content: srtContent,
      sub_tag: isBi ? "songngu" : "vietsub",
      mode,
      sub_scale: extraState.vsSubScale,
      box_style: extraState.vsBoxStyle,
      output_dir: extraState.vsOutDir,
    });
    if (r && !r.ok && r.error) showToast(r.error, "err");
  };
  $("btnVsBurnSoft").addEventListener("click", () => _runVsBurn("soft"));
  $("btnVsBurnHard").addEventListener("click", () => _runVsBurn("hardsub"));

  // 8B: AI voice-over (lồng tiếng)
  let _vsDubAudio = null;
  const _stopVsDubPreview = () => {
    if (_vsDubAudio) {
      _vsDubAudio.pause();
      _vsDubAudio = null;
    }
    $("btnVsDubPreview").textContent = "Nghe thử";
  };
  $("selVsDstLang").addEventListener("change", () => {
    _stopVsDubPreview();
    renderVsDubVoices();
  });
  $("selVsDubVoice").addEventListener("change", (e) => {
    extraState.vsDubVoice = e.target.value;
    _stopVsDubPreview();
  });
  $("btnVsDubPreview").addEventListener("click", async () => {
    if (!api() || extraState.vsDubPreviewBusy) return;
    if (_vsDubAudio) {
      _stopVsDubPreview();
      return;
    }
    const btn = $("btnVsDubPreview");
    extraState.vsDubPreviewBusy = true;
    btn.textContent = "Đang tải…";
    try {
      const r = await api().step8_dub_preview({ dst_lang: $("selVsDstLang").value, voice: extraState.vsDubVoice });
      if (!r || !r.ok || !r.data_url) {
        showToast((r && r.error) || "Không tải được giọng thử.", "err");
        btn.textContent = "Nghe thử";
        return;
      }
      if (r.fallback) {
        const why = r.fallback_reason ? ` (${r.fallback_reason})` : "";
        showToast(`Chưa dùng được giọng ${r.requested_voice}${why} — đang phát giọng dự phòng ${r.voice}.`, "warn");
      }
      const audio = new Audio(r.data_url);
      _vsDubAudio = audio;
      audio.addEventListener("ended", () => {
        if (_vsDubAudio === audio) _stopVsDubPreview();
      });
      btn.textContent = "Dừng";
      await audio.play();
    } catch (err) {
      _stopVsDubPreview();
      showToast("Không phát được giọng thử.", "err");
    } finally {
      extraState.vsDubPreviewBusy = false;
    }
  });
  $("rngVsDubOrig").addEventListener("input", (e) => {
    extraState.vsDubOrig = parseInt(e.target.value, 10) || 0;
    renderVsDubOptions();
  });
  $("togVsDubDuck").addEventListener("click", () => {
    extraState.vsDubDuck = !extraState.vsDubDuck;
    renderVsDubOptions();
  });
  $("togVsDubSub").addEventListener("click", () => {
    extraState.vsDubSub = !extraState.vsDubSub;
    renderVsDubOptions();
  });
  $("btnVsDub").addEventListener("click", async () => {
    if (!api() || !extraState.vsVideoPath || !extraState.vsResult) return;
    _stopVsDubPreview();
    const lang = $("selVsDstLang").value;
    const langName = (value) => ([...$("selVsDstLang").options].find((o) => o.value === value) || { text: value }).text.trim();
    if (extraState.vsResultLang && extraState.vsResultLang !== lang) {
      const [now, wanted] = [langName(extraState.vsResultLang), langName(lang)];
      showToast(`Phụ đề đang có là ${now}. Muốn lồng ${wanted} thì dịch lại trước, hoặc đổi “Dịch sang” về ${now}.`, "warn");
      return;
    }
    const isBi = extraState.vsBurnSub === "bilingual";
    const carried = await carryVsEdits();
    if (carried === null) return;
    if (isBi && extraState.vsDubSub) warnVsNotCarried(carried);
    if (!extraState.vsEdits.vi_srt && (extraState.vsEdits.bilingual_srt || extraState.vsEdits.vi_txt)) {
      showToast("Giọng đọc lấy chữ ở mục Bản dịch; chỗ bạn sửa ở mục khác sẽ không được đọc.", "warn");
    }
    const r = await api().step8_dub_video({
      video_path: extraState.vsVideoPath,
      srt_content: extraState.vsResult.vi_srt || "",
      edited: !!extraState.vsEdits.vi_srt,
      dst_lang: lang,
      voice: extraState.vsDubVoice,
      orig_volume: extraState.vsDubOrig,
      duck: extraState.vsDubDuck,
      with_sub: extraState.vsDubSub,
      sub_content: isBi ? (extraState.vsResult.bilingual_srt || "") : (extraState.vsResult.vi_srt || ""),
      sub_tag: isBi ? "songngu" : "vietsub",
      sub_scale: extraState.vsSubScale,
      box_style: extraState.vsBoxStyle,
      output_dir: extraState.vsOutDir,
    });
    if (r && !r.ok && r.error) showToast(r.error, "err");
  });

  // 8B: Instant Text Translator
  const _runVsTextTranslate = async () => {
    if (!api()) return;
    const raw = $("txtVsRawInput").value;
    if (!raw.trim()) {
      showToast("Nhập hoặc dán văn bản cần dịch trước nhé.", "warn");
      return;
    }
    $("btnVsTxtRun").disabled = true;
    $("lblVsTxtDetLang").textContent = "Đang dịch…";
    try {
      const src = $("selVsTxtSrc").value;
      const dst = $("selVsTxtDst").value;
      const r = await api().step8_translate_text(raw, src, dst);
      if (r && r.ok) {
        $("txtVsTranslated").value = r.translated || "";
        $("lblVsTxtDetLang").textContent = src === "auto" && r.detected_lang ? `nhận ra ${langNameOf(r.detected_lang)}` : "";
        $("btnVsTxtCopy").disabled = !r.translated;
        $("btnVsTxtSave").disabled = !r.translated;
      } else {
        $("lblVsTxtDetLang").textContent = "chưa dịch được";
        showToast((r && r.error) || "Không dịch được văn bản.", "err");
      }
    } finally {
      $("btnVsTxtRun").disabled = false;
    }
  };
  $("txtVsRawInput").addEventListener("input", () => {
    $("lblVsTxtSrcCount").textContent = `${$("txtVsRawInput").value.length} ký tự`;
  });
  $("txtVsRawInput").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      _runVsTextTranslate();
    }
  });
  $("btnVsTxtRun").addEventListener("click", _runVsTextTranslate);
  $("btnVsTxtSwap").addEventListener("click", () => {
    const s = $("selVsTxtSrc");
    const d = $("selVsTxtDst");
    if (s.value !== "auto") {
      const tmp = s.value;
      s.value = d.value;
      d.value = tmp;
    } else {
      d.value = d.value === "vi" ? "en" : "vi";
    }
    const out = $("txtVsTranslated").value;
    if (out.trim()) {
      $("txtVsRawInput").value = out;
      $("lblVsTxtSrcCount").textContent = `${out.length} ký tự`;
      _runVsTextTranslate();
    }
  });
  $("btnVsTxtLoad").addEventListener("click", async () => {
    if (!api()) return;
    const r = await api().load_text_file();
    if (r && r.ok) {
      $("txtVsRawInput").value = r.content || "";
      $("lblVsTxtSrcCount").textContent = `${(r.content || "").length} ký tự`;
    }
  });
  $("btnVsTxtPaste").addEventListener("click", async () => {
    if (!api()) return;
    const t = await api().read_clipboard();
    if (t) {
      $("txtVsRawInput").value = t;
      $("lblVsTxtSrcCount").textContent = `${t.length} ký tự`;
      _runVsTextTranslate();
    }
  });
  $("btnVsTxtClear").addEventListener("click", () => {
    $("txtVsRawInput").value = "";
    $("txtVsTranslated").value = "";
    $("lblVsTxtSrcCount").textContent = "0 ký tự";
    $("lblVsTxtDetLang").textContent = "";
    $("btnVsTxtCopy").disabled = true;
    $("btnVsTxtSave").disabled = true;
  });
  $("btnVsTxtCopy").addEventListener("click", async () => {
    if (!api()) return;
    await api().write_clipboard($("txtVsTranslated").value);
    showToast("Đã copy bản dịch.", "ok");
  });
  $("btnVsTxtSave").addEventListener("click", async () => {
    if (!api()) return;
    _toastSaved(await api().step8_save_file($("txtVsTranslated").value, "txt", "ban_dich", "_vi", extraState.vsOutDir));
  });

  // 8C: Clipboard Quick Translate & Floating Overlay
  $("btnVsToggleClip").addEventListener("click", async () => {
    if (!api()) return;
    const res = await api().step8_toggle_clip_translate(!extraState.vsClipEnabled, extraState.vsTwoWay);
    if (res && res.ok) {
      extraState.vsClipEnabled = !!res.enabled;
      renderVsClipState();
      showToast(
        extraState.vsClipEnabled
          ? "Đã bật. Bôi đen chữ rồi bấm Ctrl + C để dịch."
          : "Đã tắt dịch khi copy.",
        extraState.vsClipEnabled ? "ok" : "info"
      );
    }
  });
  $("togVsTwoWay").addEventListener("click", async () => {
    extraState.vsTwoWay = !extraState.vsTwoWay;
    renderVsClipState();
    if (api()) await api().step8_toggle_clip_translate(extraState.vsClipEnabled, extraState.vsTwoWay);
  });
  $("btnVsOpenMini").addEventListener("click", async () => {
    if (!api()) return;
    const res = await api().step8_open_mini_window();
    if (res && !res.ok && res.error) showToast(res.error, "err");
  });
  $("btnVsClearHist").addEventListener("click", () => api() && api().step8_clear_clip_history());
  $("vsClipHistory").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-vscopy]");
    if (!b || !api()) return;
    const it = extraState.vsClipHistory[parseInt(b.dataset.vscopy, 10)];
    if (it) {
      await api().write_clipboard(it.translated || "");
      showToast("Đã copy bản dịch.", "ok");
    }
  });

  // Ctrl+V paste shortcuts for Steps 5, 6, 7, 8
  document.addEventListener("keydown", (e) => {
    if (!(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "v") return;
    const tag = (document.activeElement && document.activeElement.tagName || "").toLowerCase();
    if ((tag === "input" && document.activeElement.type !== "range") || tag === "textarea") return; // nothing can be pasted into a slider
    if (state.activePage === "step5_whisper") {
      e.preventDefault();
      $("btnWhisperPaste").click();
    } else if (state.activePage === "step6_media_studio") {
      e.preventDefault();
      $("btnMsPasteVideo").click();
    } else if (state.activePage === "step7_image_studio") {
      e.preventDefault();
      _pasteIp();
    } else if (state.activePage === "step8_vietsub" && extraState.vsMode === "vietsub") {
      e.preventDefault();
      _pasteVs();
    }
  });
};
