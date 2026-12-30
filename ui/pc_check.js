/* Step 4, the view "Kiểm tra máy": the disks with their age, health and speed, and what else is in this PC (tools/pc_check.py) */

const pc = (moreSteps[4] = {
  page: "step4_sys_driver",
  options: {},
  kept: {},
  machine: null, // [{name, lines}]; null = not looked yet
  disks: [], // with their drives
  others: [], // drives on no disk of this PC: network, virtual
  speeds: {}, // drive -> {read, write, small} in MB a second, {state} while it is measured, {error}
});

const dots = (n, digits = 0) => n.toLocaleString("vi-VN", { maximumFractionDigits: digits });
// Makers count in thousands: a disk of 1 TB is called so here, too
const madeSize = (bytes) => (bytes >= 1e12 ? `${dots(bytes / 1e12, 1)} TB` : `${dots(bytes / 1e9)} GB`);
const lived = (hours) => (hours >= 8760 ? `${dots(hours / 8760, 1)} năm` : hours >= 730 ? `${dots(hours / 730)} tháng` : `${dots(hours / 24)} ngày`);
const diskKind = (d) => [d.spins ? "HDD" : d.bus === "USB" ? "Ổ cắm ngoài" : "SSD", d.bus === "USB" ? "" : d.bus, madeSize(d.size), d.turns ? `${dots(d.turns)} vòng/phút` : ""].filter(Boolean).join(" · ");

// [label, value, explanation]
function diskFacts(d) {
  return [
    d.hours != null && [`Đã chạy ${dots(d.hours)} giờ`, d.hours < 48 ? "mới" : lived(d.hours), `Tổng thời gian có điện, cộng dồn từ lúc ổ còn mới. Đây không phải ngày mua. Đã bật ${dots(d.starts || 0)} lần.`],
    d.remains != null && ["Còn dùng", d.remains < 730 ? "sắp hết" : d.remains >= 87600 ? "trên 10 năm" : `~${lived(d.remains)}`, `Ước tính theo giờ có điện, không phải theo lịch: máy bật nửa ngày thì được gấp đôi. ${d.spins ? "Tính theo mức HDD thường bền 5 năm chạy liên tục." : "Tính theo độ bền đã mòn từ trước tới giờ."} Ổ vẫn có thể hỏng sớm hơn, nên giữ bản sao dữ liệu.`],
    d.left != null && ["Độ bền còn", `${d.left}%`, "Theo lượng dữ liệu đã ghi. SSD nào cũng mòn dần theo số lần ghi."],
    d.heat && ["Nhiệt độ", `${d.heat}°C`, "Lúc vừa xem"],
    d.written && ["Đã ghi", madeSize(d.written), "Tổng dữ liệu đã ghi từ lúc ổ còn mới"],
    d.starts != null && d.left == null && ["Bật tắt", `${dots(d.starts)} lần`, d.cut ? `${dots(d.cut)} lần mất điện đột ngột hoặc đầu đọc phải rút gấp` : ""],
  ].filter(Boolean);
}

function speedOf(root) {
  const s = pc.speeds[root];
  if (!s) return "";
  if (s.error) return `<span class="pc-bad" title="Chưa đo được">${escapeHtml(s.error[0].toUpperCase() + s.error.slice(1))}</span>`;
  if (s.state) return `<span class="spinner"></span>Đang đo…`;
  const n = (v) => `<b>${dots(v, v < 10 ? 1 : 0)}</b>`;
  return `<span title="File nhỏ 4 KB nằm rải rác: ${dots(s.small, 1)} MB/s. Số này quyết định máy mở app nhanh hay chậm.">Đọc ${n(s.read)} · Ghi ${n(s.write)} MB/s<i> · File nhỏ ${n(s.small)}</i></span>`;
}

function driveRow(v) {
  const used = v.size ? 1 - v.free / v.size : 0;
  return `<div class="pc-drive">
      <strong>${escapeHtml(v.root.slice(0, 2))}</strong>
      <div class="dk-bar${used > 0.92 ? " full" : ""}"><i style="width:${(used * 100).toFixed(1)}%"></i></div>
      <span class="pc-free" title="${escapeHtml([v.label, v.system, roomText(v.size)].filter(Boolean).join(" · "))}">trống ${roomText(v.free)}${v.label ? ` · ${escapeHtml(v.label)}` : ""}</span>
      <span class="pc-speed">${speedOf(v.root)}</span>
    </div>`;
}

function diskCard(d) {
  const [look, word] = { ok: ["done", "Tốt"], warn: ["warn", "Để ý"], bad: ["error", "Có lỗi"] }[d.state] || ["", "Không rõ"];
  return `<article class="pc-disk">
      <header>
        <span class="row-sign">${icon("disk")}</span>
        <div class="row-text"><strong>${escapeHtml(d.name)}</strong><span>${escapeHtml(diskKind(d))}</span>${d.slot ? `<span class="pc-slot">${escapeHtml(d.slot)}</span>` : ""}</div>
        <span class="pill pill-${look}">${look && icon(look === "done" ? "ok" : "alert")}${word}</span>
      </header>
      ${d.note ? `<p class="pc-note ${d.state}">${escapeHtml(d.note)}</p>` : ""}
      ${d.hours != null ? `<dl class="pc-facts">${diskFacts(d).map(([k, v, why]) => `<div title="${escapeHtml(why)}"><dt>${k}</dt><dd>${v}</dd></div>`).join("")}</dl>` : ""}
      ${d.volumes.map(driveRow).join("")}
    </article>`;
}

pc.render = () => {
  const busy = !!pc.running;
  const drives = [...pc.disks.flatMap((d) => d.volumes), ...pc.others];
  $("btnPcSpeed").disabled = busy || !drives.length;
  $("btnPcLook").disabled = busy;
  $("btnPcCopy").disabled = !pc.machine;
  if (!pc.machine) return;
  refill($("pcDisks"), pc.disks.map(diskCard).join("") + (pc.others.length ? `<article class="pc-disk"><header><span class="row-sign">${icon("link")}</span><div class="row-text"><strong>Ổ khác</strong><span>Ổ mạng, ổ ảo</span></div></header>${pc.others.map(driveRow).join("")}</article>` : ""));
  refill($("pcMachine"), pc.machine.map(({ name, lines }) => `<div><dt>${escapeHtml(name)}</dt><dd>${lines.map((l, i) => `<${i ? "span" : "b"}>${escapeHtml(l)}</${i ? "span" : "b"}>`).join("")}</dd></div>`).join(""));
};

pc.look = async () => {
  if (!api()) return;
  const r = await api().step4_check();
  if (r.ok) Object.assign(pc, { machine: r.machine, disks: r.disks, others: r.others });
  else showToast(r.error, "err");
  pc.render();
};

pc.heard = ({ root, speed }) => {
  pc.speeds[root] = speed;
  pc.render();
};
pc.ended = () => {
  Object.keys(pc.speeds).forEach((root) => pc.speeds[root].state && delete pc.speeds[root]); // stopped in the middle
  pc.look(); // the disks are warmer now
};

// Everything as plain text, to be sent to somebody who helps
function pcText() {
  const drive = (v) => {
    const s = pc.speeds[v.root];
    return `  ${v.root.slice(0, 2)} ${v.label ? `${v.label}, ` : ""}${roomText(v.size)}, trống ${roomText(v.free)}${s && s.read ? `, đọc ${dots(s.read)} MB/s, ghi ${dots(s.write)} MB/s, file nhỏ ${dots(s.small, 1)} MB/s` : ""}`;
  };
  return [
    ...pc.machine.map(({ name, lines }) => `${name}: ${lines.join("\n  ")}`),
    ...pc.disks.map((d) => [`Ổ ${d.name}: ${[diskKind(d), d.slot].filter(Boolean).join(" · ")}`, [...diskFacts(d).map(([k, v]) => (/\d/.test(k) ? `${k.toLowerCase()} (${v})` : `${k.toLowerCase()} ${v}`)), d.note].filter(Boolean).join(", "), ...d.volumes.map(drive)].filter(Boolean).join("\n  ").replace(/\n {4}/g, "\n  ")),
    ...pc.others.map((v) => drive(v).trim()),
  ].join("\n");
}

pc.bind = () => {
  $("btnPcSpeed").addEventListener("click", () => startMore(4, () => api().step4_speed()));
  $("btnPcLook").addEventListener("click", pc.look);
  $("btnPcCopy").addEventListener("click", async () => {
    await api().write_clipboard(pcText());
    showToast("Đã copy thông tin máy.", "ok");
  });
};
