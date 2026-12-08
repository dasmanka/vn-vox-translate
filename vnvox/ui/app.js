(() => {
  const state = {
    app: null,
    ws: null,
    feed: [],
    toastTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(text) {
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(msg, isError = false) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.toggle("error", Boolean(isError));
    el.classList.remove("hidden");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => el.classList.add("hidden"), 3600);
  }

  async function api(path, options = {}) {
    const resp = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const detail = data?.detail;
      const msg =
        (typeof detail === "string" ? detail : detail?.message) ||
        data?.error?.message ||
        `HTTP ${resp.status}`;
      throw new Error(msg);
    }
    return data;
  }

  function switchTab(tabName) {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tabName}`);
    });
  }

  function renderLicense(lic, settings) {
    const isPro = Boolean(lic?.is_pro);
    $("licenseLabel").textContent = lic?.label || (isPro ? "Pro Active (Offline Verified)" : "Free (1 voice)");
    $("licenseDot").classList.toggle("pro", isPro);
    $("buyProLink").classList.toggle("hidden", isPro);
    $("freeVoicesBanner").classList.toggle("hidden", isPro);

    const detailBadge = $("licenseDetailBadge");
    detailBadge.textContent = lic?.label || "Free (1 voice)";
    detailBadge.classList.toggle("ok", isPro);

    if (settings?.buy_pro_url) {
      $("buyProLink").href = settings.buy_pro_url;
      $("buyProCardLink").href = settings.buy_pro_url;
    }
    if (settings?.buy_tokens_url) {
      $("buyTokensLink").href = settings.buy_tokens_url;
    }
  }

  function renderFeed() {
    const container = $("feedList");
    if (!state.feed.length) {
      container.innerHTML = `<div class="empty-state">Ожидание реплик из игры...<br />Установите мост <code>99_vnvox_bridge.rpy</code> во вкладке «Подключение игр» или отправьте тестовую фразу ниже.</div>`;
      return;
    }

    container.innerHTML = state.feed
      .slice(-50)
      .reverse()
      .map((item) => {
        const isNarrator = !item.speaker;
        const speakerLabel = item.speaker || "Narrator";
        const mainText = item.translated_text || item.original_text || "";
        const origHtml =
          item.translated_text && item.original_text && item.translated_text !== item.original_text
            ? `<div class="feed-original">${escapeHtml(item.original_text)}</div>`
            : "";

        const segChips = (item.segments || [])
          .map((s) => {
            const roleClass = s.role === "narrator" ? "narrator" : "";
            const hitChip = s.cache_hit
              ? `<span class="seg-chip hit">Cache HIT ${s.elapsed_ms ?? 0}ms</span>`
              : s.elapsed_ms
              ? `<span class="seg-chip">Synth ${s.elapsed_ms}ms</span>`
              : "";
            const voiceId = s.voice?.voice_id || "";
            return `<span class="seg-chip ${roleClass}">${escapeHtml(s.role)}: ${escapeHtml(voiceId)}</span>${hitChip}`;
          })
          .join("");

        return `
          <div class="feed-item ${isNarrator ? "narrator" : ""}">
            <div class="feed-meta">
              <div>
                <span class="speaker-tag">${escapeHtml(speakerLabel)}</span>
                <span class="source-tag">${escapeHtml(item.source || "hook")} · ${escapeHtml(item.game_id || "")}</span>
              </div>
              <button class="pill-btn" data-replay="${escapeHtml(mainText)}">▶ Повтор</button>
            </div>
            <div class="feed-text">${escapeHtml(mainText)}</div>
            ${origHtml}
            ${segChips ? `<div class="seg-row">${segChips}</div>` : ""}
          </div>
        `;
      })
      .join("");

    container.querySelectorAll("[data-replay]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api("/api/tts/preview", {
            method: "POST",
            body: JSON.stringify({ text: btn.dataset.replay }),
          });
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });
  }

  function renderCastVoices(characters, catalog, isPro, activeGameId) {
    $("activeGameLabel").textContent = activeGameId;
    const container = $("castList");
    if (!characters || !characters.length) {
      container.innerHTML = `<div class="empty-state">Персонажи появятся автоматически при получении первых реплик из новеллы.</div>`;
      return;
    }

    const optionsHtml = (selectedId) =>
      (catalog || [])
        .map(
          (v) =>
            `<option value="${escapeHtml(v.voice_id)}" ${v.voice_id === selectedId ? "selected" : ""}>${escapeHtml(
              v.label
            )}</option>`
        )
        .join("");

    container.innerHTML = characters
      .map((ch) => {
        const disabledAttr = isPro ? "" : "disabled";
        return `
          <div class="cast-row" data-speaker="${escapeHtml(ch.speaker_key)}">
            <div class="cast-row-top">
              <span class="cast-name">${escapeHtml(ch.display_name)}</span>
              <span class="source-tag">${escapeHtml(ch.role)} · ${Number(ch.speed || 1).toFixed(2)}x</span>
            </div>
            <div class="cast-controls">
              <select class="select voice-select" ${disabledAttr}>
                ${optionsHtml(ch.voice_id)}
              </select>
              <button class="btn btn-ghost btn-sm preview-char-btn" type="button" title="Прослушать голос">▶</button>
            </div>
          </div>
        `;
      })
      .join("");

    container.querySelectorAll(".cast-row").forEach((row) => {
      const speakerKey = row.dataset.speaker;
      const select = row.querySelector(".voice-select");
      const previewBtn = row.querySelector(".preview-char-btn");

      select.addEventListener("change", async () => {
        try {
          await api(`/api/games/${encodeURIComponent(activeGameId)}/voices/${encodeURIComponent(speakerKey)}`, {
            method: "PUT",
            body: JSON.stringify({
              voice_id: select.value,
              speed: state.app?.settings?.tts_speed || 1.0,
            }),
          });
          showToast(`Голос сохранён для ${speakerKey}`);
        } catch (err) {
          showToast(err.message, true);
          await loadState(activeGameId);
        }
      });

      previewBtn.addEventListener("click", async () => {
        try {
          await api("/api/tts/preview", {
            method: "POST",
            body: JSON.stringify({
              voice_id: select.value,
              text: "Hello! Voice channel preview is working smoothly.",
            }),
          });
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });
  }

  function renderGlossary(glossary) {
    $("glossaryGameName").textContent = glossary?.game_id || "default_game";
    const badge = $("hubGlossaryIdBadge");
    if (glossary?.hub_glossary_id) {
      badge.textContent = `X-Glossary-Id: ${glossary.hub_glossary_id}`;
      badge.classList.add("ok");
    } else {
      badge.textContent = "Локальный (не синхронизирован)";
      badge.classList.remove("ok");
    }

    const entries = Object.entries(glossary?.entries || {});
    const list = $("glossaryList");
    if (!entries.length) {
      list.innerHTML = `<div class="empty-state">Глоссарий пуст. Добавьте пары «Оригинал → Перевод» для стабильности имён персонажей.</div>`;
      return;
    }

    list.innerHTML = entries
      .map(
        ([src, dst]) => `
          <div class="glossary-row">
            <div><strong>${escapeHtml(src)}</strong> &nbsp;→&nbsp; <span>${escapeHtml(dst)}</span></div>
            <button class="btn btn-danger-outline btn-sm" data-del-term="${escapeHtml(src)}">Удалить</button>
          </div>
        `
      )
      .join("");

    list.querySelectorAll("[data-del-term]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const gid = state.app?.active_game_id || "default_game";
        try {
          const res = await api(`/api/games/${encodeURIComponent(gid)}/glossary/${encodeURIComponent(btn.dataset.delTerm)}`, {
            method: "DELETE",
          });
          renderGlossary(res);
          showToast("Термин удалён");
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });
  }

  function renderSettings(data) {
    const cfg = data.settings;
    $("quickTtsToggle").checked = Boolean(cfg.tts_enabled);
    $("lunaTtsToggle").checked = Boolean(cfg.luna_xunity_tts_enabled);
    $("translateOnHookToggle").checked = Boolean(cfg.translate_on_hook);

    // Providers dropdown
    const provSel = $("ttsProviderSelect");
    provSel.innerHTML = (data.providers || [])
      .map(
        (p) =>
          `<option value="${escapeHtml(p.name)}" ${p.name === cfg.tts_provider ? "selected" : ""}>${escapeHtml(
            p.display_name
          )}${p.available ? "" : " [не готов]"}</option>`
      )
      .join("");

    const activeProv = (data.providers || []).find((p) => p.name === cfg.tts_provider);
    $("providerStatusText").textContent = activeProv ? activeProv.status : "";

    // Base voice dropdown
    const voiceSel = $("defaultVoiceSelect");
    const voices = activeProv?.voices || data.voices_catalog || [];
    voiceSel.innerHTML = voices
      .map(
        (v) =>
          `<option value="${escapeHtml(v.voice_id)}" ${v.voice_id === cfg.tts_default_voice ? "selected" : ""}>${escapeHtml(
            v.label
          )}</option>`
      )
      .join("");

    $("ttsSpeedRange").value = cfg.tts_speed ?? 1.0;
    $("speedValLabel").textContent = `${Number(cfg.tts_speed ?? 1.0).toFixed(2)}x`;
    $("ttsVolumeRange").value = cfg.tts_volume ?? 1.0;
    $("volumeValLabel").textContent = `${Math.round(Number(cfg.tts_volume ?? 1.0) * 100)}%`;

    $("translationModeSelect").value = cfg.translation_mode || "core_hub";
    $("sourceLangInput").value = cfg.source_lang || "auto";
    $("targetLangInput").value = cfg.target_lang || "ru";
    $("hubApiUrlInput").value = cfg.hub_api_url || "http://127.0.0.1:8080";
    $("hubKeyHint").textContent = cfg.has_hub_api_key ? `(сохранён: ${cfg.hub_api_key_masked})` : "(не задан)";
    $("byokBaseUrlInput").value = cfg.byok_base_url || "https://api.openai.com/v1";
    $("byokKeyHint").textContent = cfg.has_byok_api_key ? `(сохранён: ${cfg.byok_api_key_masked})` : "(не задан)";
    $("byokModelInput").value = cfg.byok_model || "gpt-4o-mini";

    if (cfg.last_renpy_game_path && !$("renpyPathInput").value) {
      $("renpyPathInput").value = cfg.last_renpy_game_path;
    }

    toggleTranslationFields(cfg.translation_mode);

    const c = data.cache || {};
    $("cacheStatsText").textContent = `${c.file_count || 0} файлов · ${c.total_mb || 0} MB / ${c.max_cache_mb || 500} MB · Hits: ${c.hits || 0}`;

    // Games selector
    const gSel = $("gameSelect");
    gSel.innerHTML = (data.games || [])
      .map(
        (g) =>
          `<option value="${escapeHtml(g.game_id)}" ${g.game_id === data.active_game_id ? "selected" : ""}>${escapeHtml(
            g.title || g.game_id
          )}</option>`
      )
      .join("");
  }

  function toggleTranslationFields(mode) {
    $("coreHubFields").classList.toggle("hidden", mode !== "core_hub");
    $("byokFields").classList.toggle("hidden", mode !== "byok");
  }

  async function refreshBalance() {
    try {
      const bal = await api("/api/balance");
      if (!bal.configured) {
        $("balanceText").textContent = "Прокси: нет sk-syn ключа";
      } else if (bal.error) {
        $("balanceText").textContent = "Прокси: оффлайн";
      } else {
        const tok = Number(bal.token_balance || 0).toLocaleString("ru-RU");
        const mins = Number(bal.audio_minutes_balance || 0).toFixed(1);
        $("balanceText").textContent = `${tok} tok · ${mins} мин TTS`;
      }
    } catch {
      $("balanceText").textContent = "Прокси: недоступен";
    }
  }

  async function loadState(gameId = null) {
    const q = gameId ? `?game_id=${encodeURIComponent(gameId)}` : "";
    const data = await api(`/api/state${q}`);
    state.app = data;
    state.feed = data.feed || [];
    renderLicense(data.license, data.settings);
    renderSettings(data);
    renderCastVoices(data.characters, data.voices_catalog, data.license?.is_pro, data.active_game_id);
    renderGlossary(data.glossary);
    renderFeed();
  }

  function connectWebSocket() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/feed`);
    state.ws = ws;

    ws.onopen = () => {
      $("wsBadge").classList.add("connected");
      $("wsText").textContent = "Live";
    };

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "history") {
          state.feed = msg.items || [];
          renderFeed();
        } else if (msg.type === "dialogue") {
          state.feed.push(msg);
          if (state.feed.length > 80) state.feed.shift();
          renderFeed();
          if (msg.characters && state.app) {
            state.app.active_game_id = msg.game_id || state.app.active_game_id;
            renderCastVoices(msg.characters, state.app.voices_catalog, state.app.license?.is_pro, state.app.active_game_id);
          }
        } else if (msg.type === "license_updated" && state.app) {
          state.app.license = msg.license;
          renderLicense(msg.license, state.app.settings);
        }
      } catch {
        // Ignore malformed messages
      }
    };

    ws.onclose = () => {
      $("wsBadge").classList.remove("connected");
      $("wsText").textContent = "Reconnecting";
      setTimeout(connectWebSocket, 2000);
    };
  }

  function bindEvents() {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $("openLicenseTabBtn").addEventListener("click", () => switchTab("settings"));
    $("refreshBalanceBtn").addEventListener("click", refreshBalance);

    $("stopAudioBtn").addEventListener("click", async () => {
      try {
        await api("/api/audio/stop", { method: "POST" });
        showToast("Воспроизведение остановлено");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("clearFeedBtn").addEventListener("click", () => {
      state.feed = [];
      renderFeed();
    });

    $("quickTtsToggle").addEventListener("change", async (e) => {
      await api("/api/settings", {
        method: "POST",
        body: JSON.stringify({ tts_enabled: e.target.checked }),
      });
      showToast(e.target.checked ? "Озвучка TTS включена" : "Озвучка TTS приостановлена");
    });

    $("lunaTtsToggle").addEventListener("change", async (e) => {
      await api("/api/settings", {
        method: "POST",
        body: JSON.stringify({ luna_xunity_tts_enabled: e.target.checked }),
      });
      if (e.target.checked && !state.app?.license?.is_pro) {
        showToast("Озвучка Luna/XUnity активируется после ввода Pro-ключа VNV-...", true);
      } else {
        showToast(e.target.checked ? "Озвучка переводов Luna/XUnity включена" : "Озвучка Luna/XUnity выключена");
      }
    });

    $("gameSelect").addEventListener("change", async (e) => {
      await api("/api/settings", {
        method: "POST",
        body: JSON.stringify({ active_game_id: e.target.value }),
      });
      await loadState(e.target.value);
    });

    // Test Simulator
    $("simForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const speaker = $("simSpeaker").value.trim() || null;
      const text = $("simText").value.trim();
      if (!text) return;
      try {
        await api("/api/hook", {
          method: "POST",
          body: JSON.stringify({
            game_id: state.app?.active_game_id || "default_game",
            speaker,
            text,
          }),
        });
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Ren'Py Injector
    const showBridgeStatus = (b) => {
      const box = $("bridgeStatusBox");
      if (b.installed) {
        box.innerHTML = `<strong>Установлен</strong> в <code>${escapeHtml(b.target_file)}</code><br/>Синхронный перевод в окно игры: <strong>${
          b.sync_translate ? "Включён" : "Выключен (0 мс async)"
        }</strong>`;
      } else {
        const extra = b.removed_files?.length ? `<br/>Удалены файлы: <code>${escapeHtml(b.removed_files.join(", "))}</code>` : "";
        box.innerHTML = `Мост не установлен в <code>${escapeHtml(b.game_dir)}</code>.${extra}`;
      }
    };

    $("checkBridgeBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/injector/status", {
          method: "POST",
          body: JSON.stringify({ game_path: $("renpyPathInput").value }),
        });
        showBridgeStatus(res.bridge);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("installBridgeBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/injector/install", {
          method: "POST",
          body: JSON.stringify({
            game_path: $("renpyPathInput").value,
            sync_translate: $("renpySyncToggle").checked,
          }),
        });
        showBridgeStatus(res.bridge);
        showToast("Мост 99_vnvox_bridge.rpy успешно установлен!");
        await loadState();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("uninstallBridgeBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/injector/uninstall", {
          method: "POST",
          body: JSON.stringify({ game_path: $("renpyPathInput").value }),
        });
        showBridgeStatus(res.bridge);
        showToast("Мост удалён без следов!");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Copy buttons
    document.querySelectorAll("[data-copy]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(btn.dataset.copy);
          showToast(`Скопировано: ${btn.dataset.copy}`);
        } catch {
          showToast(btn.dataset.copy);
        }
      });
    });

    // Glossary
    $("glossaryForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const gid = state.app?.active_game_id || "default_game";
      const source_term = $("glossarySource").value.trim();
      const target_term = $("glossaryTarget").value.trim();
      if (!source_term || !target_term) return;
      try {
        const res = await api(`/api/games/${encodeURIComponent(gid)}/glossary`, {
          method: "PUT",
          body: JSON.stringify({ source_term, target_term, sync_hub: true }),
        });
        $("glossarySource").value = "";
        $("glossaryTarget").value = "";
        renderGlossary(res);
        showToast(res.sync_error ? `Сохранено локально (${res.sync_error})` : "Термин добавлен в глоссарий");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("syncGlossaryBtn").addEventListener("click", async () => {
      const gid = state.app?.active_game_id || "default_game";
      try {
        const res = await api(`/api/games/${encodeURIComponent(gid)}/glossary/sync`, { method: "POST" });
        renderGlossary(res);
        showToast(`Глоссарий синхронизирован (${res.hub_glossary_id})`);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Settings
    $("translationModeSelect").addEventListener("change", (e) => toggleTranslationFields(e.target.value));
    $("ttsSpeedRange").addEventListener("input", (e) => {
      $("speedValLabel").textContent = `${Number(e.target.value).toFixed(2)}x`;
    });
    $("ttsVolumeRange").addEventListener("input", (e) => {
      $("volumeValLabel").textContent = `${Math.round(Number(e.target.value) * 100)}%`;
    });

    $("ttsProviderSelect").addEventListener("change", async (e) => {
      const prov = (state.app?.providers || []).find((p) => p.name === e.target.value);
      $("providerStatusText").textContent = prov ? prov.status : "";
      const voices = prov?.voices || [];
      $("defaultVoiceSelect").innerHTML = voices
        .map((v) => `<option value="${escapeHtml(v.voice_id)}">${escapeHtml(v.label)}</option>`)
        .join("");
    });

    $("saveSettingsBtn").addEventListener("click", async () => {
      const patch = {
        tts_provider: $("ttsProviderSelect").value,
        tts_default_voice: $("defaultVoiceSelect").value,
        tts_speed: Number($("ttsSpeedRange").value),
        tts_volume: Number($("ttsVolumeRange").value),
        translation_mode: $("translationModeSelect").value,
        source_lang: $("sourceLangInput").value.trim() || "auto",
        target_lang: $("targetLangInput").value.trim() || "ru",
        translate_on_hook: $("translateOnHookToggle").checked,
        hub_api_url: $("hubApiUrlInput").value.trim() || "http://127.0.0.1:8080",
        byok_base_url: $("byokBaseUrlInput").value.trim(),
        byok_model: $("byokModelInput").value.trim(),
      };
      const hubKey = $("hubApiKeyInput").value.trim();
      if (hubKey) patch.hub_api_key = hubKey;
      const byokKey = $("byokApiKeyInput").value.trim();
      if (byokKey) patch.byok_api_key = byokKey;

      try {
        await api("/api/settings", { method: "POST", body: JSON.stringify(patch) });
        $("hubApiKeyInput").value = "";
        $("byokApiKeyInput").value = "";
        showToast("Настройки сохранены");
        await loadState();
        await refreshBalance();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("previewBaseVoiceBtn").addEventListener("click", async () => {
      try {
        await api("/api/tts/preview", {
          method: "POST",
          body: JSON.stringify({
            provider: $("ttsProviderSelect").value,
            voice_id: $("defaultVoiceSelect").value,
            speed: Number($("ttsSpeedRange").value),
            text: "Проверка голоса VN-Vox. Озвучка визуальных новелл готова к работе.",
          }),
        });
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("clearCacheBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/cache/clear", { method: "POST" });
        showToast(`Кэш очищен (удалено файлов: ${res.removed_files})`);
        await loadState();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Offline License
    $("licenseForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const key = $("licenseKeyInput").value.trim();
      if (!key) return;
      try {
        const res = await api("/api/license/activate", {
          method: "POST",
          body: JSON.stringify({ license_key: key }),
        });
        $("licenseKeyInput").value = "";
        $("licenseVerifyMessage").textContent = `Успешно активировано офлайн! UID: ${res.license.uid}, Tier: ${res.license.tier}`;
        showToast("Pro-лицензия активирована офлайн!");
        await loadState();
      } catch (err) {
        $("licenseVerifyMessage").textContent = `Ошибка проверки: ${err.message}`;
        showToast(err.message, true);
      }
    });

    $("removeLicenseBtn").addEventListener("click", async () => {
      await api("/api/license", { method: "DELETE" });
      $("licenseVerifyMessage").textContent = "Лицензия сброшена (активен Free-режим).";
      showToast("Лицензия удалена");
      await loadState();
    });
  }

  async function init() {
    bindEvents();
    try {
      await loadState();
      await refreshBalance();
    } catch (err) {
      showToast(`Ошибка загрузки состояния: ${err.message}`, true);
    }
    connectWebSocket();
  }

  init();
})();
