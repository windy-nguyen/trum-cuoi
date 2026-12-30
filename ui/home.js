/* The home page: what to do with a link or a file, a tile for every step, how the PC is doing.
   And what belongs to the whole window: day or night, the toy boxes on the start pages, files dropped anywhere. */

const PAGES = [...document.querySelectorAll("#sidebarNav .nav-item")].map((b) => ({ page: b.dataset.page, name: b.querySelector(".nav-title").textContent })); // by number of the step, 0 = home
const STEP_ABOUT = [
  "", "Dán link YouTube, Facebook, TikTok, Instagram, X và nhiều trang khác.", "Xóa logo và dấu AI trong chữ, ảnh, video.",
  "Đổi qua lại giữa Word, PDF, PowerPoint, ảnh, video, âm thanh.", "Tìm driver, phần mềm mới. Xem máy và ổ đĩa còn khỏe không.", "Nghe video rồi chép lời thành phụ đề.",
  "Cắt bỏ đoạn thừa, nén nhẹ, ghép nhiều clip thành một.", "Tách người, tách vật khỏi nền, đổi cỡ ảnh.", "Dịch và lồng tiếng Việt cho video.",
  "Đổi sang khung dọc, có chữ chạy theo lời nói.", "Dán bài viết vào, app đọc thành file để lồng vào video.", "Lọc ồn, tăng giọng, thêm nhạc nền.",
  "Đổi tên cả loạt file cho gọn, làm một lần là xong.", "Dọn file rác, xem thứ gì chiếm chỗ, làm nhẹ RAM.",
];
// Which steps can take a file, the three likeliest first
const TAKES = { video: [8, 6, 9, 5, 11, 2, 3, 12], sound: [11, 5, 3, 8, 12], rare_sound: [11, 5, 8, 12], image: [7, 2, 3, 12], convert: [3, 12], text: [10, 2, 3, 12], data: [2, 3, 12], subtitle: [8, 10, 3, 12], rare_subtitle: [8, 10, 12], folder: [12, 13], other: [12] };
const HOME_HINT = "Word, PDF, ảnh, video hay link YouTube, TikTok đều được.";
const home = { files: [], timer: null }; // files: {path, name, kind} that wait for the step to be chosen

const keyCap = (n, style = "") => `<span class="block" data-t="${n}" style="${style}"><svg aria-hidden="true"><use href="#t${n}"></use></svg></span>`;

/* ===== The toy box: a box with a face, and keys that come out of it ===== */
const TOY_FILES = { doc: ["file-text", 1], image: ["image", 4], video: ["film", 6], sound: ["music", 12], folder: ["folder", 0], clip: ["film", 8] }; // sign and colour
const TOY_PLACES = [[], [[116, -4, 108, -7]], [[78, 10, 90, -12], [172, 4, 92, 9]], [[56, 26, 78, -16], [204, 26, 78, 15], [126, -10, 90, -3]]]; // x, y, size, tilt; the last one lies on top

// things: [step or kind of file, x, y, size, tilt]
function toyBox(things) {
  const keys = things.map(([what, x, y, size, tilt], n) => {
    const style = `--s: ${size}px; --px: ${x}; --py: ${y}; --tilt: ${tilt}; --n: ${n}`;
    const [name, colour] = TOY_FILES[what] || [];
    return name ? `<span class="block" data-t="${colour}" style="${style}">${icon(name)}</span>` : keyCap(what, style);
  });
  return `<div class="toy" aria-hidden="true">
    <svg viewBox="0 0 340 206"><ellipse cx="170" cy="200" rx="122" ry="5" fill="#150c33" opacity=".2"/><g stroke-width="8" stroke-linejoin="round"><path d="M92 90h156l11-22H81z" fill="var(--box)" stroke="var(--box)"/><path d="M66 113l25-24h158l25 24z" fill="var(--box-in)" stroke="var(--box-in)"/><path d="M66 111l22-22-44-23-29 31z" fill="var(--box-hi)" stroke="var(--box-hi)"/><path d="M274 111l-22-22 44-23 29 31z" fill="var(--box-hi)" stroke="var(--box-hi)"/></g></svg>
    ${keys.join("")}
    <svg class="front" viewBox="0 0 340 206"><rect x="58" y="116" width="224" height="85" rx="22" fill="var(--box-lo)"/><rect x="58" y="108" width="224" height="85" rx="22" fill="var(--box)"/><path d="M58 132h224v11H58z" fill="var(--box-lo)" opacity=".6"/><path d="M66 107h208l13 21a6 6 0 0 1-5.1 9.2H58.1A6 6 0 0 1 53 128z" fill="var(--box-hi)"/><path d="M69 109.5h202" stroke="#fff" stroke-width="3" stroke-linecap="round" opacity="var(--rim)"/>
      <g class="eyes"><circle cx="139" cy="159" r="13.5" fill="#fff"/><circle cx="201" cy="159" r="13.5" fill="#fff"/><g class="pupil"><circle cx="141" cy="160" r="7.6" fill="#1b1333"/><circle cx="199" cy="160" r="7.6" fill="#1b1333"/><circle cx="144" cy="157" r="2.6" fill="#fff"/><circle cx="202" cy="157" r="2.6" fill="#fff"/></g><path d="M157 175.5q13 11 26 0" fill="none" stroke="#1b1333" stroke-width="5.2" stroke-linecap="round"/><ellipse cx="110" cy="173" rx="9.5" ry="6" fill="#ff8fc0"/><ellipse cx="230" cy="173" rx="9.5" ry="6" fill="#ff8fc0"/></g>
      <path d="M156 184q16 4.500 28-4.500" fill="none" stroke="#120d22" stroke-width="4.800" stroke-linecap="round" opacity="var(--cool)"/>
      <g class="shades"><path d="M108 144h124v8.500l-5 2.500c-1 14-9.500 21-22 21-13 0-21.500-6.500-25-18.500-2.500-3-17.500-3-20 0-3.500 12-12 18.500-25 18.500-12.500 0-21-7-22-21l-5-2.500z" fill="#120d22"/><path d="M125 151l10 15M191 151l10 15" stroke="#fff" stroke-width="4.600" stroke-linecap="round" opacity=".85"/></g></svg></div>`;
}

// <div data-toy="image video">: these kinds of files come out of its box
function fillToy(el, kinds = el.dataset.toy) {
  const things = kinds.split(" ");
  el.innerHTML = toyBox(things.map((what, i) => [what, ...TOY_PLACES[things.length][i]]));
}

/* ===== Day or night. Python keeps it, and paints the title bar in the colour of the page ===== */
function tellLook() {
  if (!api()) return;
  const parts = getComputedStyle(document.body).backgroundColor.match(/[\d.]+/g).slice(0, 3).map(Number); // "rgb(243, 239, 255)" or "color(srgb 0.95 0.94 1)"
  const whole = getComputedStyle(document.body).backgroundColor.startsWith("color(") ? 255 : 1;
  api().set_look(document.documentElement.dataset.mood || "day", `#${parts.map((v) => Math.round(v * whole).toString(16).padStart(2, "0")).join("")}`);
}

function setMood(mood) {
  document.documentElement.dataset.mood = mood;
  $("btnMood").setAttribute("aria-checked", String(mood === "night"));
  tellLook();
}
const otherMood = () => (document.documentElement.dataset.mood === "night" ? "day" : "night");

/* ===== The home page ===== */
function renderHome() {
  const { files } = home;
  const links = files.length ? 0 : countInputUrls($("inpHome").value);
  const fits = stepsFor(files);
  const folders = files.filter((f) => f.kind === "folder").length;
  const what = !folders ? "file" : folders === files.length ? "thư mục" : "mục";
  $("lblHomeHello").textContent = !files.length ? "Hôm nay làm gì nè?" : `Làm gì với ${files.length > 1 ? `${files.length} ` : ""}${what} này?`;
  $("btnHomeGo").innerHTML = links ? `${icon("download")}<span>Tải ${links > 1 ? `${links} link` : "link này"}</span>` : `${icon("folder")}<span>${files.length ? "File khác" : "Chọn file"}</span>`;
  $("homeHint").innerHTML = files.length
    ? fits.slice(0, 3).map((n) => `<button type="button" class="btn btn-secondary" data-go="${n}">${keyCap(n)}${PAGES[n].name}</button>`).join("")
    : links ? "Bấm là app mở Bước 1 và tải luôn." : HOME_HINT;
  $("homeTiles").classList.toggle("fits", files.length > 0);
  document.querySelectorAll("#homeTiles .tile").forEach((b) => b.classList.toggle("fit", fits.includes(+b.dataset.go)));
}

// The steps that can take all of these files
function stepsFor(files) {
  const [first = [], ...others] = [...new Set(files.map((f) => f.kind))].map((kind) => TAKES[kind]);
  return first.filter((n) => others.every((steps) => steps.includes(n)));
}

function homeFiles(files) {
  home.files = files;
  if (files.length) $("inpHome").value = files[0].name + (files.length > 1 ? ` và ${files.length - 1} file nữa` : "");
  renderHome();
}

// Files from anywhere: the open step takes them if it can, else the home page asks what to do with them
function takeFiles(files) {
  if (!files.length) return;
  if (document.body.classList.contains("opening")) return showToast("Đang mở file trước, đợi chút rồi thả lại.", "warn");
  const n = PAGES.findIndex((p) => p.page === state.activePage);
  if (stepsFor(files).includes(n)) return openIn(n, files);
  switchPage("home");
  homeFiles(files);
}

async function openIn(n, files) {
  switchPage(PAGES[n].page);
  if (!files.length) return;
  clearHome();
  setStatus(`Đang mở ${files[0].name}…`, true);
  document.body.classList.add("opening"); // the keys hop in their box until the file is there
  try {
    await FILE_OPENERS[n](files);
  } finally {
    document.body.classList.remove("opening");
    setStatus("Sẵn sàng");
  }
}

function clearHome() {
  home.files = [];
  $("inpHome").value = "";
  renderHome();
}

async function pasteHome() {
  const { files, text } = await api().home_paste();
  if (files.length) return homeFiles(files);
  if (!text) return showToast("Chưa có gì để dán. Copy link hoặc file trước đã.", "warn");
  home.files = [];
  $("inpHome").value = text.replace(/\s+/g, " "); // it is one line: several links must not grow together
  renderHome();
}

async function goHome() {
  if (!home.files.length && $("inpHome").value.trim()) {
    if (!countInputUrls($("inpHome").value)) return showToast("Chưa thấy link nào trong ô này. Dán link, hoặc xóa chữ rồi bấm Chọn file.", "warn");
    if (adding) return showToast("Đang thêm link trước đó. Đợi chút rồi bấm lại nhé.", "warn");
    const links = $("inpHome").value.trim();
    clearHome();
    switchPage("step1_youtube");
    return handleEnqueue(true, links);
  }
  const files = await api().home_pick();
  if (files.length) homeFiles(files);
}

// How the PC is doing, looked at again and again while somebody sees it
async function lookAtHome() {
  clearTimeout(home.timer);
  if (!api() || state.activePage !== "home") return;
  if (!document.hidden) {
    const { ram, free, total, drive } = await api().pc_state();
    const full = 1 - free / total;
    $("lblPcRam").textContent = `${Math.round(ram * 100)}%`;
    [...$("pcCells").children].forEach((cell, i, all) => cell.classList.toggle("on", i < Math.round(ram * all.length)));
    $("lblPcDrive").textContent = `Ổ ${drive}`;
    $("lblPcRoom").textContent = roomText(free);
    $("pcMeter").style.width = `${full * 100}%`;
    const busy = ram >= 0.8, tight = full >= 0.92;
    $("pcCells").parentElement.dataset.t = busy ? 6 : 13; // red only when it runs short
    $("pcMeter").parentElement.parentElement.dataset.t = tight ? 6 : 12;
    $("btnHomePc").classList.toggle("fine", !busy && !tight);
    $("btnHomePc").dataset.view = tight && !busy ? "junk" : "ram"; // what it opens in Step 13
  }
  clearTimeout(home.timer);
  home.timer = setTimeout(lookAtHome, 4000);
}

/* ===== What happens where ===== */
document.querySelectorAll("[data-toy]").forEach((el) => fillToy(el));
$("homeToy").innerHTML = toyBox([[10, 58, 38, 62, -19], [4, 232, 44, 58, 19], [1, 112, -6, 70, -7], [6, 184, 0, 62, 10], [2, 98, 72, 52, 9], [13, 196, 74, 50, 8], [3, 147, 64, 54, -5]]);
$("homeTiles").insertAdjacentHTML("afterbegin", PAGES.slice(1).map(({ name }, i) => `<button class="tile" data-go="${i + 1}" data-t="${i + 1}">${keyCap(i + 1)}${name}<i>${i + 1}</i></button>`).join(""));
$("pcCells").innerHTML = "<i></i>".repeat(16);
renderHome();

["pointerdown", "keydown"].forEach((what) => addEventListener(what, () => document.body.classList.add("live"), { once: true }));
$("btnMood").setAttribute("aria-checked", String(document.documentElement.dataset.mood === "night"));
$("btnMood").addEventListener("click", () => setMood(otherMood()));

// Pointing at a tile says what the step does; pressing the box changes the mood
const say = (text) => home.files.length || $("inpHome").value || ($("homeHint").textContent = text || HOME_HINT);
["pointerover", "focusin"].forEach((what) => $("homeTiles").addEventListener(what, (e) => { const b = e.target.closest(".tile"); if (b) say(STEP_ABOUT[b.dataset.go]); }));
["pointerleave", "focusout"].forEach((what) => $("homeTiles").addEventListener(what, () => say()));
const sayMood = () => say(`Bấm chiếc hộp để đổi qua kiểu ${otherMood() === "night" ? "Ngầu" : "Dễ thương"}.`);
$("homeToy").addEventListener("pointerenter", sayMood);
$("homeToy").addEventListener("pointerleave", () => say());
$("homeToy").addEventListener("click", () => { setMood(otherMood()); sayMood(); });

$("page-home").addEventListener("click", (e) => {
  const b = e.target.closest("[data-go]");
  if (b) openIn(+b.dataset.go, stepsFor(home.files).includes(+b.dataset.go) ? home.files : []);
});
$("btnHomePc").addEventListener("click", () => {
  showDk($("btnHomePc").dataset.view || "ram");
  switchPage("step13_disk");
});
$("inpHome").addEventListener("input", () => { home.files = []; renderHome(); });
$("inpHome").addEventListener("focus", () => home.files.length && $("inpHome").select()); // it says the name of the file: what comes now takes its place
$("inpHome").addEventListener("paste", (e) => { // files that were copied in Explorer
  if (!e.clipboardData.files.length) return;
  e.preventDefault();
  pasteHome();
});
$("btnHomePaste").addEventListener("click", () => api() && pasteHome());
$("homeDrop").addEventListener("submit", (e) => {
  e.preventDefault();
  if (api()) goHome();
});
document.addEventListener("keydown", (e) => {
  if (state.activePage !== "home" || !(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "v" || document.activeElement === $("inpHome") || !api()) return;
  e.preventDefault();
  pasteHome();
});

// Files dropped on the window: the page cannot see their paths, pywebview can. A link comes as text: the box for links takes it.
// Any other text falls into a text box by itself, as everywhere in Windows
const takesLinks = () => ["home", "step1_youtube"].includes(state.activePage);
const isOurs = ({ dataTransfer: { types }, target }) => types.includes("Files") || types.includes("text/uri-list") && (takesLinks() || !target.closest("input, textarea, [contenteditable]"));
let dragEnd = null;
["dragenter", "dragover"].forEach((what) => addEventListener(what, (e) => {
  if (!isOurs(e)) return;
  e.preventDefault();
  document.body.classList.add("dragging");
  clearTimeout(dragEnd); // it comes again and again while something is held over the window
  dragEnd = setTimeout(() => document.body.classList.remove("dragging"), 600);
}));
addEventListener("drop", async (e) => {
  document.body.classList.remove("dragging");
  if (!isOurs(e)) return;
  e.preventDefault();
  if (e.dataTransfer.files.length) {
    window.chrome.webview.postMessageWithAdditionalObjects("FilesDropped", e.dataTransfer.files);
    return takeFiles(await api().files_dropped());
  }
  const link = e.dataTransfer.getData("text/uri-list").trim();
  if (!countInputUrls(link)) return;
  if (state.activePage === "step1_youtube") {
    $("urlInput").value = `${$("urlInput").value.trim()}\n${link}`.trim();
    return updateInputMetrics();
  }
  switchPage("home");
  home.files = [];
  $("inpHome").value = link.replace(/\s+/g, " ");
  renderHome();
});

// The eyes of the box follow the mouse
addEventListener("pointermove", (e) => {
  if (state.activePage !== "home" || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const pupils = $("homeToy").querySelector(".pupil");
  const r = pupils.getBoundingClientRect();
  const [x, y] = [e.clientX - r.x - r.width / 2, e.clientY - r.y - r.height / 2];
  const far = Math.hypot(x, y) || 1;
  const step = Math.min(1, far / 160) * 5;
  pupils.style.transform = `translate(${((x / far) * step).toFixed(1)}px, ${((y / far) * step).toFixed(1)}px)`;
}, { passive: true });

// The coloured part of a slider reaches to its knob, also when the app moves it
const sliderValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
document.querySelectorAll('input[type="range"]').forEach((el) => {
  const paint = () => el.style.setProperty("--v", `${((el.valueAsNumber - el.min) / (el.max - el.min)) * 100}%`);
  Object.defineProperty(el, "value", { get: () => sliderValue.get.call(el), set: (v) => { sliderValue.set.call(el, v); paint(); } });
  el.addEventListener("input", paint);
  paint();
});

// All scripts are there now: begin as soon as Python can be called
window.addEventListener("pywebviewready", initApp);
if (api()) initApp();
