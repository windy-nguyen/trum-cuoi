/* Content Script v3.0 — 100% Trusted Types Safe (ZERO innerHTML / ZERO new DOMParser!)
 * Priority order on YouTube:
 *   1) NATIVE YOUTUBE CC MODE (Default when Song ngữ is OFF):
 *      Switches YouTube's OWN CC directly to Vietnamese (0ms delay, 100% identical to YouTube CC, ZERO extra box!)
 *   2) SERVER-TRANSLATED TIMEDTEXT (`&tlang=vi&fmt=json3` — 0ms delay for Bilingual or fallback):
 *      Matches YouTube's compact CC style & cleanly hides native CC via `html.vs-hide-native-cc`!
 *   3) FULL-SENTENCE LIVE CC FALLBACK (Livestreams without tlang, Netflix, Bilibili, HTML5):
 *      Joins wrapped lines into full context so "Hong Kong Giants" never breaks mid-word!
 */
(() => {
  if (window.__vietsubStudioContentLoadedV3) return;
  window.__vietsubStudioContentLoadedV3 = true;

  const HOST = location.hostname.toLowerCase();
  const IS_YT = HOST.includes("youtube.com");
  const IS_NETFLIX = HOST.includes("netflix.com");
  const IS_BILI = HOST.includes("bilibili.com");

  const DEFAULTS = {
    enabled: true,
    dstLang: "vi",
    dualSub: false,       // Fresh key! Default OFF -> uses YouTube's 100% native 0ms CC directly!
    hideNative: true,
    fontSize: 19,
    bottomOffset: 58,
  };

  let cfg = { ...DEFAULTS };
  let videoKey = "";
  let nativeYtActive = false;
  let nativeTrying = IS_YT;   // Grace period so Native YouTube CC never flashes fallback overlay!
  let cuesOrig = [];
  let cuesTr = [];
  let usingTimedText = false;
  let activeEngineLabel = "Đang dò CC YouTube...";

  const transCache = new Map();
  let lastLiveOrig = "";
  let lastLiveVi = "";
  let liveDebounce = null;
  let liveReqSeq = 0;

  let overlayEl = null;
  let viEl = null;
  let origEl = null;
  let ctrlBtn = null;
  let domObserver = null;
  let trackedVideo = null;

  function loadSettings() {
    chrome.storage.sync.get(DEFAULTS, (res) => {
      cfg = { ...DEFAULTS, ...(res || {}) };
      applySettings(true);
    });
  }

  chrome.storage.onChanged.addListener((changes) => {
    const modeChanged = !!(changes.enabled || changes.dstLang || changes.dualSub);
    for (const [k, v] of Object.entries(changes)) cfg[k] = v.newValue;
    if (changes.dstLang) {
      transCache.clear();
      cuesTr = [];
      for (const c of cuesOrig) {
        c.vi = "";
        c.pending = false;
      }
    }
    applySettings(modeChanged);
  });

  function getHostContainer() {
    if (IS_YT) return document.querySelector(".html5-video-player") || document.getElementById("movie_player");
    if (IS_NETFLIX) return document.querySelector(".watch-video--player-view") || document.querySelector(".watch-video");
    if (IS_BILI) return document.querySelector(".bpx-player-video-area") || document.querySelector(".bilibili-player-video-wrap");
    const vid = document.querySelector("video");
    return vid ? vid.parentElement : null;
  }

  function getVideo() {
    if (IS_YT) return document.querySelector("video.html5-main-video") || document.querySelector("video");
    return document.querySelector("video");
  }

  function setHideNativeClass(shouldHide) {
    // Attach on <html> so YouTube's player JS can NEVER strip it and cause double overlapping boxes!
    document.documentElement.classList.toggle("vs-hide-native-cc", !!shouldHide);
  }

  /* Pure DOM creation (ZERO innerHTML -> 100% Trusted Types safe!) */
  function ensureOverlay() {
    const container = getHostContainer();
    if (!container) return false;

    if (!IS_YT && getComputedStyle(container).position === "static") {
      container.style.position = "relative";
    }

    if (!overlayEl || !container.contains(overlayEl)) {
      overlayEl = document.createElement("div");
      overlayEl.id = "vs-yt-overlay";
      overlayEl.className = "vs-hidden";

      const box = document.createElement("div");
      box.className = "vs-yt-box";

      viEl = document.createElement("div");
      viEl.className = "vs-yt-vi";

      origEl = document.createElement("div");
      origEl.className = "vs-yt-orig";
      origEl.style.display = "none";

      box.appendChild(viEl);
      box.appendChild(origEl);
      overlayEl.appendChild(box);
      container.appendChild(overlayEl);
    }

    if (IS_YT) {
      const rightCtrls = container.querySelector(".ytp-right-controls");
      if (rightCtrls && (!ctrlBtn || !rightCtrls.contains(ctrlBtn))) {
        ctrlBtn = document.createElement("button");
        ctrlBtn.className = "ytp-button vs-yt-ctrl-btn";
        ctrlBtn.title = "Bật/Tắt Vietsub Studio (Trùng CC YouTube 0ms)";

        const pill = document.createElement("span");
        pill.className = "vs-yt-ctrl-pill";
        pill.textContent = "VI";
        ctrlBtn.appendChild(pill);

        ctrlBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          cfg.enabled = !cfg.enabled;
          chrome.storage.sync.set({ enabled: cfg.enabled });
          applySettings(true);
        });
        rightCtrls.insertBefore(ctrlBtn, rightCtrls.firstChild);
      }
    }

    // Apply style properties directly without recursing
    const needHideNative = !!(cfg.enabled && cfg.hideNative && !nativeYtActive && !nativeTrying);
    setHideNativeClass(needHideNative);

    if (overlayEl) {
      overlayEl.style.setProperty("--vs-fs", `${cfg.fontSize}px`);
      overlayEl.style.setProperty("--vs-bottom", `${cfg.bottomOffset}px`);
      if (!cfg.enabled || nativeYtActive || nativeTrying) overlayEl.classList.add("vs-hidden");
    }
    if (ctrlBtn) ctrlBtn.classList.toggle("vs-on", !!cfg.enabled);
    return true;
  }

  function triggerNativeYouTubeMode() {
    if (!IS_YT) return;
    if (cfg.enabled && !cfg.dualSub) nativeTrying = true;
    else nativeTrying = false;
    window.dispatchEvent(
      new CustomEvent("VIETSUB_STUDIO_APPLY_NATIVE", {
        detail: { dstLang: cfg.dstLang, enabled: cfg.enabled, bilingual: cfg.dualSub },
      })
    );
  }

  function applySettings(triggerNative = false) {
    if (!cfg.enabled) {
      nativeYtActive = false;
    }
    ensureOverlay();
    if (IS_YT && triggerNative) {
      triggerNativeYouTubeMode();
    }
    if (!cfg.enabled || nativeYtActive) {
      if (overlayEl) overlayEl.classList.add("vs-hidden");
      setHideNativeClass(false);
      return;
    }
    if (usingTimedText) syncTimedTextFrame();
    else if (lastLiveVi || lastLiveOrig) renderText(lastLiveVi, lastLiveOrig);
  }

  function renderText(viText, origText) {
    if (nativeYtActive || !cfg.enabled) {
      if (overlayEl) overlayEl.classList.add("vs-hidden");
      return;
    }
    if (!ensureOverlay() || !overlayEl) return;
    const cleanVi = (viText || "").trim();
    const cleanOrig = (origText || "").trim();
    if (!cleanVi && !cleanOrig) {
      overlayEl.classList.add("vs-hidden");
      return;
    }

    setHideNativeClass(cfg.hideNative);
    viEl.textContent = cleanVi || cleanOrig;

    const showOrig = cfg.dualSub && cleanOrig && cleanOrig !== cleanVi;
    origEl.style.display = showOrig ? "block" : "none";
    if (showOrig) origEl.textContent = cleanOrig;

    overlayEl.classList.remove("vs-hidden");
  }

  /* ===== ENGINE 1: 0ms TimedText (Server `tlang=vi` + Batch Fallback for Bilingual) ===== */
  function decodeEntities(str) {
    return String(str || "")
      .replace(/&#(\d+);/g, (_m, d) => String.fromCharCode(parseInt(d, 10)))
      .replace(/&#x([0-9a-fA-F]+);/g, (_m, h) => String.fromCharCode(parseInt(h, 16)))
      .replace(/&amp;/g, "&")
      .replace(/&lt;/g, "<")
      .replace(/&gt;/g, ">")
      .replace(/&quot;/g, '"')
      .replace(/&apos;|&#39;/g, "'");
  }

  function parseJson3Cues(data) {
    const out = [];
    for (const ev of data.events || []) {
      if (!ev || !Array.isArray(ev.segs)) continue;
      const text = ev.segs
        .map((s) => (s && s.utf8 ? s.utf8 : ""))
        .join("")
        .replace(/\n+/g, " ")
        .replace(/\s+/g, " ")
        .trim();
      if (!text) continue;
      const start = (ev.tStartMs || 0) / 1000;
      const dur = Math.max(0.45, (ev.dDurationMs || 2800) / 1000);
      out.push({ start, end: start + dur, text, vi: "", pending: false });
    }
    for (let i = 0; i < out.length - 1; i++) {
      if (out[i].end > out[i + 1].start) {
        out[i].end = Math.max(out[i].start + 0.3, out[i + 1].start);
      }
    }
    return out;
  }

  function parseXmlCuesSafe(xmlStr) {
    const out = [];
    const textRe = /<(?:text|p)\s+([^>]+)>([\s\S]*?)<\/(?:text|p)>/gi;
    let m;
    while ((m = textRe.exec(xmlStr || "")) !== null) {
      const attrs = m[1] || "";
      const body = decodeEntities((m[2] || "").replace(/<[^>]+>/g, " "))
        .replace(/\s+/g, " ")
        .trim();
      if (!body) continue;
      const stM = attrs.match(/\bstart="([\d.]+)"/i);
      const durM = attrs.match(/\bdur="([\d.]+)"/i);
      const tM = attrs.match(/\bt="(\d+)"/i);
      const dM = attrs.match(/\bd="(\d+)"/i);
      const start = stM ? parseFloat(stM[1]) : tM ? parseFloat(tM[1]) / 1000 : 0;
      const dur = durM ? parseFloat(durM[1]) : dM ? parseFloat(dM[1]) / 1000 : 2.6;
      out.push({ start, end: start + Math.max(0.45, dur), text: body, vi: "", pending: false });
    }
    return out;
  }

  function findCueAtTime(arr, t) {
    let lo = 0;
    let hi = arr.length - 1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (t >= arr[mid].start && t <= arr[mid].end + 0.14) return mid;
      if (t < arr[mid].start) hi = mid - 1;
      else lo = mid + 1;
    }
    return -1;
  }

  let retryAt = 0; // after a refusal Google is left alone for a while, else it blocks for much longer
  function pretranslateWindow(centerIdx) {
    if (!cuesOrig.length || cuesTr.length > 0 || !cfg.enabled || nativeYtActive || Date.now() < retryAt) return;
    const start = Math.max(0, centerIdx - 1);
    const end = Math.min(cuesOrig.length, start + 24);
    const batchIndices = [];
    const batchLines = [];
    for (let i = start; i < end; i++) {
      if (!cuesOrig[i].vi && !cuesOrig[i].pending) {
        cuesOrig[i].pending = true;
        batchIndices.push(i);
        batchLines.push(cuesOrig[i].text);
      }
    }
    if (!batchIndices.length) return;

    chrome.runtime.sendMessage(
      { type: "TRANSLATE_BATCH", lines: batchLines, src: "auto", dst: cfg.dstLang },
      (res) => {
        if (chrome.runtime.lastError || !res || !res.ok) {
          for (const idx of batchIndices) if (cuesOrig[idx]) cuesOrig[idx].pending = false;
          retryAt = Date.now() + 15000;
          return;
        }
        const arr = res.results || [];
        for (let j = 0; j < batchIndices.length; j++) {
          const idx = batchIndices[j];
          if (cuesOrig[idx]) {
            cuesOrig[idx].vi = arr[j] || cuesOrig[idx].text;
            cuesOrig[idx].pending = false;
          }
        }
        syncTimedTextFrame();
      }
    );
  }

  function syncTimedTextFrame() {
    if (nativeYtActive || !usingTimedText || !cfg.enabled) return;
    const vid = getVideo();
    if (!vid) return;
    const t = vid.currentTime;

    if (cuesTr.length > 0) {
      const idxTr = findCueAtTime(cuesTr, t);
      const idxOr = cuesOrig.length ? findCueAtTime(cuesOrig, t) : -1;
      if (idxTr >= 0) {
        renderText(cuesTr[idxTr].text, idxOr >= 0 ? cuesOrig[idxOr].text : "");
      } else if (overlayEl) {
        overlayEl.classList.add("vs-hidden");
      }
      return;
    }

    if (cuesOrig.length > 0) {
      const idx = findCueAtTime(cuesOrig, t);
      if (idx >= 0) {
        pretranslateWindow(idx);
        renderText(cuesOrig[idx].vi || cuesOrig[idx].text, cuesOrig[idx].text);
      } else if (overlayEl) {
        overlayEl.classList.add("vs-hidden");
      }
    }
  }

  if (IS_YT) {
    window.addEventListener("VIETSUB_STUDIO_NATIVE_STATUS", (ev) => {
      const d = ev.detail || {};
      nativeTrying = false;
      nativeYtActive = !!d.active;
      if (nativeYtActive) {
        clearTimeout(liveDebounce);
        liveReqSeq++;
        activeEngineLabel = "⚡ CC Chính Chủ YouTube (0ms)";
        setHideNativeClass(false);
        if (overlayEl) overlayEl.classList.add("vs-hidden");
      } else {
        setHideNativeClass(cfg.enabled && cfg.hideNative);
        if (d.reason === "bilingual_mode") activeEngineLabel = "⚡ Song Ngữ YouTube (0ms)";
      }
      ensureOverlay();
      if (!nativeYtActive && !usingTimedText) {
        lastLiveOrig = "";
        handleLiveDomMutation();
      }
    });

    window.addEventListener("VIETSUB_STUDIO_TIMEDTEXT", (ev) => {
      const detail = ev.detail || {};
      const parsed = detail.format === "xml" ? parseXmlCuesSafe(detail.xml) : parseJson3Cues(detail.data);
      if (parsed.length < 4) return;

      const isAlreadyDst =
        detail.isTranslated || new RegExp(`[?&](tlang|lang)=${cfg.dstLang}(&|$)`, "i").test(detail.url || "");
      if (isAlreadyDst) {
        cuesTr = parsed;
      } else {
        cuesOrig = parsed;
      }
      usingTimedText = true;
      if (!nativeYtActive) {
        activeEngineLabel = cuesTr.length ? `⚡ Song Ngữ 0ms (${cuesTr.length} câu)` : `⚡ YouTube 0ms (${cuesOrig.length} câu)`;
        syncTimedTextFrame();
      }
    });
  }

  /* ===== ENGINE 2: Full-Sentence Live CC Fallback (Livestreams without tlang, Netflix, Bilibili) ===== */
  function readFullCaptionSentence() {
    if (IS_YT) {
      // Join all visible segments into ONE intact sentence so "Hong Kong Giants" NEVER splits across wrapped lines!
      const segs = document.querySelectorAll(".ytp-caption-window-container .ytp-caption-segment");
      if (!segs.length) return "";
      return Array.from(segs)
        .map((el) => (el.textContent || "").replace(/\s+/g, " ").trim())
        .filter(Boolean)
        .join(" ")
        .replace(/\s+/g, " ")
        .trim();
    }
    if (IS_NETFLIX) {
      const els = document.querySelectorAll(".player-timedtext-text-container span");
      return Array.from(els).map((e) => (e.textContent || "").trim()).filter(Boolean).join(" ").trim();
    }
    if (IS_BILI) {
      const els = document.querySelectorAll(".bpx-player-subtitle-panel-text");
      return Array.from(els).map((e) => (e.textContent || "").trim()).filter(Boolean).join(" ").trim();
    }
    return "";
  }

  function handleLiveDomMutation() {
    if (!cfg.enabled || nativeYtActive || nativeTrying || usingTimedText) return;
    const fullText = readFullCaptionSentence();
    if (!fullText) {
      if (lastLiveOrig) {
        lastLiveOrig = "";
        lastLiveVi = "";
        if (overlayEl) overlayEl.classList.add("vs-hidden");
      }
      return;
    }

    activeEngineLabel = IS_YT ? "🔴 YouTube Live (~0.1s)" : IS_NETFLIX ? "🎬 Netflix (~0.1s)" : "🌐 Live CC (~0.1s)";
    if (fullText === lastLiveOrig) return;
    lastLiveOrig = fullText;

    const hit = transCache.get(fullText);
    if (hit) {
      lastLiveVi = hit;
      renderText(hit, fullText);
      return;
    }

    clearTimeout(liveDebounce);
    // Keep snappy (~55ms) so live speech feels fluid without flickering every single character
    const delay = /[.?!。！？,]$/.test(fullText) ? 15 : 55;
    liveDebounce = setTimeout(() => {
      const seq = ++liveReqSeq;
      chrome.runtime.sendMessage(
        { type: "TRANSLATE_ONE", text: fullText, src: "auto", dst: cfg.dstLang },
        (res) => {
          if (chrome.runtime.lastError || !res || !res.ok || !res.translated) return;
          transCache.set(fullText, res.translated);
          if (transCache.size > 400) transCache.delete(transCache.keys().next().value);
          if (seq !== liveReqSeq) return;
          lastLiveVi = res.translated;
          renderText(lastLiveVi, lastLiveOrig);
        }
      );
    }, delay);
  }

  /* ===== ENGINE 3: Universal HTML5 <video> <track> ===== */
  function hookHtml5TextTracks() {
    if (IS_YT || IS_NETFLIX || IS_BILI) return;
    const vid = getVideo();
    if (!vid || vid === trackedVideo) return;
    trackedVideo = vid;

    const bindTrack = (track) => {
      if (!track || track.__vsBound) return;
      track.__vsBound = true;
      track.addEventListener("cuechange", () => {
        if (!cfg.enabled) return;
        const active = track.activeCues;
        if (!active || !active.length) {
          if (overlayEl) overlayEl.classList.add("vs-hidden");
          return;
        }
        const orig = Array.from(active)
          .map((c) => (c.text || "").replace(/<[^>]+>/g, "").replace(/\s+/g, " ").trim())
          .filter(Boolean)
          .join(" ");
        if (!orig) return;
        activeEngineLabel = "🌐 HTML5 Video Track";
        const hit = transCache.get(orig);
        if (hit) {
          renderText(hit, orig);
          return;
        }
        chrome.runtime.sendMessage({ type: "TRANSLATE_ONE", text: orig, src: "auto", dst: cfg.dstLang }, (res) => {
          if (res && res.ok && res.translated) {
            transCache.set(orig, res.translated);
            renderText(res.translated, orig);
          }
        });
      });
    };

    if (vid.textTracks) {
      for (let i = 0; i < vid.textTracks.length; i++) bindTrack(vid.textTracks[i]);
      vid.textTracks.addEventListener("addtrack", (e) => bindTrack(e.track));
    }
  }

  function attachDomObserver() {
    if (domObserver) domObserver.disconnect();
    const container = getHostContainer();
    if (!container) return;
    if (IS_YT || IS_NETFLIX || IS_BILI) {
      domObserver = new MutationObserver(() => {
        if (!nativeYtActive && !usingTimedText) handleLiveDomMutation();
      });
      domObserver.observe(container, { childList: true, subtree: true, characterData: true });
    }
  }

  function checkNavigation() {
    const vid = getVideo();
    if (!vid && !IS_YT) return;

    const params = new URLSearchParams(location.search);
    const curKey = IS_YT ? params.get("v") || location.pathname : location.href;
    if (curKey !== videoKey) {
      videoKey = curKey;
      nativeYtActive = false;
      cuesOrig = [];
      cuesTr = [];
      usingTimedText = false;
      lastLiveOrig = "";
      lastLiveVi = "";
      activeEngineLabel = IS_YT ? "Đang bật CC YouTube Tiếng Việt..." : "Đang chờ video...";
      if (overlayEl) overlayEl.classList.add("vs-hidden");

      if (IS_YT && (location.pathname.startsWith("/watch") || location.pathname.startsWith("/live") || location.pathname.startsWith("/shorts"))) {
        // Retry native YouTube CC activation as player hydrates
        setTimeout(() => triggerNativeYouTubeMode(), 250);
        setTimeout(() => { if (!nativeYtActive) triggerNativeYouTubeMode(); }, 900);
        setTimeout(() => { if (!nativeYtActive && !usingTimedText) triggerNativeYouTubeMode(); }, 2000);
      }
    }
    ensureOverlay();
    attachDomObserver();
    hookHtml5TextTracks();
    if (!nativeYtActive && !usingTimedText) handleLiveDomMutation();
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg) return false;
    if (msg.type === "GET_STATUS") {
      const ccBtn = IS_YT ? document.querySelector("button.ytp-subtitles-button") : null;
      const ccOn = ccBtn ? ccBtn.getAttribute("aria-pressed") === "true" : false;
      sendResponse({
        ok: true,
        isYt: IS_YT,
        hasVideo: !!getVideo(),
        nativeYtActive,
        usingTimedText,
        cueCount: cuesTr.length || cuesOrig.length,
        ccOn,
        hasCcBtn: !!ccBtn,
        engine: activeEngineLabel,
        lastVi: lastLiveVi,
      });
      return true;
    }
    if (msg.type === "FORCE_ENABLE_CC") {
      triggerNativeYouTubeMode();
      sendResponse({ ok: true });
      return true;
    }
    return false;
  });

  setInterval(() => {
    if (!nativeYtActive && usingTimedText && cfg.enabled) syncTimedTextFrame();
  }, 100);

  if (IS_YT) document.addEventListener("yt-navigate-finish", checkNavigation);
  setInterval(checkNavigation, 1400);

  loadSettings();
  checkNavigation();
})();
