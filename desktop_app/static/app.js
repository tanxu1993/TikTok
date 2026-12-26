(() => {
  "use strict";

  const state = {
    currentModule: "trending",
    subModes: {
      video: "info",
      user: "info",
      comment: "list",
      hashtag: "videos",
      sound: "videos",
      playlist: "videos",
      search: "users",
    },
    settings: null,
    health: null,
    currentResult: null,
    selectedIndices: new Set(),
    loading: false,
    activeTaskId: null,
    taskPollTimer: null,
    capturePollTimer: null,
    installPollTimer: null,
  };

  // -------------------- 工具函数 --------------------

  const $ = (sel) => document.querySelector(sel);

  function escapeHtml(val) {
    if (val === null || val === undefined) return "";
    return String(val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatNumber(num) {
    const n = Number(num || 0);
    if (!Number.isFinite(n)) return "0";
    if (n >= 100000000) return `${(n / 100000000).toFixed(2)}亿`;
    if (n >= 10000) return `${(n / 10000).toFixed(1)}万`;
    return n.toLocaleString("zh-CN");
  }

  function showToast(msg, type = "info", duration = 3500) {
    const box = $("#toast-container");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, duration);
  }

  async function apiRequest(url, options = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const contentType = resp.headers.get("content-type") || "";
    if (!resp.ok) {
      let detail = `请求失败 (HTTP ${resp.status})`;
      if (contentType.includes("application/json")) {
        try {
          const data = await resp.json();
          detail = data.detail || data.message || detail;
        } catch (_) {}
      }
      throw new Error(detail);
    }
    if (contentType.includes("application/json")) {
      return await resp.json();
    }
    return resp;
  }

  function showErrorBanner(message) {
    $("#error-banner-body").textContent = message;
    $("#error-banner").classList.remove("hidden");
  }

  function hideErrorBanner() {
    $("#error-banner").classList.add("hidden");
  }

  // -------------------- 顶部状态栏 --------------------

  async function refreshHealth() {
    try {
      const data = await apiRequest("/api/health");
      state.health = data;
      $("#version-hint").textContent = `版本 v${data.version || "1.0.0"}`;

      const browserBadge = $("#browser-badge");
      if (data.browser && data.browser.ready) {
        browserBadge.querySelector(".dot").className = "dot dot-green";
        $("#browser-badge-text").textContent = `浏览器：${data.browser.recommended_label}`;
      } else {
        browserBadge.querySelector(".dot").className = "dot dot-red";
        $("#browser-badge-text").textContent = "未检测到浏览器（点此设置）";
      }

      const sessBadge = $("#session-badge");
      if (data.connected) {
        sessBadge.querySelector(".dot").className = "dot dot-green";
        $("#session-badge-text").textContent = "TikTok 会话已连接";
      } else {
        sessBadge.querySelector(".dot").className = "dot dot-gray";
        $("#session-badge-text").textContent = "会话未连接（查询时自动连接）";
      }

      const tokenBadge = $("#token-badge");
      if (data.has_ms_token) {
        tokenBadge.querySelector(".dot").className = "dot dot-green";
        $("#token-badge-text").textContent = "已配置凭证 (msToken)";
      } else {
        tokenBadge.querySelector(".dot").className = "dot dot-yellow";
        $("#token-badge-text").textContent = "未配置凭证";
      }
    } catch (_) {
      $("#session-badge").querySelector(".dot").className = "dot dot-red";
      $("#session-badge-text").textContent = "后台服务连接失败";
    }
  }

  async function loadSettings() {
    state.settings = await apiRequest("/api/settings");
    return state.settings;
  }

  // -------------------- 8 大模块表单定义 --------------------

  const MODULE_META = {
    trending: {
      title: "热门趋势",
      desc: "获取 TikTok 推荐流（For You Page）中的当前热门视频列表，支持一键导出 Excel 或批量下载视频。",
    },
    video: {
      title: "视频工具",
      desc: "批量查询视频详细元数据（支持粘贴多行链接或 ID），或查找某个视频的相关推荐视频。",
    },
    user: {
      title: "用户",
      desc: "输入用户名或主页链接，查询用户资料、发布的视频、公开点赞的视频或创建的合集列表。",
    },
    comment: {
      title: "评论",
      desc: "抓取指定视频的评论列表，或查看某条评论下的全部回复（点击评论行上的「查看回复」可快速带入）。",
    },
    hashtag: {
      title: "话题标签",
      desc: "按话题名称（如 funny 或 #funny）或话题链接查询话题统计信息及话题下的视频列表。",
    },
    sound: {
      title: "音频 / 音乐",
      desc: "输入音频 ID 或音乐页面链接，获取音频详细信息以及使用该音频拍摄的视频。",
    },
    playlist: {
      title: "播放合集",
      desc: "输入合集（Playlist / Mix）ID 或链接，查看合集详情或批量获取合集内的全部视频。",
    },
    search: {
      title: "搜索",
      desc: "按关键词搜索 TikTok 用户或视频。提示：若搜索返回空结果，请先点击右上角「一键获取凭证」。",
    },
  };

  function renderModulePanel() {
    const mod = state.currentModule;
    const panel = $("#module-panel");
    const settingsPanel = $("#settings-panel");

    if (mod === "settings") {
      panel.classList.add("hidden");
      $("#results-section").classList.add("hidden");
      settingsPanel.classList.remove("hidden");
      renderSettingsPanel();
      return;
    }

    settingsPanel.classList.add("hidden");
    panel.classList.remove("hidden");
    hideErrorBanner();

    const meta = MODULE_META[mod];
    let bodyHtml = "";

    if (mod === "trending") {
      bodyHtml = `
        <div class="form-grid">
          <div class="form-field">
            <label for="inp-trending-count">获取数量</label>
            <input id="inp-trending-count" type="number" min="1" max="200" value="20" />
            <span class="form-hint">建议一次获取 10～50 条</span>
          </div>
        </div>
        <div class="form-actions">
          <button class="btn btn-primary" id="btn-submit-query">开始获取热门视频</button>
        </div>
      `;
    } else if (mod === "video") {
      const mode = state.subModes.video;
      bodyHtml = `
        <div class="segmented" data-mod="video">
          <button class="seg-btn ${mode === "info" ? "active" : ""}" data-sub="info">批量视频详情</button>
          <button class="seg-btn ${mode === "related" ? "active" : ""}" data-sub="related">相关推荐视频</button>
        </div>
        ${
          mode === "info"
            ? `
          <div class="form-grid">
            <div class="form-field full">
              <label for="inp-video-batch">视频链接或视频 ID（每行一条）</label>
              <textarea id="inp-video-batch" placeholder="例如：\nhttps://www.tiktok.com/@davidteathercodes/video/7106686413101468970\n7106686413101468970"></textarea>
              <span class="form-hint">支持桌面网页链接、vm/vt 短链接或纯数字 ID，单次最多 50 条</span>
            </div>
          </div>
          <div class="form-actions">
            <button class="btn btn-primary" id="btn-submit-query">查询视频详情</button>
          </div>
        `
            : `
          <div class="form-grid">
            <div class="form-field">
              <label for="inp-video-single">视频链接或 ID</label>
              <input id="inp-video-single" type="text" placeholder="例如：7106686413101468970 或完整视频链接" />
            </div>
            <div class="form-field">
              <label for="inp-video-count">获取数量</label>
              <input id="inp-video-count" type="number" min="1" max="100" value="20" />
            </div>
          </div>
          <div class="form-actions">
            <button class="btn btn-primary" id="btn-submit-query">获取相关视频</button>
          </div>
        `
        }
      `;
    } else if (mod === "user") {
      const mode = state.subModes.user;
      bodyHtml = `
        <div class="segmented" data-mod="user">
          <button class="seg-btn ${mode === "info" ? "active" : ""}" data-sub="info">用户资料</button>
          <button class="seg-btn ${mode === "videos" ? "active" : ""}" data-sub="videos">发布视频</button>
          <button class="seg-btn ${mode === "liked" ? "active" : ""}" data-sub="liked">公开点赞视频</button>
          <button class="seg-btn ${mode === "playlists" ? "active" : ""}" data-sub="playlists">用户合集</button>
        </div>
        <div class="form-grid">
          <div class="form-field">
            <label for="inp-user-name">用户名或主页链接</label>
            <input id="inp-user-name" type="text" placeholder="例如：therock 或 @therock 或主页链接" />
          </div>
          ${
            mode !== "info"
              ? `
            <div class="form-field">
              <label for="inp-user-count">获取数量</label>
              <input id="inp-user-count" type="number" min="1" max="200" value="20" />
            </div>
            <div class="form-field">
              <label for="inp-user-cursor">起始偏移 (cursor)</label>
              <input id="inp-user-cursor" type="number" min="0" value="0" />
            </div>
          `
              : ""
          }
        </div>
        <div class="form-actions">
          <button class="btn btn-primary" id="btn-submit-query">开始查询</button>
        </div>
      `;
    } else if (mod === "comment") {
      const mode = state.subModes.comment;
      bodyHtml = `
        <div class="segmented" data-mod="comment">
          <button class="seg-btn ${mode === "list" ? "active" : ""}" data-sub="list">视频评论列表</button>
          <button class="seg-btn ${mode === "replies" ? "active" : ""}" data-sub="replies">评论回复列表</button>
        </div>
        ${
          mode === "list"
            ? `
          <div class="form-grid">
            <div class="form-field">
              <label for="inp-comment-video">视频链接或视频 ID</label>
              <input id="inp-comment-video" type="text" placeholder="例如：7248300636498890011 或完整视频链接" />
            </div>
            <div class="form-field">
              <label for="inp-comment-count">获取数量</label>
              <input id="inp-comment-count" type="number" min="1" max="200" value="30" />
            </div>
            <div class="form-field">
              <label for="inp-comment-cursor">起始偏移 (cursor)</label>
              <input id="inp-comment-cursor" type="number" min="0" value="0" />
            </div>
          </div>
          <div class="form-actions">
            <button class="btn btn-primary" id="btn-submit-query">获取视频评论</button>
          </div>
        `
            : `
          <div class="form-grid">
            <div class="form-field">
              <label for="inp-reply-video">视频 ID 或链接</label>
              <input id="inp-reply-video" type="text" placeholder="所属视频 ID" />
            </div>
            <div class="form-field">
              <label for="inp-reply-cid">评论 ID</label>
              <input id="inp-reply-cid" type="text" placeholder="要查看回复的评论 cid" />
            </div>
            <div class="form-field">
              <label for="inp-reply-count">获取数量</label>
              <input id="inp-reply-count" type="number" min="1" max="200" value="20" />
            </div>
          </div>
          <div class="form-actions">
            <button class="btn btn-primary" id="btn-submit-query">获取评论回复</button>
          </div>
        `
        }
      `;
    } else if (mod === "hashtag") {
      const mode = state.subModes.hashtag;
      bodyHtml = `
        <div class="segmented" data-mod="hashtag">
          <button class="seg-btn ${mode === "videos" ? "active" : ""}" data-sub="videos">话题下的视频</button>
          <button class="seg-btn ${mode === "info" ? "active" : ""}" data-sub="info">话题详情与统计</button>
        </div>
        <div class="form-grid">
          <div class="form-field">
            <label for="inp-hashtag-name">话题名称或链接</label>
            <input id="inp-hashtag-name" type="text" placeholder="例如：funny 或 #funny 或 /tag/funny 链接" />
          </div>
          ${
            mode === "videos"
              ? `
            <div class="form-field">
              <label for="inp-hashtag-count">获取数量</label>
              <input id="inp-hashtag-count" type="number" min="1" max="200" value="20" />
            </div>
            <div class="form-field">
              <label for="inp-hashtag-cursor">起始偏移 (cursor)</label>
              <input id="inp-hashtag-cursor" type="number" min="0" value="0" />
            </div>
          `
              : ""
          }
        </div>
        <div class="form-actions">
          <button class="btn btn-primary" id="btn-submit-query">开始查询</button>
        </div>
      `;
    } else if (mod === "sound") {
      const mode = state.subModes.sound;
      bodyHtml = `
        <div class="segmented" data-mod="sound">
          <button class="seg-btn ${mode === "videos" ? "active" : ""}" data-sub="videos">使用该音频的视频</button>
          <button class="seg-btn ${mode === "info" ? "active" : ""}" data-sub="info">音频详情信息</button>
        </div>
        <div class="form-grid">
          <div class="form-field">
            <label for="inp-sound-id">音频 ID 或音乐链接</label>
            <input id="inp-sound-id" type="text" placeholder="例如：7016547803243022337 或音乐页面链接" />
          </div>
          ${
            mode === "videos"
              ? `
            <div class="form-field">
              <label for="inp-sound-count">获取数量</label>
              <input id="inp-sound-count" type="number" min="1" max="200" value="20" />
            </div>
            <div class="form-field">
              <label for="inp-sound-cursor">起始偏移 (cursor)</label>
              <input id="inp-sound-cursor" type="number" min="0" value="0" />
            </div>
          `
              : ""
          }
        </div>
        <div class="form-actions">
          <button class="btn btn-primary" id="btn-submit-query">开始查询</button>
        </div>
      `;
    } else if (mod === "playlist") {
      const mode = state.subModes.playlist;
      bodyHtml = `
        <div class="segmented" data-mod="playlist">
          <button class="seg-btn ${mode === "videos" ? "active" : ""}" data-sub="videos">合集内的视频</button>
          <button class="seg-btn ${mode === "info" ? "active" : ""}" data-sub="info">合集详情信息</button>
        </div>
        <div class="form-grid">
          <div class="form-field">
            <label for="inp-playlist-id">合集 ID 或合集链接</label>
            <input id="inp-playlist-id" type="text" placeholder="例如：7426714779919797038 或合集链接" />
          </div>
          ${
            mode === "videos"
              ? `
            <div class="form-field">
              <label for="inp-playlist-count">获取数量</label>
              <input id="inp-playlist-count" type="number" min="1" max="200" value="20" />
            </div>
            <div class="form-field">
              <label for="inp-playlist-cursor">起始偏移 (cursor)</label>
              <input id="inp-playlist-cursor" type="number" min="0" value="0" />
            </div>
          `
              : ""
          }
        </div>
        <div class="form-actions">
          <button class="btn btn-primary" id="btn-submit-query">开始查询</button>
        </div>
      `;
    } else if (mod === "search") {
      const mode = state.subModes.search;
      bodyHtml = `
        <div class="segmented" data-mod="search">
          <button class="seg-btn ${mode === "users" ? "active" : ""}" data-sub="users">搜索用户</button>
          <button class="seg-btn ${mode === "videos" ? "active" : ""}" data-sub="videos">搜索视频</button>
        </div>
        <div class="form-grid">
          <div class="form-field">
            <label for="inp-search-kw">搜索关键词</label>
            <input id="inp-search-kw" type="text" placeholder="例如：funny cats 或博主昵称" />
          </div>
          <div class="form-field">
            <label for="inp-search-count">获取数量</label>
            <input id="inp-search-count" type="number" min="1" max="100" value="20" />
          </div>
          <div class="form-field">
            <label for="inp-search-cursor">起始偏移 (cursor)</label>
            <input id="inp-search-cursor" type="number" min="0" value="0" />
          </div>
        </div>
        <div class="form-actions">
          <button class="btn btn-primary" id="btn-submit-query">开始搜索</button>
        </div>
      `;
    }

    panel.innerHTML = `
      <div class="panel-header">
        <div>
          <h1 class="panel-title">${escapeHtml(meta.title)}</h1>
          <p class="panel-desc">${escapeHtml(meta.desc)}</p>
        </div>
      </div>
      ${bodyHtml}
    `;

    panel.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const sub = btn.dataset.sub;
        const m = btn.closest(".segmented").dataset.mod;
        state.subModes[m] = sub;
        renderModulePanel();
      });
    });

    const submitBtn = $("#btn-submit-query");
    if (submitBtn) {
      submitBtn.addEventListener("click", handleSubmitQuery);
    }
  }

  async function handleSubmitQuery() {
    if (state.loading) return;
    hideErrorBanner();

    const mod = state.currentModule;
    let endpoint = "";
    let payload = {};

    try {
      if (mod === "trending") {
        endpoint = "/api/modules/trending";
        payload = { count: Number($("#inp-trending-count").value || 20) };
      } else if (mod === "video") {
        if (state.subModes.video === "info") {
          const raw = $("#inp-video-batch").value || "";
          const inputs = raw
            .split(/\r?\n/)
            .map((s) => s.trim())
            .filter(Boolean);
          if (!inputs.length) throw new Error("请至少输入一条视频链接或 ID");
          endpoint = "/api/modules/video/info";
          payload = { inputs };
        } else {
          const video = ($("#inp-video-single").value || "").trim();
          if (!video) throw new Error("请输入视频链接或 ID");
          endpoint = "/api/modules/video/related";
          payload = { video, count: Number($("#inp-video-count").value || 20) };
        }
      } else if (mod === "user") {
        const username = ($("#inp-user-name").value || "").trim();
        if (!username) throw new Error("请输入用户名或主页链接");
        endpoint = "/api/modules/user";
        payload = {
          username,
          action: state.subModes.user,
          count: $("#inp-user-count") ? Number($("#inp-user-count").value || 20) : 20,
          cursor: $("#inp-user-cursor") ? Number($("#inp-user-cursor").value || 0) : 0,
        };
      } else if (mod === "comment") {
        if (state.subModes.comment === "list") {
          const video = ($("#inp-comment-video").value || "").trim();
          if (!video) throw new Error("请输入视频链接或 ID");
          endpoint = "/api/modules/comment/list";
          payload = {
            video,
            count: Number($("#inp-comment-count").value || 30),
            cursor: Number($("#inp-comment-cursor").value || 0),
          };
        } else {
          const video_id = ($("#inp-reply-video").value || "").trim();
          const comment_id = ($("#inp-reply-cid").value || "").trim();
          if (!video_id || !comment_id) throw new Error("请同时填写视频 ID 和评论 ID");
          endpoint = "/api/modules/comment/replies";
          payload = {
            video_id,
            comment_id,
            count: Number($("#inp-reply-count").value || 20),
          };
        }
      } else if (mod === "hashtag") {
        const name = ($("#inp-hashtag-name").value || "").trim();
        if (!name) throw new Error("请输入话题名称或链接");
        endpoint = "/api/modules/hashtag";
        payload = {
          name,
          action: state.subModes.hashtag,
          count: $("#inp-hashtag-count") ? Number($("#inp-hashtag-count").value || 20) : 20,
          cursor: $("#inp-hashtag-cursor") ? Number($("#inp-hashtag-cursor").value || 0) : 0,
        };
      } else if (mod === "sound") {
        const sound = ($("#inp-sound-id").value || "").trim();
        if (!sound) throw new Error("请输入音频 ID 或音乐链接");
        endpoint = "/api/modules/sound";
        payload = {
          sound,
          action: state.subModes.sound,
          count: $("#inp-sound-count") ? Number($("#inp-sound-count").value || 20) : 20,
          cursor: $("#inp-sound-cursor") ? Number($("#inp-sound-cursor").value || 0) : 0,
        };
      } else if (mod === "playlist") {
        const playlist = ($("#inp-playlist-id").value || "").trim();
        if (!playlist) throw new Error("请输入合集 ID 或合集链接");
        endpoint = "/api/modules/playlist";
        payload = {
          playlist,
          action: state.subModes.playlist,
          count: $("#inp-playlist-count") ? Number($("#inp-playlist-count").value || 20) : 20,
          cursor: $("#inp-playlist-cursor") ? Number($("#inp-playlist-cursor").value || 0) : 0,
        };
      } else if (mod === "search") {
        const keyword = ($("#inp-search-kw").value || "").trim();
        if (!keyword) throw new Error("请输入搜索关键词");
        endpoint = "/api/modules/search";
        payload = {
          keyword,
          target: state.subModes.search,
          count: Number($("#inp-search-count").value || 20),
          cursor: Number($("#inp-search-cursor").value || 0),
        };
      }
    } catch (err) {
      showToast(err.message, "warning");
      return;
    }

    const submitBtn = $("#btn-submit-query");
    const origText = submitBtn ? submitBtn.textContent : "开始查询";
    state.loading = true;
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.innerHTML = `<span class="spinner"></span> 正在采集中...`;
    }

    try {
      const result = await apiRequest(endpoint, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      state.currentResult = result;
      state.selectedIndices = new Set(
        (result.rows || []).map((_, idx) => idx)
      );
      renderResults(result);
      showToast(`查询完成：共获取 ${result.count} 条数据`, "success");
      refreshHealth();
    } catch (err) {
      showErrorBanner(err.message);
      showToast("查询失败，请查看提示说明", "error");
    } finally {
      state.loading = false;
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = origText;
      }
    }
  }

  // -------------------- 跨模块快捷跳转 --------------------

  function jumpToModule(mod, subMode, fillFn) {
    state.currentModule = mod;
    if (subMode) state.subModes[mod] = subMode;
    document.querySelectorAll(".nav-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.module === mod);
    });
    renderModulePanel();
    if (fillFn) fillFn();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  // -------------------- 结果渲染 --------------------

  function updateSelectionUI() {
    const res = state.currentResult;
    if (!res || res.data_type === "info") {
      $("#results-selected-info").textContent = "";
      return;
    }
    const total = (res.rows || []).length;
    const sel = state.selectedIndices.size;
    $("#results-selected-info").textContent = `已选 ${sel} / ${total} 条`;
  }

  function renderResults(res) {
    const section = $("#results-section");
    section.classList.remove("hidden");
    $("#results-title").textContent = res.title || "查询结果";
    $("#results-count").textContent = res.data_type === "info" ? "详情卡片" : `${(res.rows || []).length} 条`;

    const isVideoList = res.data_type === "videos";
    const isInfo = res.data_type === "info";
    $("#btn-select-all").classList.toggle("hidden", isInfo);
    $("#btn-invert-select").classList.toggle("hidden", isInfo);
    $("#btn-download-videos").classList.toggle("hidden", !isVideoList);

    const partialBox = $("#partial-errors");
    const errs = (res.meta && res.meta.errors) || [];
    if (errs.length) {
      partialBox.textContent = `部分条目查询失败：\n${errs.join("\n")}`;
      partialBox.classList.remove("hidden");
    } else {
      partialBox.classList.add("hidden");
    }

    const container = $("#results-content");
    if (isInfo) {
      container.innerHTML = renderInfoCard(res);
      bindInfoCardActions(container, res);
    } else {
      const rows = res.rows || [];
      if (!rows.length) {
        container.innerHTML = `<div class="empty-state">暂未返回数据，可尝试调整关键词、偏移量或重新获取凭证。</div>`;
      } else if (res.data_type === "videos") {
        container.innerHTML = renderVideoTable(rows);
      } else if (res.data_type === "users") {
        container.innerHTML = renderUserTable(rows);
      } else if (res.data_type === "comments") {
        container.innerHTML = renderCommentTable(rows);
      } else if (res.data_type === "playlists") {
        container.innerHTML = renderPlaylistTable(rows);
      }
      bindTableActions(container, res);
    }
    updateSelectionUI();
  }

  function renderInfoCard(res) {
    const info = res.info || {};
    const labels = res.info_labels || {};
    const imgUrl = info.avatar_url || info.cover_url || "";
    const title = info.nickname || info.name || info.title || res.title;
    const subtitle =
      info.username ? `@${info.username}` : info.author ? `作者：${info.author}` : info.id ? `ID：${info.id}` : "";
    const isSquare = res.module !== "user";

    const metricPairs = [];
    if (info.follower_count !== undefined) metricPairs.push(["粉丝数", info.follower_count]);
    if (info.following_count !== undefined) metricPairs.push(["关注数", info.following_count]);
    if (info.heart_count !== undefined) metricPairs.push(["获赞总数", info.heart_count]);
    if (info.video_count !== undefined) metricPairs.push(["视频数", info.video_count]);
    if (info.view_count !== undefined) metricPairs.push(["总播放量", info.view_count]);
    if (info.duration !== undefined) metricPairs.push(["时长(秒)", info.duration]);

    const kvRows = Object.entries(info)
      .filter(([k]) => k !== "avatar_url" && k !== "cover_url")
      .map(([k, v]) => {
        const label = labels[k] || k;
        let valHtml = escapeHtml(v === true ? "是" : v === false ? "否" : v || "-");
        if (typeof v === "string" && (v.startsWith("http://") || v.startsWith("https://"))) {
          valHtml = `<a class="cell-link" href="${escapeHtml(v)}" target="_blank" rel="noopener">${escapeHtml(v)}</a>`;
        }
        return `<tr><th>${escapeHtml(label)}</th><td>${valHtml}</td></tr>`;
      })
      .join("");

    let quickBtn = "";
    if (res.module === "user" && info.username) {
      quickBtn = `<button class="btn btn-outline btn-sm" id="info-quick-videos">查看 TA 的视频</button>`;
    } else if (res.module === "hashtag" && info.name) {
      quickBtn = `<button class="btn btn-outline btn-sm" id="info-quick-videos">查看该话题视频</button>`;
    } else if (res.module === "sound" && info.id) {
      quickBtn = `<button class="btn btn-outline btn-sm" id="info-quick-videos">查看使用该音频的视频</button>`;
    } else if (res.module === "playlist" && info.playlist_id) {
      quickBtn = `<button class="btn btn-outline btn-sm" id="info-quick-videos">查看合集视频</button>`;
    }

    return `
      <div class="info-card">
        <div class="info-card-top">
          ${imgUrl ? `<img class="info-avatar ${isSquare ? "square" : ""}" src="${escapeHtml(imgUrl)}" alt="" />` : ""}
          <div style="flex:1">
            <h3 class="info-title">${escapeHtml(title)}</h3>
            <div class="info-subtitle">${escapeHtml(subtitle)}</div>
            ${info.signature || info.desc ? `<div style="margin-top:6px;font-size:13px;color:#334155">${escapeHtml(info.signature || info.desc)}</div>` : ""}
          </div>
          ${quickBtn}
        </div>
        ${
          metricPairs.length
            ? `<div class="metrics-grid">
                ${metricPairs
                  .map(
                    ([label, val]) => `
                  <div class="metric-box">
                    <div class="metric-label">${escapeHtml(label)}</div>
                    <div class="metric-value" title="${escapeHtml(val)}">${formatNumber(val)}</div>
                  </div>`
                  )
                  .join("")}
              </div>`
            : ""
        }
        <table class="info-kv-table"><tbody>${kvRows}</tbody></table>
      </div>
    `;
  }

  function bindInfoCardActions(container, res) {
    const btn = container.querySelector("#info-quick-videos");
    if (!btn) return;
    const info = res.info || {};
    btn.addEventListener("click", () => {
      if (res.module === "user") {
        jumpToModule("user", "videos", () => {
          $("#inp-user-name").value = info.username;
        });
      } else if (res.module === "hashtag") {
        jumpToModule("hashtag", "videos", () => {
          $("#inp-hashtag-name").value = info.name;
        });
      } else if (res.module === "sound") {
        jumpToModule("sound", "videos", () => {
          $("#inp-sound-id").value = info.id;
        });
      } else if (res.module === "playlist") {
        jumpToModule("playlist", "videos", () => {
          $("#inp-playlist-id").value = info.playlist_id;
        });
      }
    });
  }

  function renderVideoTable(rows) {
    return `
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th style="width:36px"><input type="checkbox" class="chk-all" checked /></th>
              <th>作者</th>
              <th>视频文案</th>
              <th>播放</th>
              <th>点赞</th>
              <th>评论</th>
              <th>分享</th>
              <th>时长</th>
              <th>发布时间</th>
              <th>快捷操作</th>
            </tr>
          </thead>
          <tbody>
            ${rows
              .map((r, i) => `
              <tr>
                <td><input type="checkbox" class="row-chk" data-idx="${i}" ${state.selectedIndices.has(i) ? "checked" : ""} /></td>
                <td>
                  ${
                    r.author_username
                      ? `<a class="cell-link" href="https://www.tiktok.com/@${escapeHtml(r.author_username)}" target="_blank" rel="noopener">@${escapeHtml(r.author_username)}</a>`
                      : "-"
                  }
                </td>
                <td><div class="cell-desc" title="${escapeHtml(r.desc)}">${escapeHtml(r.desc || "（无文案）")}</div></td>
                <td title="${escapeHtml(r.play_count)}">${formatNumber(r.play_count)}</td>
                <td title="${escapeHtml(r.digg_count)}">${formatNumber(r.digg_count)}</td>
                <td title="${escapeHtml(r.comment_count)}">${formatNumber(r.comment_count)}</td>
                <td title="${escapeHtml(r.share_count)}">${formatNumber(r.share_count)}</td>
                <td>${r.duration ? `${escapeHtml(r.duration)}s` : "-"}</td>
                <td style="white-space:nowrap">${escapeHtml(r.create_time || "-")}</td>
                <td>
                  <div class="row-actions">
                    ${r.url ? `<a class="btn btn-outline btn-xs" href="${escapeHtml(r.url)}" target="_blank" rel="noopener">原页</a>` : ""}
                    <button class="btn btn-outline btn-xs act-comments" data-vid="${escapeHtml(r.id)}">评论</button>
                    <button class="btn btn-outline btn-xs act-related" data-vid="${escapeHtml(r.id)}">相关</button>
                  </div>
                </td>
              </tr>`)
              .join("")}
          </tbody>
        </table>
      </div>
    `;
  }

  function renderUserTable(rows) {
    return `
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th style="width:36px"><input type="checkbox" class="chk-all" checked /></th>
              <th>用户名</th>
              <th>用户 ID</th>
              <th>secUid</th>
              <th>快捷操作</th>
            </tr>
          </thead>
          <tbody>
            ${rows
              .map((r, i) => `
              <tr>
                <td><input type="checkbox" class="row-chk" data-idx="${i}" ${state.selectedIndices.has(i) ? "checked" : ""} /></td>
                <td>
                  <a class="cell-link" href="${escapeHtml(r.profile_url)}" target="_blank" rel="noopener">@${escapeHtml(r.username)}</a>
                </td>
                <td>${escapeHtml(r.user_id)}</td>
                <td class="muted small" style="max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${escapeHtml(r.sec_uid)}">${escapeHtml(r.sec_uid)}</td>
                <td>
                  <div class="row-actions">
                    <button class="btn btn-outline btn-xs act-user-info" data-user="${escapeHtml(r.username)}">查看资料</button>
                    <button class="btn btn-outline btn-xs act-user-videos" data-user="${escapeHtml(r.username)}">TA的视频</button>
                    <button class="btn btn-outline btn-xs act-user-playlists" data-user="${escapeHtml(r.username)}">合集</button>
                  </div>
                </td>
              </tr>`)
              .join("")}
          </tbody>
        </table>
      </div>
    `;
  }

  function renderCommentTable(rows) {
    return `
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th style="width:36px"><input type="checkbox" class="chk-all" checked /></th>
              <th>评论者</th>
              <th>评论内容</th>
              <th>点赞</th>
              <th>回复数</th>
              <th>时间</th>
              <th>快捷操作</th>
            </tr>
          </thead>
          <tbody>
            ${rows
              .map((r, i) => `
              <tr>
                <td><input type="checkbox" class="row-chk" data-idx="${i}" ${state.selectedIndices.has(i) ? "checked" : ""} /></td>
                <td>${escapeHtml(r.author_nickname || r.author_username)}<div class="muted small">@${escapeHtml(r.author_username)}</div></td>
                <td><div class="cell-desc" title="${escapeHtml(r.text)}">${escapeHtml(r.text)}</div></td>
                <td title="${escapeHtml(r.likes_count)}">${formatNumber(r.likes_count)}</td>
                <td>${formatNumber(r.reply_count)}</td>
                <td style="white-space:nowrap">${escapeHtml(r.create_time || "-")}</td>
                <td>
                  <div class="row-actions">
                    <button class="btn btn-outline btn-xs act-replies" data-vid="${escapeHtml(r.video_id)}" data-cid="${escapeHtml(r.comment_id)}">查看回复</button>
                  </div>
                </td>
              </tr>`)
              .join("")}
          </tbody>
        </table>
      </div>
    `;
  }

  function renderPlaylistTable(rows) {
    return `
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th style="width:36px"><input type="checkbox" class="chk-all" checked /></th>
              <th>合集名称</th>
              <th>合集 ID</th>
              <th>视频数</th>
              <th>创建者</th>
              <th>快捷操作</th>
            </tr>
          </thead>
          <tbody>
            ${rows
              .map((r, i) => `
              <tr>
                <td><input type="checkbox" class="row-chk" data-idx="${i}" ${state.selectedIndices.has(i) ? "checked" : ""} /></td>
                <td>${escapeHtml(r.name)}</td>
                <td>${escapeHtml(r.playlist_id)}</td>
                <td>${escapeHtml(r.video_count)}</td>
                <td>${r.creator_username ? `@${escapeHtml(r.creator_username)}` : "-"}</td>
                <td>
                  <div class="row-actions">
                    <button class="btn btn-outline btn-xs act-playlist-videos" data-pid="${escapeHtml(r.playlist_id)}">查看合集视频</button>
                  </div>
                </td>
              </tr>`)
              .join("")}
          </tbody>
        </table>
      </div>
    `;
  }

  function bindTableActions(container, res) {
    const chkAll = container.querySelector(".chk-all");
    const rowChks = container.querySelectorAll(".row-chk");

    if (chkAll) {
      chkAll.checked = state.selectedIndices.size === (res.rows || []).length && (res.rows || []).length > 0;
      chkAll.addEventListener("change", () => {
        if (chkAll.checked) {
          state.selectedIndices = new Set((res.rows || []).map((_, i) => i));
        } else {
          state.selectedIndices.clear();
        }
        rowChks.forEach((c) => (c.checked = chkAll.checked));
        updateSelectionUI();
      });
    }

    rowChks.forEach((c) => {
      c.addEventListener("change", () => {
        const idx = Number(c.dataset.idx);
        if (c.checked) state.selectedIndices.add(idx);
        else state.selectedIndices.delete(idx);
        if (chkAll) chkAll.checked = state.selectedIndices.size === (res.rows || []).length;
        updateSelectionUI();
      });
    });

    container.querySelectorAll(".act-comments").forEach((b) =>
      b.addEventListener("click", () => {
        jumpToModule("comment", "list", () => {
          $("#inp-comment-video").value = b.dataset.vid;
        });
      })
    );
    container.querySelectorAll(".act-related").forEach((b) =>
      b.addEventListener("click", () => {
        jumpToModule("video", "related", () => {
          $("#inp-video-single").value = b.dataset.vid;
        });
      })
    );
    container.querySelectorAll(".act-user-info").forEach((b) =>
      b.addEventListener("click", () => {
        jumpToModule("user", "info", () => {
          $("#inp-user-name").value = b.dataset.user;
        });
      })
    );
    container.querySelectorAll(".act-user-videos").forEach((b) =>
      b.addEventListener("click", () => {
        jumpToModule("user", "videos", () => {
          $("#inp-user-name").value = b.dataset.user;
        });
      })
    );
    container.querySelectorAll(".act-user-playlists").forEach((b) =>
      b.addEventListener("click", () => {
        jumpToModule("user", "playlists", () => {
          $("#inp-user-name").value = b.dataset.user;
        });
      })
    );
    container.querySelectorAll(".act-replies").forEach((b) =>
      b.addEventListener("click", () => {
        jumpToModule("comment", "replies", () => {
          $("#inp-reply-video").value = b.dataset.vid;
          $("#inp-reply-cid").value = b.dataset.cid;
        });
      })
    );
    container.querySelectorAll(".act-playlist-videos").forEach((b) =>
      b.addEventListener("click", () => {
        jumpToModule("playlist", "videos", () => {
          $("#inp-playlist-id").value = b.dataset.pid;
        });
      })
    );
  }

  // -------------------- 导出 Excel & 下载 MP4 --------------------

  async function handleExportExcel(saveToDisk = false) {
    if (!state.currentResult) return;
    const indices =
      state.currentResult.data_type === "info" ? null : Array.from(state.selectedIndices).sort((a, b) => a - b);
    if (indices !== null && indices.length === 0) {
      showToast("请至少勾选一条要导出的数据", "warning");
      return;
    }

    try {
      if (saveToDisk) {
        const res = await apiRequest("/api/export/excel", {
          method: "POST",
          body: JSON.stringify({
            result_id: state.currentResult.result_id,
            selected_indices: indices,
            save_to_disk: true,
          }),
        });
        showToast(`Excel 已保存：${res.filename}`, "success", 4500);
        return;
      }

      const resp = await fetch("/api/export/excel", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          result_id: state.currentResult.result_id,
          selected_indices: indices,
          save_to_disk: false,
        }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.detail || "导出 Excel 失败");
      }
      const blob = await resp.blob();
      const cd = resp.headers.get("content-disposition") || "";
      let filename = "TikTok_export.xlsx";
      const utfMatch = cd.match(/filename\*=UTF-8''([^;]+)/i);
      if (utfMatch) filename = decodeURIComponent(utfMatch[1]);

      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      showToast(`正在下载 ${filename}`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleBatchDownload() {
    if (!state.currentResult || state.currentResult.data_type !== "videos") return;
    const indices = Array.from(state.selectedIndices).sort((a, b) => a - b);
    if (!indices.length) {
      showToast("请先勾选至少一条视频", "warning");
      return;
    }

    try {
      const task = await apiRequest("/api/download/videos", {
        method: "POST",
        body: JSON.stringify({
          result_id: state.currentResult.result_id,
          selected_indices: indices,
        }),
      });
      startTaskPolling(task);
      showToast(`已启动批量下载任务（共 ${task.total} 条）`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function startTaskPolling(task) {
    state.activeTaskId = task.task_id;
    $("#task-dock").classList.remove("hidden");
    renderTaskState(task);
    if (state.taskPollTimer) clearInterval(state.taskPollTimer);
    state.taskPollTimer = setInterval(async () => {
      try {
        const latest = await apiRequest(`/api/tasks/${state.activeTaskId}`);
        renderTaskState(latest);
        if (latest.status !== "running") {
          clearInterval(state.taskPollTimer);
          state.taskPollTimer = null;
        }
      } catch (_) {
        clearInterval(state.taskPollTimer);
        state.taskPollTimer = null;
      }
    }, 1000);
  }

  function renderTaskState(task) {
    const pct = task.total > 0 ? Math.round((task.completed / task.total) * 100) : 0;
    $("#task-progress-fill").style.width = `${task.status === "completed" ? 100 : pct}%`;
    $("#task-dock-title").textContent =
      task.status === "completed"
        ? "批量下载已完成"
        : task.status === "failed"
        ? "批量下载失败"
        : "正在批量下载视频 (.mp4)...";
    $("#task-current-item").textContent = task.current_item || "";
    $("#task-counts").textContent = `${task.completed || 0} / ${task.total || 0}（成功 ${task.succeeded || 0} / 失败 ${task.failed || 0}）`;
    const logsEl = $("#task-logs");
    logsEl.textContent = (task.logs || []).slice(-12).join("\n");
    logsEl.scrollTop = logsEl.scrollHeight;
  }

  async function openFolder(path = null) {
    try {
      await apiRequest("/api/system/open-folder", {
        method: "POST",
        body: JSON.stringify({ path }),
      });
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // -------------------- 系统设置页 --------------------

  async function renderSettingsPanel() {
    const panel = $("#settings-panel");
    const [settings, browser] = await Promise.all([
      loadSettings(),
      apiRequest("/api/browser/status"),
    ]);

    const foundList = (browser.found || [])
      .map((b) => `<li><strong>${escapeHtml(b.label)}</strong>：<span class="muted small">${escapeHtml(b.path)}</span></li>`)
      .join("");

    panel.innerHTML = `
      <div class="panel-header">
        <div>
          <h1 class="panel-title">系统设置</h1>
          <p class="panel-desc">配置浏览器环境、TikTok 凭证 (msToken)、网络代理与文件保存目录。修改保存后自动生效。</p>
        </div>
      </div>

      <div class="settings-section">
        <h3>1. 浏览器环境（自动检测本机 Chrome / Edge，免下载大内核）</h3>
        <p class="small" style="margin:0 0 8px">
          当前状态：${
            browser.ready
              ? `<strong style="color:#15803d">已就绪（${escapeHtml(browser.recommended_label)}）</strong>`
              : `<strong style="color:#dc2626">未检测到可用浏览器</strong>`
          }
        </p>
        ${foundList ? `<ul class="small" style="margin:0 0 10px;padding-left:18px">${foundList}</ul>` : ""}
        <div class="form-grid">
          <div class="form-field">
            <label for="set-browser">浏览器类型</label>
            <select id="set-browser">
              <option value="chromium" ${settings.browser === "chromium" ? "selected" : ""}>Chromium / Chrome（推荐）</option>
              <option value="webkit" ${settings.browser === "webkit" ? "selected" : ""}>WebKit（需已安装内核）</option>
              <option value="firefox" ${settings.browser === "firefox" ? "selected" : ""}>Firefox（需已安装内核）</option>
            </select>
          </div>
          <div class="form-field">
            <label for="set-browser-path">自定义浏览器路径（留空则自动检测）</label>
            <input id="set-browser-path" type="text" value="${escapeHtml(settings.browser_executable_path)}" placeholder="留空自动使用系统 Chrome / Edge" />
          </div>
        </div>
        <div class="form-actions" style="margin-top:10px">
          <button class="btn btn-outline btn-sm" id="btn-install-chromium">安装 Playwright 内置 Chromium</button>
          <span class="form-hint">若朋友电脑上没装 Chrome，可点击此处一键安装。</span>
        </div>
        <div class="console-box hidden" id="install-console"></div>
      </div>

      <div class="settings-section">
        <h3>2. TikTok 凭证 (msToken)</h3>
        <div class="form-grid">
          <div class="form-field full">
            <label for="set-ms-token">msToken</label>
            <input id="set-ms-token" type="text" value="${escapeHtml(settings.ms_token)}" placeholder="推荐使用下方「一键获取凭证」自动填入" />
          </div>
        </div>
        <div class="form-actions" style="margin-top:10px">
          <button class="btn btn-accent btn-sm" id="btn-settings-capture">打开浏览器获取完整凭证</button>
          <button class="btn btn-outline btn-sm" id="btn-clear-cookies">清除本地缓存凭证</button>
        </div>
      </div>

      <div class="settings-section">
        <h3>3. 代理设置（解决网络限制或风控拦截）</h3>
        <label class="switch-row" style="margin-bottom:10px">
          <input type="checkbox" id="set-proxy-enabled" ${settings.proxy_enabled ? "checked" : ""} />
          <span>启用代理服务器</span>
        </label>
        <div class="form-grid">
          <div class="form-field">
            <label for="set-proxy-url">代理地址 (HTTP / SOCKS5)</label>
            <input id="set-proxy-url" type="text" value="${escapeHtml(settings.proxy_url)}" placeholder="例如：http://127.0.0.1:7890" />
          </div>
          <div class="form-field">
            <label for="set-proxy-user">用户名（可选）</label>
            <input id="set-proxy-user" type="text" value="${escapeHtml(settings.proxy_username)}" />
          </div>
          <div class="form-field">
            <label for="set-proxy-pass">密码（可选）</label>
            <input id="set-proxy-pass" type="password" value="${escapeHtml(settings.proxy_password)}" />
          </div>
        </div>
      </div>

      <div class="settings-section">
        <h3>4. 采集行为与保存目录</h3>
        <div class="form-grid">
          <div class="form-field">
            <label for="set-download-dir">默认下载与 Excel 保存目录</label>
            <input id="set-download-dir" type="text" value="${escapeHtml(settings.download_dir)}" />
          </div>
          <div class="form-field">
            <label for="set-sleep-after">建连等待秒数 (sleep_after)</label>
            <input id="set-sleep-after" type="number" min="0" max="30" value="${escapeHtml(settings.sleep_after)}" />
          </div>
        </div>
        <div style="margin-top:12px">
          <label class="switch-row">
            <input type="checkbox" id="set-headless" ${settings.headless ? "checked" : ""} />
            <span>后台无头模式运行浏览器（建议保持关闭：关闭无头模式可大幅减少 TikTok 403/空响应拦截）</span>
          </label>
        </div>
      </div>

      <div class="form-actions">
        <button class="btn btn-primary" id="btn-save-settings">保存设置</button>
        <button class="btn btn-outline" id="btn-settings-open-dir">打开下载目录</button>
        <button class="btn btn-outline" id="btn-test-session">测试连接 TikTok</button>
      </div>
    `;

    $("#btn-save-settings").addEventListener("click", saveSettingsFromForm);
    $("#btn-settings-open-dir").addEventListener("click", () => openFolder($("#set-download-dir").value));
    $("#btn-settings-capture").addEventListener("click", openCaptureModal);
    $("#btn-clear-cookies").addEventListener("click", async () => {
      if (!confirm("确定要清除本地保存的 msToken 和完整 Cookie/登录态吗？")) return;
      try {
        await apiRequest("/api/session/clear-cookies", { method: "POST" });
        showToast("已清除本地缓存凭证", "success");
        refreshHealth();
        renderSettingsPanel();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
    $("#btn-install-chromium").addEventListener("click", startInstallChromium);
    $("#btn-test-session").addEventListener("click", async () => {
      const btn = $("#btn-test-session");
      btn.disabled = true;
      btn.textContent = "正在连接测试...";
      try {
        await apiRequest("/api/session/connect", { method: "POST" });
        showToast("TikTok 会话连接成功！", "success");
        refreshHealth();
      } catch (err) {
        showToast(err.message, "error", 5000);
      } finally {
        btn.disabled = false;
        btn.textContent = "测试连接 TikTok";
      }
    });
  }

  async function saveSettingsFromForm() {
    const payload = {
      browser: $("#set-browser").value,
      browser_executable_path: $("#set-browser-path").value.trim(),
      ms_token: $("#set-ms-token").value.trim(),
      proxy_enabled: $("#set-proxy-enabled").checked,
      proxy_url: $("#set-proxy-url").value.trim(),
      proxy_username: $("#set-proxy-user").value.trim(),
      proxy_password: $("#set-proxy-pass").value,
      download_dir: $("#set-download-dir").value.trim(),
      sleep_after: Number($("#set-sleep-after").value || 2),
      headless: $("#set-headless").checked,
    };
    try {
      const res = await apiRequest("/api/settings", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      state.settings = res.settings;
      showToast("设置已保存", "success");
      refreshHealth();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function startInstallChromium() {
    const consoleBox = $("#install-console");
    consoleBox.classList.remove("hidden");
    consoleBox.textContent = "正在启动安装器...\n";
    const btn = $("#btn-install-chromium");
    btn.disabled = true;
    try {
      const task = await apiRequest("/api/browser/install", { method: "POST" });
      if (state.installPollTimer) clearInterval(state.installPollTimer);
      state.installPollTimer = setInterval(async () => {
        try {
          const latest = await apiRequest(`/api/tasks/${task.task_id}`);
          consoleBox.textContent = (latest.logs || []).join("\n");
          consoleBox.scrollTop = consoleBox.scrollHeight;
          if (latest.status !== "running") {
            clearInterval(state.installPollTimer);
            btn.disabled = false;
            showToast(
              latest.status === "completed" ? "Playwright Chromium 安装完成！" : latest.current_item,
              latest.status === "completed" ? "success" : "error"
            );
            refreshHealth();
          }
        } catch (_) {
          clearInterval(state.installPollTimer);
          btn.disabled = false;
        }
      }, 1000);
    } catch (err) {
      consoleBox.textContent += err.message;
      btn.disabled = false;
    }
  }

  // -------------------- 一键获取凭证向导 --------------------

  function openCaptureModal() {
    $("#capture-modal").classList.remove("hidden");
    $("#capture-status-text").textContent = "点击下方「打开浏览器获取」开始。";
    $("#capture-token-preview").textContent = "";
    $("#btn-capture-start").classList.remove("hidden");
    $("#btn-capture-finish").classList.add("hidden");
  }

  function closeCaptureModal() {
    $("#capture-modal").classList.add("hidden");
    if (state.capturePollTimer) {
      clearInterval(state.capturePollTimer);
      state.capturePollTimer = null;
    }
  }

  async function startCapture() {
    $("#btn-capture-start").disabled = true;
    $("#capture-status-text").textContent = "正在打开浏览器，请稍候...";
    try {
      const st = await apiRequest("/api/token/capture/start", { method: "POST" });
      $("#capture-status-text").textContent = st.message || "浏览器已打开，正在监听...";
      $("#btn-capture-start").classList.add("hidden");
      $("#btn-capture-finish").classList.remove("hidden");

      if (state.capturePollTimer) clearInterval(state.capturePollTimer);
      state.capturePollTimer = setInterval(async () => {
        try {
          const latest = await apiRequest("/api/token/capture/status");
          $("#capture-status-text").textContent = latest.message || "";
          if (latest.token_preview) {
            $("#capture-token-preview").textContent = `已捕获：${latest.token_preview}`;
          }
          if (!latest.active) {
            clearInterval(state.capturePollTimer);
            state.capturePollTimer = null;
            if (latest.status === "captured") {
              showToast("msToken 获取成功并已自动保存！", "success");
              refreshHealth();
              if (state.currentModule === "settings") renderSettingsPanel();
            }
            $("#btn-capture-finish").classList.add("hidden");
            $("#btn-capture-start").classList.remove("hidden");
            $("#btn-capture-start").disabled = false;
          }
        } catch (_) {}
      }, 1500);
    } catch (err) {
      $("#capture-status-text").textContent = err.message;
      $("#btn-capture-start").disabled = false;
    }
  }

  async function finishCapture() {
    const res = await apiRequest("/api/token/capture/finish", { method: "POST" });
    $("#capture-status-text").textContent = res.message || "";
    if (res.token_preview) {
      $("#capture-token-preview").textContent = `已捕获：${res.token_preview}`;
    }
    if (state.capturePollTimer) {
      clearInterval(state.capturePollTimer);
      state.capturePollTimer = null;
    }
    $("#btn-capture-finish").classList.add("hidden");
    $("#btn-capture-start").classList.remove("hidden");
    $("#btn-capture-start").disabled = false;
    if (res.status === "captured") {
      showToast("msToken 提取成功！", "success");
      refreshHealth();
      if (state.currentModule === "settings") renderSettingsPanel();
    }
  }

  async function cancelCapture() {
    await apiRequest("/api/token/capture/cancel", { method: "POST" }).catch(() => {});
    closeCaptureModal();
  }

  // -------------------- 事件绑定与初始化 --------------------

  function bindGlobalEvents() {
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mod = btn.dataset.module;
        state.currentModule = mod;
        document.querySelectorAll(".nav-item").forEach((el) =>
          el.classList.toggle("active", el === btn)
        );
        renderModulePanel();
      });
    });

    $("#browser-badge").addEventListener("click", () => jumpToModule("settings"));
    $("#token-badge").addEventListener("click", openCaptureModal);
    $("#btn-open-capture").addEventListener("click", openCaptureModal);
    $("#err-btn-capture").addEventListener("click", openCaptureModal);
    $("#err-btn-settings").addEventListener("click", () => jumpToModule("settings"));
    $("#err-btn-close").addEventListener("click", hideErrorBanner);

    $("#btn-select-all").addEventListener("click", () => {
      if (!state.currentResult || state.currentResult.data_type === "info") return;
      state.selectedIndices = new Set((state.currentResult.rows || []).map((_, i) => i));
      renderResults(state.currentResult);
    });
    $("#btn-invert-select").addEventListener("click", () => {
      if (!state.currentResult || state.currentResult.data_type === "info") return;
      const next = new Set();
      (state.currentResult.rows || []).forEach((_, i) => {
        if (!state.selectedIndices.has(i)) next.add(i);
      });
      state.selectedIndices = next;
      renderResults(state.currentResult);
    });

    $("#btn-export-excel").addEventListener("click", () => handleExportExcel(false));
    $("#btn-save-excel").addEventListener("click", () => handleExportExcel(true));
    $("#btn-download-videos").addEventListener("click", handleBatchDownload);
    $("#btn-open-folder").addEventListener("click", () => openFolder());
    $("#task-open-folder").addEventListener("click", () => openFolder());
    $("#task-close-dock").addEventListener("click", () => $("#task-dock").classList.add("hidden"));

    $("#capture-modal-close").addEventListener("click", cancelCapture);
    $("#btn-capture-start").addEventListener("click", startCapture);
    $("#btn-capture-finish").addEventListener("click", finishCapture);
    $("#btn-capture-cancel").addEventListener("click", cancelCapture);

    $("#btn-shutdown").addEventListener("click", async () => {
      if (!confirm("确定要安全退出 TikTok 数据工具箱并关闭后台服务吗？")) return;
      try {
        await apiRequest("/api/shutdown", { method: "POST" });
        document.body.innerHTML = `
          <div style="display:grid;place-items:center;height:100vh;font-family:sans-serif;text-align:center;color:#334155">
            <div>
              <h2>TikTok 数据工具箱已安全退出</h2>
              <p>你可以直接关闭此浏览器标签页了。</p>
            </div>
          </div>`;
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  async function init() {
    bindGlobalEvents();
    renderModulePanel();
    await refreshHealth();
    setInterval(refreshHealth, 15000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
