const rm = {
  now: null,
  tweaks: null,
  order: [],
  sure: "",
  asked: new Map(),
  icons: new Map(),
};
const LITTLE = 20 << 20;
const ASK_AGAIN = 10000;
const STILL_AT_WORK = 30000;
const FORGET = 60000;

async function lookAtRam(first = false) {
  clearTimeout(rm.timer);
  if (!api() || dk.view !== "ram" || state.activePage !== dk.page) return;
  if (first) api().ram_tweaks().then((rows) => ((rm.tweaks = rows), dk.render()));
  if (!document.hidden) {
    rm.now = await api().ram_look();
    if (first) rm.order = [];
    const known = new Set(rm.order);
    rm.order.push(...rm.now.apps.map((a) => a.key).filter((key) => !known.has(key)));
    const there = new Set(rm.now.apps.map((a) => a.key));
    rm.asked.forEach((when, key) => (!there.has(key) || Date.now() - when > FORGET) && rm.asked.delete(key));
    rm.now.apps.filter((a) => !rm.icons.has(a.key)).forEach(async ({ key }) => {
      rm.icons.set(key, "");
      rm.icons.set(key, await api().ram_icon(key));
      if (!$("ramRoom").matches(":active")) dk.render();
    });
    if (!$("ramRoom").matches(":active")) dk.render();
  }
  clearTimeout(rm.timer);
  rm.timer = setTimeout(lookAtRam, 2500);
}

function renderRam() {
  if (rm.now) renderStick(rm.now);
  const { idle, sure } = rm.now || {};
  const worth = sure && idle >= LITTLE;
  $("btnRamGo").disabled = !worth || !!dk.running;
  $("btnRamGo").lastElementChild.textContent = worth ? `Làm nhẹ ${roomText(idle)}` : "Làm nhẹ";
  $("lblRamGo").textContent = !sure ? "Đang xem app nào đứng yên…" : worth ? "App vẫn mở, không mất gì" : "Không có app nào đứng yên mà giữ nhiều RAM";
  [[$("ramWays"), ramWays()], [$("ramApps"), ramApps()]].forEach(([list, html]) => html !== list.shown && refill(list, (list.shown = html)));
}

function renderStick({ total, used, cached, commit, limit }) {
  const part = total / 16;
  const fill = (size, i) => {
    const share = (size - i * part) / part;
    return `scaleX(${share < 0.15 ? 0 : share > 0.85 ? 1 : share.toFixed(2)})`;
  };
  document.querySelectorAll("#ramStick .ram-chip").forEach((chip, i) => {
    chip.firstElementChild.style.transform = fill(used + cached, i);
    chip.lastElementChild.style.transform = fill(used, i);
  });
  $("ramStick").setAttribute("aria-label", `Đang dùng ${roomText(used)} trong ${roomText(total)} RAM`);
  $("lblRamPct").textContent = `${Math.round((used / total) * 100)}%`;
  $("lblRamUsed").textContent = roomText(used);
  $("lblRamCached").textContent = roomText(cached);
  $("lblRamFree").textContent = roomText(Math.max(0, total - used - cached));
  $("ramCommitBar").style.width = `${(commit / limit) * 100}%`;
  $("lblRamCommit").textContent = `${roomText(commit)} / ${roomText(limit)}${commit / limit > 0.9 ? ", sắp đầy" : ""}`;
  $("lblRamCommit").parentElement.classList.toggle("full", commit / limit > 0.9);
}

const ramWay = (n, sign, name, desc, end) => `<div class="ram-way"><span class="ram-sign" data-t="${n}">${icon(sign)}</span><div><b>${escapeHtml(name)}</b><p>${escapeHtml(desc)}</p></div>${end}</div>`;

function ramWays() {
  const { idle, idle_count, sure } = rm.now || {};
  const about = !sure ? "Đợi khoảng 10 giây để biết app nào không làm gì." : idle < LITTLE ? "Không có app nào đứng yên mà còn giữ nhiều RAM."
    : `${idle_count} tiến trình đang ngồi chơi mà vẫn giữ RAM. Lấy lại thì app chỉ chậm hơn một chút ở lần dùng kế tiếp.`;
  return `<h2>Làm nhẹ ngay</h2>${ramWay(13, "sleep", "RAM của app đang đứng yên", about, sure ? `<strong>${roomText(idle)}</strong>` : `<span class="spinner"></span>`)}
    <h2>Nhẹ lâu dài</h2>${rm.tweaks ? rm.tweaks.map(ramTweak).join("") : `<div class="ram-way"><span class="spinner"></span><p>Đang xem thiết lập của Windows…</p></div>`}`;
}

function ramTweak(t) {
  const button = (look, back, text) => `<button class="btn btn-sm ${look}" data-tweak="${t.id}" data-back="${back}"${dk.running ? " disabled" : ""}>${text}</button>`;
  return ramWay(...(t.id === "compression" ? [2, "press"] : [1, "disk"]), t.name, t.desc, t.back ? button("btn-secondary", 1, "Trả lại như cũ") : t.do ? button("btn-soft", "", t.do) : "<span></span>");
}

function ramApps() {
  if (!rm.now) return `<h2>App giữ nhiều RAM nhất</h2><div class="ram-way"><span class="spinner"></span><p>Đang xem RAM…</p></div>`;
  const { apps, rest, system } = rm.now;
  const most = Math.max(1, ...apps.map((a) => a.ram));
  const rows = rm.order.map((key) => apps.find((a) => a.key === key)).filter(Boolean);
  return `<h2>App giữ nhiều RAM nhất</h2>${rows.map((a) => ramApp(a, most)).join("")}
    <p class="ram-rest">${rest[0]} app nhỏ hơn: ${roomText(rest[1])}. Windows, driver và phần nhiều app dùng chung: ${roomText(system)}.</p>`;
}

function ramApp(a, most) {
  const since = rm.asked.get(a.key);
  const waits = since && Date.now() - since < (a.window ? ASK_AGAIN : STILL_AT_WORK);
  const force = !a.held;
  const about = waits ? "Đang đóng…"
    : since && a.window ? "App chưa đóng. Có thể nó đang hỏi bạn lưu file, bạn xem ở cửa sổ của nó."
    : since ? "Cửa sổ đã đóng, app vẫn chạy ngầm, có thể còn đang lưu."
    : force && a.window ? "App đang treo, không trả lời." : "";
  const sure = rm.sure === `${force} ${a.key}`;
  const label = sure ? (force ? "Mất phần chưa lưu, bấm lần nữa" : "Việc đang làm sẽ dừng, bấm lần nữa") : force ? "Tắt hẳn" : "Đóng";
  const locked = a.locked || (!a.window && a.held);
  const picture = rm.icons.get(a.key);
  const colour = 1 + ([...a.key].reduce((sum, letter) => (sum * 31 + letter.charCodeAt(0)) % 9973, 7) % 13);
  const more = [`${a.count} tiến trình, giữ chỗ ${roomText(a.promised)} bộ nhớ ảo`, ...a.parts.map(([name, count]) => `${name} × ${count}`)].join("\n");
  return `<div class="ram-app">
    ${picture ? `<img src="${picture}" alt="" />` : `<span class="ram-letter" data-t="${colour}">${escapeHtml(a.name.slice(0, 1).toUpperCase())}</span>`}
    <div title="${escapeHtml(more)}"><b>${escapeHtml(a.name)}</b><strong>${roomText(a.ram)}</strong><span class="dk-bar"><i style="width:${(a.ram / most) * 100}%"></i></span>${about && `<span class="note">${about}</span>`}</div>
    ${locked ? `<span class="dk-lock" title="${escapeHtml(locked)}">${icon("lock")}</span>` : `<button class="btn btn-sm ${sure ? "btn-danger" : "btn-secondary"}" data-end="${escapeHtml(a.key)}" data-force="${force ? 1 : ""}"${waits ? " disabled" : ""}>${label}</button>`}
  </div>`;
}

async function endApp(key, force) {
  const what = `${force} ${key}`;
  clearTimeout(rm.timer2);
  if (rm.sure !== what) {
    rm.sure = what;
    rm.timer2 = setTimeout(() => ((rm.sure = ""), dk.render()), 4000);
    return dk.render();
  }
  rm.sure = "";
  rm.asked.set(key, Date.now());
  dk.render();
  const r = await api().ram_close(key, force);
  if (r.error) {
    rm.asked.delete(key);
    showToast(r.error, "warn");
  }
  lookAtRam();
}

function bindRam() {
  $("ramStick").innerHTML = `${`<span class="ram-chip"><i class="cached"></i><i></i></span>`.repeat(16)}<b class="pins"></b><b class="pins"></b>`;
  $("ramRoom").addEventListener("click", (e) => {
    const { end, force, tweak, back } = (e.target.closest("[data-end], [data-tweak]") || { dataset: {} }).dataset;
    if (end && e.detail < 2) endApp(end, !!force);
    if (tweak) startMore(13, () => api().ram_tweak(tweak, !!back));
  });
  $("btnRamGo").addEventListener("click", (e) => e.detail < 2 && startMore(13, () => api().ram_free()));
}
