const DEFAULTS = { enabled: true, dstLang: "vi", dualSub: false, hideNative: true, fontSize: 19, bottomOffset: 58 };
const $ = (id) => document.getElementById(id);

let activeTabId = null;

function save() {
  chrome.storage.sync.set({
    enabled: $("chkEnabled").checked,
    dstLang: $("selDst").value,
    dualSub: $("chkBi").checked,
    hideNative: true,
    fontSize: parseInt($("rngFs").value, 10) || 19,
    bottomOffset: parseInt($("rngBot").value, 10) || 58,
  });
}

function queryTabStatus(tab, retryAfterInject = true) {
  if (!tab || !tab.id) {
    $("lblStatus").textContent = "Mở video YouTube / Web để bắt đầu.";
    return;
  }
  activeTabId = tab.id;
  chrome.tabs.sendMessage(tab.id, { type: "GET_STATUS" }, (res) => {
    if (chrome.runtime.lastError || !res) {
      if (retryAfterInject && tab.url && /^https?:\/\//i.test(tab.url)) {
        $("lblStatus").textContent = "Đang nạp vào tab hiện tại...";
        chrome.runtime.sendMessage({ type: "ENSURE_INJECTED", tabId: tab.id, url: tab.url }, (inj) => {
          if (inj && inj.ok) setTimeout(() => queryTabStatus(tab, false), 400);
          else $("lblStatus").textContent = "Bấm F5 tải lại trang video!";
        });
      } else {
        $("lblStatus").textContent = "Mở YouTube rồi bấm F5.";
      }
      return;
    }

    const box = $("statusBox");
    const btnCc = $("btnForceCc");
    if (res.nativeYtActive || res.usingTimedText || res.ccOn || res.lastVi) {
      box.classList.add("ok");
      $("lblStatus").textContent = `✅ ${res.engine}`;
      btnCc.classList.add("hidden");
    } else if (res.isYt && res.hasCcBtn) {
      box.classList.remove("ok");
      $("lblStatus").textContent = "Bấm Bật CC để kích hoạt Vietsub:";
      btnCc.classList.remove("hidden");
    } else if (res.hasVideo) {
      box.classList.add("ok");
      $("lblStatus").textContent = `✅ ${res.engine}`;
      btnCc.classList.add("hidden");
    } else {
      box.classList.remove("ok");
      $("lblStatus").textContent = "Chưa thấy video trên tab này.";
      btnCc.classList.add("hidden");
    }
  });
}

chrome.storage.sync.get(DEFAULTS, (res) => {
  const c = { ...DEFAULTS, ...(res || {}) };
  $("chkEnabled").checked = !!c.enabled;
  $("selDst").value = c.dstLang;
  $("chkBi").checked = !!c.dualSub;
  $("rngFs").value = String(c.fontSize);
  $("lblFs").textContent = `${c.fontSize}px`;
  $("rngBot").value = String(c.bottomOffset);
  $("lblBot").textContent = `${c.bottomOffset}px`;
});

chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => queryTabStatus(tabs && tabs[0], true));

$("btnForceCc").addEventListener("click", () => {
  if (!activeTabId) return;
  chrome.tabs.sendMessage(activeTabId, { type: "FORCE_ENABLE_CC" }, () => {
    setTimeout(() => {
      chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => queryTabStatus(tabs && tabs[0], false));
    }, 500);
  });
});

["chkEnabled", "selDst", "chkBi"].forEach((id) => $(id).addEventListener("change", save));
$("rngFs").addEventListener("input", () => {
  $("lblFs").textContent = `${$("rngFs").value}px`;
  save();
});
$("rngBot").addEventListener("input", () => {
  $("lblBot").textContent = `${$("rngBot").value}px`;
  save();
});
