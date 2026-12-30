/* Step 13: room on the drives. Junk, the tree of folders, the biggest files, files that lie there twice; the view RAM is in ram_room.js */

const dk = (moreSteps[13] = {
  page: "step13_disk",
  options: {},
  view: "junk",
  drives: [],
  junk: null, // groups; null = not looked yet
  off: new Set(["shader_cache", "recycle_bin"]), // unticked: games make the first one again, the second is gone for good
  states: {}, // how far a group is: id -> {state, text}
  opened: new Set(), // unfolded: groups of junk, folders of the tree
  room: null, // the drive or folder that was looked at
  below: {}, // folder -> what lies in it
  big: [],
  twins: null, // groups of files; null = not looked yet
  picked: new Map(), // what goes into the bin: path -> size
});
const DK_VIEWS = {
  junk: { title: "Có thể dọn", desc: "Dọn thứ phần mềm bỏ lại. Bấm Xem file để xem trước.", note: "Xóa hẳn, không qua Thùng rác." },
  tree: { title: "Thư mục và file", desc: "Nặng nhất nằm trên cùng. Bấm vào thư mục để mở ra." },
  big: { title: "200 file nặng nhất", desc: "Những file chiếm nhiều chỗ nhất, nằm ở đâu cũng thấy." },
  twins: { title: "File giống hệt nhau", desc: "So từng file để tìm bản trùng, dù khác tên." },
  ram: { title: "", desc: "Lấy lại RAM từ app chạy nền. App vẫn mở, không mất gì." },
};
const folderOf = (path) => path.slice(0, path.lastIndexOf("\\") + 1);
const dayText = (time) => (time ? new Date(time * 1000).toLocaleDateString("vi") : "");
const isInside = (path, folder) => path.startsWith(folder.replace(/\\$/, "") + "\\");
const pickedAbove = (path) => [...dk.picked.keys()].some((up) => isInside(path, up));

/* ===== The views ===== */

const dkRows = {
  junk() {
    if (!dk.junk) return sysNote("spinner", "Đang xem máy có gì dọn được…");
    if (!dk.junk.length) return sysNote("check", "Máy gọn rồi, không có gì cần dọn.");
    return dk.junk
      .map((g) => {
        const { state: now, text } = dk.states[g.id] || {};
        const open = dk.opened.has(g.id);
        const files = g.files.map(([path, size]) => `<li><span title="${escapeHtml(path)}">${escapeHtml(path)}</span><em>${roomText(size)}</em></li>`).join("");
        const rest = g.count - g.files.length;
        const closed = g.running.length ? ` Đóng ${g.running.slice(0, 3).join(", ")} rồi bấm Xem lại thì dọn được thêm.` : "";
        return `<label class="list-row tick-row">
            <input type="checkbox" data-group="${g.id}"${g.bytes && !dk.off.has(g.id) ? " checked" : ""}${dk.running || !g.bytes ? " disabled" : ""} />
            <div class="row-text wrap"><strong>${escapeHtml(g.name)}</strong><span class="${now === "failed" ? "failed" : ""}">${escapeHtml(now ? text : g.desc + closed)}</span></div>
            <span class="row-side">${g.bytes ? roomText(g.bytes) : "Đang mở"}</span>
            <span class="row-mark">${now === "working" ? '<span class="spinner"></span>' : now === "done" ? icon("check") : ""}</span>
            <button class="btn btn-sm btn-ghost" data-open="${g.id}" aria-expanded="${open}">${open ? "Thu lại" : "Xem file"}</button>
          </label>` + (open ? `<div class="junk-items"><ul>${g.items.map((x) => `<li>${escapeHtml(x)}</li>`).join("")}</ul>${files ? `<ul class="junk-files">${files}</ul>` : ""}${files && rest > 0 ? `<p>và ${rest.toLocaleString("vi")} file nhỏ hơn</p>` : ""}</div>` : "");
      })
      .join("");
  },
  tree: () => dkBranch(dk.room, 0),
  big: () => dk.big.map((f) => dkFile(f)).join(""),
  twins: () =>
    !dk.twins ? sysNote("spinner", "Đang so các file với nhau…")
    : !dk.twins.length ? sysNote("check", "Không có file nào bị trùng (app xem file từ 100 KB trở lên, trừ file của Windows và phần mềm).")
    : dk.twins.map((group) => `<div class="list-group">${group.length} file giống hệt nhau, mỗi file ${roomText(group[0].size)}</div>${group.map((f, i) => dkFile(f, !i)).join("")}`).join(""),
};

const dkTick = (f, more = "") =>
  f.lock ? `<span class="dk-lock" title="${escapeHtml(f.lock)}">${icon("lock")}</span>`
  : `<input type="checkbox" data-path="${escapeHtml(f.path)}" data-size="${f.size}" aria-label="Chọn ${escapeHtml(f.name)}"${dk.picked.has(f.path) || pickedAbove(f.path) ? " checked" : ""}${dk.running || pickedAbove(f.path) ? " disabled" : ""}${more} />`;
const dkShow = (f) => `<button class="icon-btn" data-show="${escapeHtml(f.path)}" title="Mở trong Explorer" aria-label="Mở trong Explorer">${icon("open")}</button>`;

function dkBranch(place, depth) {
  const most = place.rows.length ? place.rows[0].size : 0;
  return place.rows
    .map((f) => {
      const open = f.folder && dk.opened.has(f.path) && dk.below[f.path];
      const part = place.size ? (f.size / place.size) * 100 : 0;
      return `<div class="dk-row${f.folder ? " dk-folder" : ""}" style="--depth:${depth}" ${f.folder ? `data-folder="${escapeHtml(f.path)}"` : ""}>
        ${f.folder ? `<button class="dk-arrow" aria-expanded="${!!open}" aria-label="${open ? "Thu lại" : "Mở ra"}">${icon("chevron")}</button>` : '<span class="dk-arrow"></span>'}
        ${dkTick(f)}${icon(f.folder ? "folder" : "file-text")}
        <span class="dk-name" title="${escapeHtml(f.path)}">${escapeHtml(f.name)}</span>
        ${f.junk ? '<span class="pill pill-done">Xóa được</span>' : ""}<span class="dk-note" title="${escapeHtml(f.note)}">${escapeHtml(f.note)}</span>
        <span class="dk-bar" title="${part.toFixed(1)}% của thư mục chứa nó"><i style="width:${most ? (f.size / most) * 100 : 0}%"></i></span>
        <span class="dk-size">${roomText(f.size)}</span>
        <span class="dk-count">${f.folder ? `${f.files.toLocaleString("vi")} file` : ""}</span>
        <span class="dk-day" title="Lần cuối có thay đổi">${dayText(f.time)}</span>${dkShow(f)}
      </div>${open ? dkBranch(dk.below[f.path], depth + 1) : ""}`;
    })
    .join("") + (place.more[0] ? `<div class="dk-row dk-rest" style="--depth:${depth}">và ${place.more[0].toLocaleString("vi")} mục nhỏ hơn, ${roomText(place.more[1])}</div>` : "")
    + (!depth && place.unseen > 2 ** 28 ? `<div class="dk-row dk-rest" style="--depth:0">Windows giữ riêng thêm ${roomText(place.unseen)}: điểm khôi phục, mục lục của ổ đĩa và thư mục cần quyền quản trị</div>` : "");
}

const dkFile = (f, keep = false) => `<label class="list-row">${dkTick(f)}
  <div class="row-text"><strong title="${escapeHtml(f.path)}">${escapeHtml(f.name)}</strong><span title="${escapeHtml(f.path)}">${escapeHtml(f.lock || folderOf(f.path))}</span></div>
  ${keep ? '<span class="pill pill-done">Nên giữ</span>' : f.junk ? '<span class="pill pill-done">Xóa được</span>' : ""}
  <span class="dk-size">${roomText(f.size)}</span><span class="dk-day">${dayText(f.time)}</span>${dkShow(f)}</label>`;

/* ===== The page ===== */

dk.render = function () {
  const { view, room, running, junk } = dk;
  const { title, desc, note } = DK_VIEWS[view];
  $("lblDkDesc").textContent = desc;
  document.querySelectorAll("#dkModes .mode-tab").forEach((b) => b.classList.toggle("active", b.dataset.mode === view));
  const isRam = view === "ram";
  $("ramRoom").classList.toggle("hidden", !isRam);
  document.querySelectorAll("#panel13 > .dk-drives, #panel13 > .editor-pane, #panel13 > .action-bar").forEach((el) => el.classList.toggle("hidden", isRam));
  if (isRam) return renderRam();

  refill($("dkDrives"), dk.drives
    .map((v) => {
      const full = v.total ? 100 - (v.free / v.total) * 100 : 0;
      const ill = { warning: "có dấu hiệu hỏng", bad: "sắp hỏng" }[v.health];
      return `<button class="drive${full > 90 ? " full" : ""}${room && room.path === `${v.letter}\\` ? " active" : ""}" data-scan="${v.letter}\\"${running ? " disabled" : ""} title="${ill ? `Ổ này báo ${ill}. Chép dữ liệu quan trọng sang ổ khác.` : `Xem thứ gì chiếm chỗ trên ổ ${v.letter}`}">
        <span class="drive-head"><strong>${escapeHtml(v.letter)}</strong><span>${escapeHtml(v.label)}</span><em class="${ill ? "ill" : ""}">${ill || v.kind}</em></span>
        <span class="progress-track"><i class="progress-fill" style="width:${full.toFixed(1)}%"></i></span>
        <span class="drive-room">Còn ${roomText(v.free)}<span> / ${roomText(v.total)}</span></span></button>`;
    })
    .join(""));

  const isJunk = view === "junk";
  refill($("dkList"), isJunk || room ? dkRows[view]() : sysNote(running ? "spinner" : "disk", running ? "Đang xem ổ đĩa…" : "Bấm vào một ổ đĩa ở trên để xem thứ gì chiếm chỗ."));

  $("lblDkTitle").textContent = title;
  $("lblDkMeta").textContent = isJunk || !room ? "" : `${roomText(room.size)} · ${room.files.toLocaleString("vi")} file · ${room.path}`;
  $("btnDkFolder").disabled = !!running;
  $("btnDkAgain").disabled = !!running || (isJunk ? !junk : !room);
  const spare = view === "twins" && (dk.twins || []).length;
  $("btnDkPick").classList.toggle("hidden", isJunk || !(spare || dk.picked.size));
  $("btnDkPick").textContent = dk.picked.size ? "Bỏ chọn hết" : "Chọn các bản thừa";

  const ticked = isJunk ? (junk || []).filter((g) => g.bytes && !dk.off.has(g.id)) : [];
  const size = isJunk ? ticked.reduce((sum, g) => sum + g.bytes, 0) : [...dk.picked.values()].reduce((sum, n) => sum + n, 0);
  const count = isJunk ? ticked.length : dk.picked.size;
  $("lblDkNote").textContent = note || "Thứ bị xóa nằm trong Thùng rác, lấy lại được.";
  $("btnDkGo").disabled = !count || !!running;
  $("btnDkGo").className = `btn ${dk.sure ? "btn-danger" : "btn-primary"} push`;
  $("btnDkGo").textContent = dk.sure ? "Bấm lần nữa để xóa" : isJunk ? (count ? `Dọn ${roomText(size)}` : "Dọn") : count ? `Đưa ${count} mục vào Thùng rác (${roomText(size)})` : "Đưa vào Thùng rác";
};
dk.changed = dk.render;

// The junk and the drives are looked at when the page is seen for the first time, and after every change
async function lookAtStep13(again = false) {
  if (!api() || dk.looking || (dk.junk && !again)) return;
  dk.looking = true;
  dk.junk = null;
  dk.render();
  const drives = api().disk_drives().then((found) => {
    dk.drives = found;
    dk.render();
  });
  dk.junk = await api().disk_junk();
  await drives;
  dk.looking = false;
  dk.render();
}

function showDk(view) {
  Object.assign(dk, { view, sure: false });
  dk.picked.clear();
  if (view === "twins" && dk.room && !dk.twins) startMore(13, () => api().disk_twins());
  dk.render();
  lookAtDk();
}

// Looking for junk keeps the drives busy for a while: not for somebody who only wants to see the RAM. That view stopped when the page was left
const lookAtDk = () => (dk.view === "ram" ? lookAtRam(true) : state.activePage === dk.page && lookAtStep13());

window.__onJunkRow = function (row) {
  dk.states[row.id] = row;
  if (dk.view === "junk") dk.render();
};

dk.ended = async function (event) {
  if (event.room) {
    Object.assign(dk, { room: event.room, big: event.big, twins: null, below: {} });
    dk.picked.clear();
    dk.opened.clear();
    hideEndedStrip("strip13"); // the list says it all
  }
  if (event.twins) dk.twins = event.twins;
  else if (!dk.twins && dk.view === "twins" && dk.room && !event.ok) dk.view = "tree"; // the search was stopped
  if (event.gone) {
    const left = (f) => !event.gone.some((path) => f.path === path || isInside(f.path, path));
    dk.big = dk.big.filter(left);
    dk.twins = dk.twins && dk.twins.map((group) => group.filter(left)).filter((group) => group.length > 1);
    dk.picked.clear();
    const open = [...dk.opened].filter((path) => dk.below[path] && left({ path }));
    const [room, ...below] = await Promise.all([dk.room.path, ...open].map((path) => api().disk_open(path)));
    dk.room = { ...room, unseen: dk.room.unseen };
    dk.below = Object.fromEntries(open.map((path, i) => [path, below[i]]));
    dk.render();
  }
  if (dk.view === "twins" && dk.room && !dk.twins) setTimeout(() => showDk("twins")); // it had to wait for this job
  if (event.tweaked) lookAtRam(true);
  if (event.gone || event.cleaned) {
    await lookAtStep13(true);
    dk.states = {};
  }
};

dk.bind = function () {
  bindRam();
  $("page-step13_disk").addEventListener("keydown", (e) => e.repeat && e.key === "Enter" && e.preventDefault()); // a key held down is one press, not a "yes, really"
  $("dkModes").addEventListener("click", (e) => {
    const b = e.target.closest("[data-mode]");
    if (b) showDk(b.dataset.mode);
  });
  const scan = (folder) => {
    if (dk.view === "junk") dk.view = "tree";
    startMore(13, () => api().disk_scan(folder));
  };
  FILE_OPENERS[13] = (folders) => {
    if (dk.running) return showToast("Đang làm dở việc trước. Đợi xong hoặc bấm Dừng rồi thả lại.", "warn");
    onlyFirst(folders, "xem một thư mục");
    if (["junk", "ram"].includes(dk.view)) showDk("tree");
    scan(folders[0].path);
  };
  $("dkDrives").addEventListener("click", (e) => {
    const b = e.target.closest("[data-scan]");
    if (b) scan(b.dataset.scan);
  });
  $("btnDkFolder").addEventListener("click", () => scan(""));
  $("btnDkAgain").addEventListener("click", () => (dk.view === "junk" ? lookAtStep13(true) : startMore(13, () => api().disk_scan(dk.room.path))));
  $("btnDkPick").addEventListener("click", () => {
    dk.picked = new Map(dk.picked.size ? [] : dk.twins.flatMap((group) => group.slice(1).filter((f) => !f.lock).map((f) => [f.path, f.size])));
    dk.render();
  });
  $("dkList").addEventListener("click", async (e) => {
    const show = e.target.closest("[data-show]");
    const group = e.target.closest("[data-open]");
    if (show || group) e.preventDefault(); // they stand in the label of a tick box
    if (show) return api().reveal_file_path(show.dataset.show);
    const folder = e.target.closest("[data-folder]");
    const key = group ? group.dataset.open : folder && !e.target.matches("input") && folder.dataset.folder;
    if (!key) return;
    if (dk.opened.delete(key)) return dk.render();
    if (folder && !dk.below[key]) dk.below[key] = await api().disk_open(key);
    dk.opened.add(key);
    dk.render();
  });
  $("dkList").addEventListener("change", (e) => {
    const { group, path, size } = e.target.dataset;
    const on = e.target.checked;
    dk.sure = false;
    if (group) dk.off[on ? "delete" : "add"](group);
    else if (!on) dk.picked.delete(path);
    else {
      const same = dk.view === "twins" && dk.twins.find((files) => files.some((f) => f.path === path));
      if (same && same.every((f) => f.path === path || dk.picked.has(f.path))) showToast("Nhóm nào cũng phải giữ lại ít nhất một file.", "warn");
      else {
        [...dk.picked.keys()].filter((below) => isInside(below, path)).forEach((below) => dk.picked.delete(below)); // they go with their folder
        dk.picked.set(path, +size);
      }
    }
    dk.render();
  });
  $("btnDkGo").addEventListener("click", (e) => {
    if (e.detail > 1) return; // a double click is one press, not a "yes, really"
    const ids = (dk.junk || []).filter((g) => g.bytes && !dk.off.has(g.id)).map((g) => g.id);
    const ask = dk.view !== "junk" || ids.includes("recycle_bin"); // the bin holds things of the user
    clearTimeout(dk.timer);
    if (ask && !dk.sure) {
      dk.sure = true;
      dk.timer = setTimeout(() => ((dk.sure = false), dk.render()), 4000);
      return dk.render();
    }
    dk.sure = false;
    startMore(13, () => (dk.view === "junk" ? api().disk_clean(ids) : api().disk_trash([...dk.picked.keys()])));
  });
};
