/* Main-World Hook v3.0 for YouTube:
 * 1) NATIVE MODE (DEFAULT — 0ms, 100% identical to YouTube CC!):
 *    Uses YouTube's own internal `movie_player.setOption("captions", "track", { ..., translationLanguage })`
 *    so YouTube itself displays crisp Vietnamese right inside its native CC box with ZERO extra overlay!
 * 2) BILINGUAL / FALLBACK MODE (0ms server-side `tlang=vi` timedtext):
 *    Fetches BOTH original JSON3 and `&tlang=vi&fmt=json3` directly from YouTube for 0ms dual-sub sync!
 */
(() => {
  if (window.__vietsubStudioHookedV3) return;
  window.__vietsubStudioHookedV3 = true;

  let lastNativeTrack = null;

  function emit(name, detail) {
    window.dispatchEvent(new CustomEvent(name, { detail }));
  }

  function emitTimedText(url, text, isTranslated = false) {
    try {
      if (!url || !url.includes("/api/timedtext")) return;
      const trimmed = (text || "").trim();
      if (!trimmed) return;
      if (trimmed[0] === "{") {
        const data = JSON.parse(trimmed);
        if (data && Array.isArray(data.events) && data.events.length > 0) {
          emit("VIETSUB_STUDIO_TIMEDTEXT", { url: String(url), format: "json3", data, isTranslated });
        }
      } else if (trimmed.startsWith("<")) {
        emit("VIETSUB_STUDIO_TIMEDTEXT", { url: String(url), format: "xml", xml: trimmed, isTranslated });
      }
    } catch (_) {}
  }

  // Passively intercept /api/timedtext responses
  const origFetch = window.fetch;
  window.fetch = async function (...args) {
    const resp = await origFetch.apply(this, args);
    try {
      const reqUrl = typeof args[0] === "string" ? args[0] : (args[0] && args[0].url) || "";
      if (reqUrl.includes("/api/timedtext")) {
        const isTr = /[?&]tlang=/i.test(reqUrl);
        resp.clone().text().then((txt) => emitTimedText(reqUrl, txt, isTr)).catch(() => {});
      }
    } catch (_) {}
    return resp;
  };

  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    this.__vsUrl = typeof url === "string" ? url : String(url || "");
    return origOpen.call(this, method, url, ...rest);
  };
  XMLHttpRequest.prototype.send = function (...args) {
    if (this.__vsUrl && this.__vsUrl.includes("/api/timedtext")) {
      const isTr = /[?&]tlang=/i.test(this.__vsUrl);
      this.addEventListener("load", () => {
        try {
          if (typeof this.responseText === "string") emitTimedText(this.__vsUrl, this.responseText, isTr);
        } catch (_) {}
      });
    }
    return origSend.apply(this, args);
  };

  function getPlayer() {
    return document.getElementById("movie_player") || document.querySelector(".html5-video-player");
  }

  function applyNativeYouTubeCC(dstLang, enabled, bilingual) {
    const player = getPlayer();
    if (!player || typeof player.getOption !== "function" || typeof player.setOption !== "function") {
      emit("VIETSUB_STUDIO_NATIVE_STATUS", { active: false, reason: "no_player" });
      return false;
    }

    try {
      if (typeof player.loadModule === "function") player.loadModule("captions");

      if (!enabled) {
        // Restore original track without translationLanguage when turned OFF
        const cur = player.getOption("captions", "track");
        if (cur && cur.translationLanguage) {
          const restored = { languageCode: cur.languageCode };
          if (cur.vss_id) restored.vss_id = cur.vss_id;
          player.setOption("captions", "track", restored);
        }
        emit("VIETSUB_STUDIO_NATIVE_STATUS", { active: false, reason: "disabled" });
        return false;
      }

      // If bilingual mode is ON, we want original track + our compact dual-line overlay instead of pure single-lang native CC
      if (bilingual) {
        const cur = player.getOption("captions", "track");
        if (cur && cur.translationLanguage) {
          const restored = { languageCode: cur.languageCode };
          if (cur.vss_id) restored.vss_id = cur.vss_id;
          player.setOption("captions", "track", restored);
        }
        emit("VIETSUB_STUDIO_NATIVE_STATUS", { active: false, reason: "bilingual_mode" });
        tryFetchDualTracks(dstLang);
        return false;
      }

      // Ensure YouTube CC button is ON so captions actually display
      const ccBtn = document.querySelector("button.ytp-subtitles-button");
      if (ccBtn && ccBtn.getAttribute("aria-pressed") === "false") {
        ccBtn.click();
      }

      const tracklist = player.getOption("captions", "tracklist") || [];
      const cur = player.getOption("captions", "track") || {};
      const dstShort = String(dstLang || "vi").toLowerCase().split("-")[0];

      // Already displaying target Vietnamese natively!
      if (
        (cur.languageCode && cur.languageCode.toLowerCase().split("-")[0] === dstShort && !cur.translationLanguage) ||
        (cur.translationLanguage && String(cur.translationLanguage.languageCode || "").toLowerCase().split("-")[0] === dstShort)
      ) {
        emit("VIETSUB_STUDIO_NATIVE_STATUS", { active: true, mode: "native_yt", lang: dstLang });
        return true;
      }

      if (!tracklist.length) {
        emit("VIETSUB_STUDIO_NATIVE_STATUS", { active: false, reason: "no_tracklist" });
        return false;
      }

      // 1) If YouTube already has a native track in target language (e.g., human Vietnamese sub), pick it directly!
      const nativeDst = tracklist.find(
        (t) => t && t.languageCode && t.languageCode.toLowerCase().split("-")[0] === dstShort
      );
      if (nativeDst) {
        player.setOption("captions", "track", nativeDst);
        emit("VIETSUB_STUDIO_NATIVE_STATUS", { active: true, mode: "native_yt_direct", lang: dstLang });
        return true;
      }

      // 2) Pick active/best base track and ask YouTube's native player to auto-translate it server-side (0ms!)
      const base =
        (cur && cur.languageCode ? tracklist.find((t) => t.vss_id === cur.vss_id || t.languageCode === cur.languageCode) : null) ||
        tracklist.find((t) => t && t.kind !== "asr") ||
        tracklist[0];

      if (!base || !base.languageCode) {
        emit("VIETSUB_STUDIO_NATIVE_STATUS", { active: false, reason: "no_base_track" });
        return false;
      }

      // Check if YouTube supports auto-translation on this track (is_translatable !== false)
      if (base.is_translatable === false) {
        emit("VIETSUB_STUDIO_NATIVE_STATUS", { active: false, reason: "not_translatable" });
        tryFetchDualTracks(dstLang);
        return false;
      }

      lastNativeTrack = base;
      const translatedTrack = {
        languageCode: base.languageCode,
        translationLanguage: { languageCode: dstLang, languageName: dstLang },
      };
      if (base.vss_id) translatedTrack.vss_id = base.vss_id;
      if (base.kind) translatedTrack.kind = base.kind;
      if (base.name) translatedTrack.name = base.name;

      player.setOption("captions", "track", translatedTrack);

      // Verify after 260ms that YouTube actually accepted translationLanguage
      setTimeout(() => {
        try {
          const check = player.getOption("captions", "track") || {};
          const gotLang = String(
            (check.translationLanguage && check.translationLanguage.languageCode) || check.languageCode || ""
          )
            .toLowerCase()
            .split("-")[0];
          if (gotLang === dstShort) {
            emit("VIETSUB_STUDIO_NATIVE_STATUS", { active: true, mode: "native_yt", lang: dstLang });
          } else {
            emit("VIETSUB_STUDIO_NATIVE_STATUS", { active: false, reason: "yt_rejected_tlang" });
            tryFetchDualTracks(dstLang);
          }
        } catch (_) {
          emit("VIETSUB_STUDIO_NATIVE_STATUS", { active: false, reason: "verify_err" });
        }
      }, 260);
      return true;
    } catch (_) {
      emit("VIETSUB_STUDIO_NATIVE_STATUS", { active: false, reason: "exception" });
      return false;
    }
  }

  // Fetch original + server-translated (&tlang=vi) JSON3 tracks for 0ms Bilingual or fallback!
  async function tryFetchDualTracks(dstLang) {
    try {
      const player = getPlayer();
      const pr =
        (player && typeof player.getPlayerResponse === "function" ? player.getPlayerResponse() : null) ||
        window.ytInitialPlayerResponse;
      if (!pr) return;
      const isLive = !!(
        pr.videoDetails &&
        (pr.videoDetails.isLive || pr.microformat?.playerMicroformatRenderer?.liveBroadcastDetails?.isLiveNow)
      );
      if (isLive) {
        emit("VIETSUB_STUDIO_IS_LIVE", { isLive: true });
        return;
      }
      const tracks = pr?.captions?.playerCaptionsTracklistRenderer?.captionTracks;
      if (!Array.isArray(tracks) || !tracks.length) return;

      const base = tracks.find((t) => t.kind !== "asr") || tracks[0];
      if (!base || !base.baseUrl) return;

      const origUrl = base.baseUrl.includes("fmt=") ? base.baseUrl : base.baseUrl + "&fmt=json3";
      const origResp = await origFetch(origUrl);
      if (origResp.ok) emitTimedText(origUrl, await origResp.text(), false);

      const dstShort = String(dstLang || "vi").toLowerCase().split("-")[0];
      if ((base.languageCode || "").toLowerCase().split("-")[0] !== dstShort && base.isTranslatable !== false) {
        const trUrl = origUrl + `&tlang=${encodeURIComponent(dstLang || "vi")}`;
        const trResp = await origFetch(trUrl);
        if (trResp.ok) emitTimedText(trUrl, await trResp.text(), true);
      }
    } catch (_) {}
  }

  window.addEventListener("VIETSUB_STUDIO_APPLY_NATIVE", (ev) => {
    const d = ev.detail || {};
    applyNativeYouTubeCC(d.dstLang || "vi", d.enabled !== false, !!d.bilingual);
  });

  window.addEventListener("VIETSUB_STUDIO_REQUEST_TRACKS", (ev) => {
    const d = ev.detail || {};
    tryFetchDualTracks(d.dstLang || "vi");
  });
})();
