/* Steps 9 to 12: short videos, text to speech, sound, new file names; what they share also serves Step 13 (disk_room.js).
   Each has settings (data-opt="9.name"), one job at a time (the line strip9) and a folder for its files (data-save-to). */

const moreSteps = {
  9: {
    page: "step9_short", section: "short_video", see: "Xem video",
    options: { frame: "9:16", look: "blur", shift: 0.5, words: "same", colour: "yellow", model: "small", title: "", cut: "normal", speed: 1, start: 0, end: 0 },
    video: null, at: 0, lines: null, // lines: what is said, [{at, text}]; null = not listened to yet
  },
  10: {
    page: "step10_voice", section: "read_aloud", see: "Nghe file",
    options: { lang: "vi", voice: "female", speed: 1, pitch: 0, format: "mp3", subtitles: false },
    name: "", // of the file that was opened
  },
  11: {
    page: "step11_sound", section: "sound", see: "Mở file",
    options: { denoise: 2, clear: true, even: true, music: "", music_level: 50, duck: true, sound_only: false },
    files: [], active: 0, at: 0, tried: {},
  },
  12: {
    page: "step12_tidy",
    options: { tidy: true, no_accents: false, number: false, find: "", replace: "", before: "", after: "" },
    paths: [], names: [], undo: false,
  },
};
const { 9: sv, 10: ra, 11: sd, 12: td } = moreSteps;
Object.values(moreSteps).forEach((step) => (step.kept = {})); // choices of the user that this PC cannot serve now, see standIn
const fileName = (path) => path.split(/[\\/]/).pop();

/* ===== What the pages share ===== */

function showMoreOptions(n) {
  const { options } = moreSteps[n];
  document.querySelectorAll(`[data-opt^="${n}."]`).forEach((el) => {
    const value = options[el.dataset.opt.split(".")[1]];
    if (el.matches(".segmented")) el.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.value === String(value)));
    else if (el.matches(".toggle-pill")) el.classList.toggle("active", !!value);
    else if (el !== document.activeElement) el.value = value;
  });
}

// A choice that needs a missing tool steps aside for another one. It comes back when the tool is there, and it is what gets saved
function standIn(n, name, missing, value) {
  const { options, kept } = moreSteps[n];
  if (missing && !(name in kept)) [kept[name], options[name]] = [options[name], value];
  if (!missing && name in kept) {
    options[name] = kept[name];
    delete kept[name];
  }
}

function setMoreOption(n, name, value) {
  const step = moreSteps[n];
  step.options[name] = value;
  delete step.kept[name];
  showMoreOptions(n);
  step.changed(name);
  if (!step.section) return;
  clearTimeout(step.saving);
  step.saving = setTimeout(() => api() && api().save_step_options(step.section, { ...step.options, ...step.kept }), 600);
}

function bindMoreOptions(n) {
  const { options } = moreSteps[n];
  document.querySelectorAll(`[data-opt^="${n}."]`).forEach((el) => {
    const name = el.dataset.opt.split(".")[1];
    const typed = (text) => (typeof options[name] === "number" ? parseFloat(text) || 0 : text);
    if (el.matches(".toggle-pill")) el.addEventListener("click", () => setMoreOption(n, name, !options[name]));
    else if (!el.matches(".segmented")) el.addEventListener("input", () => setMoreOption(n, name, typed(el.value)));
    else el.addEventListener("click", (e) => {
      const b = e.target.closest(".seg-btn");
      if (b) setMoreOption(n, name, typed(b.dataset.value));
    });
  });
}

function moreStrip(n, text, how = {}) {
  cleanerStrip(`strip${n}`, text, { ...how, progress: how.progress || 0 });
  $(`strip${n}`).querySelector(".progress-fill").classList.toggle("processing", how.progress === null);
}

// call starts a job in Python; from then on its events tell how far it is
async function startMore(n, call) {
  const step = moreSteps[n];
  if (!api() || step.running) return;
  step.running = true;
  step.render();
  const r = await call();
  if (r && r.ok) return;
  step.running = false;
  if (r && r.error) moreStrip(n, r.error);
  step.render();
}

window.__onMoreEvent = function (event) {
  if (event.type === "sound_row") {
    const file = sd.files.find((f) => f.path === event.path);
    if (file) Object.assign(file, { state: event.state, text: event.text, file: event.file || "" });
    renderSd();
  }
  if (event.type === "junk_row") window.__onJunkRow(event);
  if (event.type === "pc_speed") pc.heard(event);
  if (event.type !== "step_job") return;
  const step = moreSteps[event.step];
  moreStrip(event.step, event.text, event);
  setStatus(event.text, event.running);
  if (step.running === event.running) return;
  step.running = event.running;
  if (!event.running) {
    step.ended(event);
    if (state.activePage !== step.page) showToast(event.text, event.ok ? "ok" : "err");
  }
  step.render();
};

/* ===== Sound samples: one at a time, a second click stops it ===== */
const player = new Audio();
let playing = null; // the button whose sound is being heard

function playSample(button, url, from = 0) {
  player.src = url;
  player.currentTime = from;
  playing = button;
  player.play();
  renderSamples();
}

function stopSample() {
  player.pause();
  playing = null;
  renderSamples();
}

function renderSamples() {
  const label = (button, text) => (button.innerHTML = playing === button ? `${icon("close")}<span>Dừng nghe</span>` : text);
  label($("btnRaTry"), ra.trying ? `<span class="spinner"></span><span>Đang đọc thử…</span>` : `${icon("play")}<span>Nghe thử</span>`);
  document.querySelectorAll("[data-sd-play]").forEach((b) =>
    label(b, sd.trying === b.dataset.sdPlay ? `<span class="spinner"></span><span>Đợi chút…</span>` : `${icon("play")}<span>${b.dataset.sdPlay === "before" ? "Bản gốc" : "Sau khi chỉnh"}</span>`)
  );
}

/* ===== Step 9: short videos ===== */

function setSvVideo(info) {
  Object.assign(sv, { video: info, lines: null, at: info.preview_time || 0 });
  Object.assign(sv.options, { start: 0, end: info.duration || 0, title: "" });
  $("lblSvName").textContent = info.name;
  $("lblSvName").title = info.path;
  $("lblSvInfo").textContent = `${info.width}×${info.height} · ${info.duration_text || "không rõ độ dài"} · ${formatBytes(info.size_bytes)}`;
  $("lblSvTotal").textContent = info.duration_text || "";
  $("rngSvAt").max = String(info.duration || 1);
  $("imgSv").src = info.preview_url || "";
  hideEndedStrip("strip9");
  showMoreOptions(9);
  sv.render();
  drawSv();
}

sv.render = function () {
  const { video, options: o, lines, running } = sv;
  $("panel9").dataset.state = video ? "ready" : "empty";
  if (!video) return;
  const spoken = o.words !== "off";
  const end = o.end > o.start ? o.end : video.duration;
  $("lblSvAt").textContent = _msClock(sv.at);
  $("rngSvAt").value = String(sv.at);
  $("lblSvLength").textContent = o.start <= 0 && end >= video.duration ? "Cả video" : _msClock(end - o.start);
  $("segSvLook").classList.toggle("hidden", o.frame === "keep");
  $("rowSvShift").classList.toggle("hidden", o.frame === "keep" || o.look !== "fill");
  document.querySelectorAll('[data-sv="words"]').forEach((el) => el.classList.toggle("hidden", !spoken));
  $("svWords").classList.toggle("hidden", !spoken);
  $("btnSvListen").textContent = lines ? "Nghe lại" : "Nghe trước";
  $("btnSvListen").disabled = $("btnSvRun").disabled = !!running;
  $("lblSvWords").textContent = !lines
    ? "App tự nghe khi xuất. Muốn sửa chữ sai trước thì bấm Nghe trước."
    : lines.length ? "Bấm vào chữ để sửa, bấm vào giờ để xem chỗ đó." : "Clip này không có lời nói.";
  if (sv.shown === lines) return markSvLine();
  sv.shown = lines;
  $("svLines").innerHTML = (lines || [])
    .map((line, i) => `<div class="sv-line"><button class="link" data-at="${o.start + line.at}">${_msClock(o.start + line.at)}</button><p contenteditable="plaintext-only" spellcheck="false" data-i="${i}">${escapeHtml(line.text)}</p></div>`)
    .join("");
  markSvLine();
};

function markSvLine() {
  const now = (sv.lines || []).findLastIndex((line) => sv.options.start + line.at <= sv.at + 0.05);
  [...$("svLines").children].forEach((row, i) => row.classList.toggle("active", i === now));
}

const svTexts = () => (sv.lines || []).map((line) => line.text);

// The picture comes from the real run of ffmpeg. While one is being made the next one waits, and only the last counts.
function drawSv(wait = 0) {
  if (!sv.video) return;
  $("imgSv").classList.add("old");
  clearTimeout(sv.timer);
  sv.timer = setTimeout(async () => {
    if (sv.drawing) return void (sv.again = true);
    sv.drawing = true;
    let r;
    do {
      sv.again = false;
      r = await api().short_preview(sv.video.path, sv.at, sv.options, sv.options.words !== "off", svTexts());
    } while (sv.again);
    sv.drawing = false;
    if (r.ok) $("imgSv").src = r.picture;
    else showToast(r.error, "err");
    $("imgSv").classList.remove("old");
  }, wait);
}

sv.changed = function (name) {
  if (["words", "model", "start", "end"].includes(name)) sv.lines = null; // they are of another part or language now
  sv.render();
  if (["frame", "look", "shift", "words", "colour", "title"].includes(name)) drawSv(250);
};

sv.ended = function (event) {
  if (event.lines) {
    sv.lines = event.lines;
    if (event.lines.length) sv.at = sv.options.start + event.lines[0].at + 0.3;
    drawSv();
  }
};

sv.open = async function (how, paths) {
  const last = async () => {
    const r = await api().step5_use_last_youtube();
    if (!r.ok) return r;
    const info = await api().load_video_info(r.path);
    return info.ok ? { ok: true, files: [info.video] } : info;
  };
  if (sv.running) return showToast("Đang làm dở video trước. Đợi xong hoặc bấm Dừng rồi chọn lại.", "warn"); // what is heard now would stand under the other clip
  const r = await { pick: () => api().pick_videos(paths && paths.slice(0, 1)), paste: () => api().paste_video_from_clipboard(), last }[how]();
  if (r.error) showToast(r.error, "warn");
  if (!r.ok || !r.files.length) return;
  setSvVideo(r.files[0]);
  onlyFirst(paths || r.files, "làm một video");
};

sv.bind = function () {
  const go = (at) => {
    sv.at = Math.max(0, Math.min(sv.video.duration || at, at));
    sv.render();
    drawSv(200);
  };
  const run = (onlyListen) => startMore(9, () => api().short_start(sv.video.path, sv.options, sv.options.words, sv.options.model, svTexts(), onlyListen));
  $("rngSvAt").addEventListener("input", (e) => go(parseFloat(e.target.value)));
  $("svLines").addEventListener("click", (e) => e.target.dataset.at && go(parseFloat(e.target.dataset.at) + 0.1));
  $("svLines").addEventListener("input", (e) => {
    sv.lines[e.target.dataset.i].text = e.target.textContent;
    drawSv(700);
  });
  $("svLines").addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    e.target.blur();
  });
  document.querySelectorAll("[data-sv-here]").forEach((b) => b.addEventListener("click", () => setMoreOption(9, b.dataset.svHere, +sv.at.toFixed(1))));
  $("btnSvListen").addEventListener("click", () => {
    sv.lines = null;
    run(true);
  });
  $("btnSvRun").addEventListener("click", () => run(false));
};

/* ===== Step 10: text to speech ===== */

ra.render = function () {
  const { options: o, running } = ra;
  const text = $("txtRa").value.trim();
  const seconds = text.length / 14 / o.speed;
  $("lblRaCount").textContent = text ? `${text.length.toLocaleString("vi")} ký tự, đọc khoảng ${formatTimeSec(seconds)}` : "";
  refill($("raVoices"), voicesFor(o.lang)
    .map(({ id, label }) => {
      const [who, name] = label.includes(" — ") ? label.split(" — ") : ["", label];
      return `<button class="choice voice${id === o.voice ? " active" : ""}" data-voice="${id}"><svg aria-hidden="true"><use href="#voice-${id}"></use></svg><span><strong>${escapeHtml(name)}</strong><span>${id === "google" ? "Giọng máy quen thuộc" : `Giọng ${who.toLowerCase()}, tự nhiên`}</span></span>${icon("ok")}</button>`;
    })
    .join(""));
  $("lblRaSpeed").textContent = `${o.speed.toFixed(2).replace(/0$/, "")}x`;
  $("lblRaPitch").textContent = o.pitch ? `${o.pitch > 0 ? "+" : ""}${o.pitch}` : "Gốc";
  $("rowRaPitch").classList.toggle("hidden", o.voice === "google");
  $("btnRaRun").disabled = !text || !!running;
  $("btnRaClear").disabled = !text;
  $("btnRaTry").disabled = !!ra.trying;
  renderSamples();
};
ra.changed = ra.render;
ra.ended = () => {};

ra.bind = function () {
  const box = $("txtRa");
  $("raVoices").addEventListener("click", (e) => {
    const b = e.target.closest("[data-voice]");
    if (b) setMoreOption(10, "voice", b.dataset.voice);
  });
  box.addEventListener("input", ra.render);
  $("btnRaClear").addEventListener("click", () => {
    box.value = ra.name = "";
    ra.render();
  });
  ra.paste = async () => {
    box.setRangeText(await api().read_clipboard(), box.selectionStart, box.selectionEnd, "end");
    ra.render();
  };
  $("btnRaPaste").addEventListener("click", ra.paste);
  ra.load = async (path) => {
    const r = await api().load_text_file(path);
    if (r.error) showToast(r.error, "err");
    if (!r.ok) return;
    const said = /\.(srt|vtt)$/i.test(r.name) && _readSrt(r.content.replace(/<[^>\n]*>/g, "")).map((s) => s.text).join("\n");
    box.value = said || r.content;
    ra.name = r.name;
    ra.render();
  };
  $("btnRaOpen").addEventListener("click", () => ra.load(""));
  $("btnRaTry").addEventListener("click", async () => {
    if (playing === $("btnRaTry")) return stopSample();
    ra.trying = true;
    ra.render();
    const r = await api().voice_preview(box.value.slice(box.selectionStart, box.selectionEnd) || box.value, ra.options);
    ra.trying = false;
    ra.render();
    if (r.ok) playSample($("btnRaTry"), r.sound);
    if (r.error || r.note) showToast(r.error || r.note, r.ok ? "warn" : "err");
  });
  $("btnRaRun").addEventListener("click", () => startMore(10, () => api().voice_start(box.value, ra.options, ra.name)));
};

/* ===== Step 11: sound ===== */

const isSound = (path) => /\.(mp3|wav|m4a|aac|ogg|opus|flac|wma)$/i.test(path);

function renderSd() {
  const { files, options: o, running } = sd;
  const now = files[sd.active] || files[0];
  $("panel11").dataset.state = files.length ? "ready" : "empty";
  renderSamples();
  if (!now) return;
  $("lblSdCount").textContent = `${files.length} file`;
  $("sdList").innerHTML = files
    .map((f, i) => {
      const about = f.text || (f.has_sound ? `${formatTimeSec(f.seconds)} · ${formatBytes(f.size)}` : "Không có tiếng");
      return `<div class="list-row sd-row${f === now ? " active" : ""}" data-i="${i}">
        <span class="row-sign ${f.state || ""}">${f.state === "running" ? '<span class="spinner"></span>' : icon(f.state === "done" ? "check" : f.state === "failed" ? "alert" : isSound(f.path) ? "music" : "film")}</span>
        <div class="row-text"><strong title="${escapeHtml(f.path)}">${escapeHtml(f.name)}</strong><span class="${f.state || ""}" title="${escapeHtml(about)}">${escapeHtml(about)}</span></div>
        <div class="row-actions">
          ${f.file ? `<button class="btn btn-sm btn-ghost" data-sd-file="${escapeHtml(f.file)}">Mở thư mục</button>` : ""}
          <button class="icon-btn" data-sd-drop title="Bỏ khỏi danh sách" aria-label="Bỏ khỏi danh sách"${running ? " disabled" : ""}>${icon("close")}</button>
        </div>
      </div>`;
    })
    .join("");
  $("lblSdTry").textContent = `Nghe thử: ${now.name}`;
  $("lblSdTryNote").textContent = (sd.tried.path === now.path && sd.tried.note) || "";
  $("rngSdAt").max = String(Math.max(1, Math.floor(now.seconds - 3)));
  $("rngSdAt").value = String(sd.at);
  $("lblSdAt").textContent = _msClock(sd.at);
  document.querySelectorAll("[data-sd-play]").forEach((b) => (b.disabled = !!sd.trying || (!now.has_sound && (b.dataset.sdPlay === "before" || !o.music))));
  $("lblSdMusic").textContent = o.music ? fileName(o.music) : "Chọn file nhạc";
  $("lblSdMusic").title = o.music;
  $("sdMusicOpts").classList.toggle("hidden", !o.music);
  $("sdOnlyGroup").classList.toggle("hidden", files.every((f) => isSound(f.path)));
  $("btnSdRun").textContent = files.length > 1 ? `Chỉnh ${files.length} file` : "Lưu bản đã chỉnh";
  $("btnSdRun").disabled = !!running;
}
sd.render = renderSd;
sd.ended = () => {};
sd.changed = renderSd;

sd.open = async function (how, paths) {
  const r = await api().sound_files(how, paths);
  if (r.error) showToast(r.error, "warn");
  const known = new Set(sd.files.map((f) => f.path));
  sd.files.push(...(r.files || []).filter((f) => !known.has(f.path)));
  if (r.files && r.files.length) hideEndedStrip("strip11");
  renderSd();
};

async function trySd(which) {
  const button = document.querySelector(`[data-sd-play="${which}"]`);
  if (playing === button) return stopSample();
  const other = playing && playing.dataset.sdPlay; // from one to the other at the same place, to compare
  const file = sd.files[sd.active] || sd.files[0];
  const key = JSON.stringify([file.path, sd.at, sd.options]);
  if (sd.tried.key !== key) {
    stopSample();
    sd.trying = which;
    renderSd();
    const r = await api().sound_preview(file.path, sd.at, sd.options);
    sd.trying = "";
    sd.tried = r.ok ? { ...r, key, path: file.path } : {};
    renderSd();
    if (!r.ok) return showToast(r.error, "err");
  }
  playSample(button, sd.tried[which], other ? player.currentTime : 0);
}

sd.bind = function () {
  $("sdList").addEventListener("click", (e) => {
    const row = e.target.closest("[data-i]");
    if (!row) return;
    const i = +row.dataset.i;
    const made = e.target.closest("[data-sd-file]");
    if (made) return api().reveal_file_path(made.dataset.sdFile);
    const drop = e.target.closest("[data-sd-drop]");
    if (drop) sd.files.splice(i, 1);
    if (!drop && i !== sd.active) sd.at = 0;
    sd.active = drop ? Math.min(sd.active - (i < sd.active), Math.max(0, sd.files.length - 1)) : i;
    renderSd();
  });
  $("btnSdClear").addEventListener("click", () => {
    if (sd.running) return showToast("Đợi xong hoặc bấm Dừng trước đã.", "warn");
    Object.assign(sd, { files: [], active: 0, at: 0 });
    renderSd();
  });
  $("rngSdAt").addEventListener("input", (e) => {
    sd.at = parseFloat(e.target.value);
    $("lblSdAt").textContent = _msClock(sd.at);
  });
  document.querySelectorAll("[data-sd-play]").forEach((b) => b.addEventListener("click", () => trySd(b.dataset.sdPlay)));
  $("btnSdMusic").addEventListener("click", async () => {
    const r = await api().sound_files("music");
    if (r.files && r.files.length) setMoreOption(11, "music", r.files[0].path);
    else if (r.error) showToast(r.error, "warn");
  });
  $("btnSdNoMusic").addEventListener("click", () => setMoreOption(11, "music", ""));
  $("btnSdRun").addEventListener("click", () => {
    sd.files.forEach((f) => Object.assign(f, { state: "", text: "", file: "" }));
    startMore(11, () => api().sound_start(sd.files.map((f) => f.path), sd.options));
  });
};

/* ===== Step 12: new file names ===== */

const TD_ROWS = 400;

td.render = function () {
  const { paths, names, running } = td;
  $("panel12").dataset.state = paths.length ? "ready" : "empty";
  const changed = names.filter((name, i) => name !== fileName(paths[i] || "")).length;
  $("lblTdCount").textContent = `${paths.length} file, ${changed} sẽ đổi tên`;
  $("btnTdRename").textContent = changed ? `Đổi tên ${changed} file` : "Không có tên nào cần đổi";
  $("btnTdRename").disabled = !changed || !!running;
  $("btnTdUndo").disabled = !td.undo;
  refill($("tdNames"), paths.slice(0, TD_ROWS)
    .map((path, i) => {
      const [old, name] = [fileName(path), names[i] || fileName(path)];
      return `<div class="list-row${name === old ? " td-same" : ""}"><div class="row-text"><strong title="${escapeHtml(name)}">${escapeHtml(name)}</strong><span title="${escapeHtml(path)}">${name === old ? "Giữ nguyên" : escapeHtml(old)}</span></div>
        <button class="icon-btn" data-td-drop="${i}" title="Bỏ khỏi danh sách" aria-label="Bỏ khỏi danh sách">${icon("close")}</button></div>`;
    })
    .join("") + (paths.length > TD_ROWS ? `<div class="list-row td-same">Còn ${(paths.length - TD_ROWS).toLocaleString("vi")} file nữa không hiện ở đây, app cũng làm như trên.</div>` : ""));
};
td.ended = () => {};

function nameTd(wait = 0) {
  clearTimeout(td.timer);
  td.timer = setTimeout(async () => {
    const paths = td.paths;
    const names = await api().tidy_names(paths, td.options);
    if (paths !== td.paths) return;
    td.names = names;
    td.render();
  }, wait);
}
td.changed = () => nameTd(120);

td.open = async function (how, paths) {
  const r = await api().tidy_pick(how, paths);
  if (r.error) showToast(r.error, "warn");
  if (!r.ok || !r.paths.length) return;
  td.paths = [...new Set([...td.paths, ...r.paths])];
  hideEndedStrip("strip12");
  nameTd();
};

td.bind = function () {
  // The files have new names now: the list follows, and what was added to the names is not added once more
  const renamed = (r, done) => {
    const now = new Map(r.done);
    td.paths = td.paths.map((path) => now.get(path) || path);
    const problem = r.failed.length ? ` ${r.failed.length} file không đổi được: ${fileName(r.failed[0][0])}. ${r.failed[0][1]}.` : "";
    moreStrip(12, `${done} ${r.done.length} file.${problem}`, { ok: r.ok && !problem });
    Object.assign(td.options, { number: false, find: "", replace: "", before: "", after: "" });
    showMoreOptions(12);
    nameTd();
  };
  $("tdNames").addEventListener("click", (e) => {
    const b = e.target.closest("[data-td-drop]");
    if (!b) return;
    td.paths = td.paths.filter((_, i) => i !== +b.dataset.tdDrop);
    nameTd();
  });
  $("btnTdClear").addEventListener("click", () => {
    Object.assign(td, { paths: [], names: [] });
    td.render();
  });
  $("btnTdRename").addEventListener("click", () => whileBusy("btnTdRename", async () => {
    const r = await api().tidy_rename(td.paths, td.options);
    td.undo = td.undo || r.ok;
    renamed(r, "Đã đổi tên");
  }));
  $("btnTdUndo").addEventListener("click", async () => {
    td.undo = false;
    renamed(await api().tidy_undo(), "Đã trả lại tên cũ cho");
  });
};

/* ===== Start ===== */

const pathsOf = (files) => files.map((f) => f.path);
FILE_OPENERS[9] = (files) => sv.open("pick", pathsOf(files));
FILE_OPENERS[10] = (files) => {
  onlyFirst(files, "đọc một file");
  return ra.load(files[0].path);
};
FILE_OPENERS[11] = (files) => sd.open("pick", pathsOf(files));
FILE_OPENERS[12] = (files) => td.open("files", pathsOf(files));

WHEN_TOOLS_KNOWN.push(() => {
  document.querySelectorAll('[data-opt="9.words"] .seg-btn:not([data-value="off"])').forEach((b) => { b.disabled = lacks("has_whisper"); });
  standIn(9, "words", lacks("has_whisper"), "off"); // the video can be made without words
  $("lblSvNoEars").textContent = noEars();
  $("lblSvNoEars").classList.toggle("hidden", !noEars());
  standIn(10, "voice", lacks("has_edge_voices") && (ra.kept.voice || ra.options.voice) !== "google", "google");
  showMoreOptions(9);
  sv.render();
  ra.render();
});

window.__initMoreSteps = function (boot) {
  Object.entries(moreSteps).forEach(([n, step]) => {
    const saved = boot[step.section] || {};
    Object.keys(step.options).forEach((name) => name in saved && (step.options[name] = saved[name]));
    step.kept = {};
    const strip = $(`strip${n}`);
    strip.innerHTML = `<span class="strip-text"></span><div class="strip-actions">
      <button class="btn btn-sm btn-ghost" data-strip="reveal">Mở thư mục</button>
      <button class="btn btn-sm btn-secondary" data-strip="open">${step.see || ""}</button>
      <button class="btn btn-sm btn-danger" data-strip="stop">Dừng</button>
      <button class="icon-btn" data-strip="close" title="Ẩn dòng này" aria-label="Ẩn dòng này">${icon("close")}</button>
      </div><div class="progress-track"><div class="progress-fill"></div></div>`;
    strip.addEventListener("click", (e) => {
      const what = (e.target.closest("[data-strip]") || { dataset: {} }).dataset.strip;
      if (what === "close") strip.classList.add("hidden");
      if (what === "open") api().open_file_path(strip.dataset.file);
      if (what === "reveal") api().reveal_file_path(strip.dataset.file);
      if (what === "stop") {
        strip.querySelector(".strip-text").textContent = "Đang dừng…";
        api().step_stop(+n);
      }
    });
    const place = document.querySelector(`[data-save-to="${n}"]`);
    if (place) {
      place.innerHTML = `${icon("folder")}<span>Lưu vào</span><button class="folder-pill" title="Đổi thư mục lưu"><span class="folder-pill-path"></span></button>
        <button class="icon-btn" title="Mở thư mục" aria-label="Mở thư mục">${icon("open")}</button>`;
      const label = place.querySelector(".folder-pill-path");
      label.textContent = saved.output_dir || "";
      place.querySelector(".folder-pill").addEventListener("click", async () => (label.textContent = (await api().choose_folder(step.section)) || label.textContent));
      place.querySelector(".icon-btn").addEventListener("click", () => api().open_output_dir(label.textContent));
    }
    bindMoreOptions(n);
    step.bind();
  });
  $("selRaLang").innerHTML = Object.keys(extraState.vsDubVoices).map((code) => `<option value="${code}">${escapeHtml(langNameOf(code).replace(/^t/, "T"))}</option>`).join("");
  document.querySelectorAll("[data-pick]").forEach((b) => b.addEventListener("click", async () => {
    const [n, how] = b.dataset.pick.split(".");
    closePops();
    b.disabled = true; // the dialog is open, or a long clip is being read
    await moreSteps[n].open(how);
    b.disabled = false;
  }));
  ["ended", "error"].forEach((what) => player.addEventListener(what, () => playing && stopSample()));
  document.addEventListener("keydown", (e) => {
    const n = Object.keys(moreSteps).find((key) => moreSteps[key].page === state.activePage && (moreSteps[key].open || moreSteps[key].paste));
    const { tagName, type, isContentEditable } = document.activeElement || {};
    if (!n || !(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "v" || isContentEditable || tagName === "TEXTAREA" || (tagName === "INPUT" && type !== "range")) return;
    e.preventDefault();
    if (n === "10") ra.paste();
    else moreSteps[n].open("paste");
  });
  Object.entries(moreSteps).forEach(([n, step]) => {
    showMoreOptions(n);
    step.render();
  });
};
