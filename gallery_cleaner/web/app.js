/* 갤러리 정리 — 브라우저 화면 */
(() => {
  "use strict";

  const TOKEN = window.GC_TOKEN;
  const app = document.getElementById("app");
  const PAGE = 120;

  const S = {
    status: null,
    options: null,
    view: "",          // welcome | scanning | main
    tab: "bad",
    bad: { reason: "", items: [], total: 0, reasons: {} },
    sim: { filter: "todo", groups: [], total: 0 },
    cls: { cat: "", items: [], total: 0, selected: new Set(), cats: [] },
    fin: { items: [], total: 0, bytes: 0, cats: [], deleteResult: null, classifyResult: null },
    pollTimer: null,
  };

  // ---------- 도우미 ----------
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const el = (html) => { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstElementChild; };
  const thumb = (id) => `/thumb/${id}.jpg?t=${encodeURIComponent(TOKEN)}`;
  const full = (id) => `/full/${id}.jpg?t=${encodeURIComponent(TOKEN)}`;
  const num = (n) => Number(n || 0).toLocaleString("ko-KR");

  function bytes(n) {
    n = Number(n || 0);
    if (n >= 1 << 30) return (n / (1 << 30)).toFixed(1) + "GB";
    if (n >= 1 << 20) return (n / (1 << 20)).toFixed(n >= 100 * (1 << 20) ? 0 : 1) + "MB";
    if (n >= 1024) return Math.round(n / 1024) + "KB";
    return n + "B";
  }
  function when(ts, withSeconds) {
    if (!ts) return "날짜 정보 없음";
    const d = new Date(ts * 1000);
    const opts = { year: "numeric", month: "long", day: "numeric", hour: "numeric", minute: "2-digit" };
    if (withSeconds) opts.second = "2-digit";
    return d.toLocaleString("ko-KR", opts);
  }
  function clock(ts) {
    if (!ts) return "";
    return new Date(ts * 1000).toLocaleTimeString("ko-KR", { hour: "numeric", minute: "2-digit", second: "2-digit" });
  }
  function duration(sec) {
    if (sec == null) return "";
    if (sec < 60) return `약 ${Math.max(1, Math.round(sec))}초 남음`;
    if (sec < 3600) return `약 ${Math.round(sec / 60)}분 남음`;
    return `약 ${Math.floor(sec / 3600)}시간 ${Math.round((sec % 3600) / 60)}분 남음`;
  }

  async function api(path, body) {
    const opts = { headers: { "X-Token": TOKEN } };
    if (body !== undefined) {
      opts.method = "POST";
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetch("/api/" + path, opts);
    } catch (e) {
      throw new Error("프로그램과 연결이 끊겼습니다. 터미널에서 프로그램이 실행 중인지 확인해 주세요.");
    }
    let data = {};
    try { data = await res.json(); } catch (e) { /* 빈 응답 */ }
    if (!res.ok) throw new Error(data.error || `오류 (${res.status})`);
    return data;
  }

  let toastTimer = null;
  function toast(message, isError) {
    const t = document.getElementById("toast");
    t.textContent = message;
    t.className = "toast" + (isError ? " error" : "");
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, isError ? 6000 : 2600);
  }
  const fail = (e) => toast(e.message || String(e), true);

  function dialog({ title, html, confirm, danger, cancel }) {
    return new Promise((resolve) => {
      const wrap = document.getElementById("modal");
      wrap.innerHTML = "";
      const box = el(`<div class="modal" role="dialog" aria-modal="true">
        <h2>${esc(title)}</h2><div class="body">${html || ""}</div>
        <div class="actions">
          ${cancel === false ? "" : `<button class="btn" data-x="no">${esc(cancel || "취소")}</button>`}
          <button class="btn ${danger ? "danger" : "primary"}" data-x="yes">${esc(confirm || "확인")}</button>
        </div></div>`);
      wrap.appendChild(box);
      wrap.hidden = false;
      const done = (value) => { wrap.hidden = true; wrap.innerHTML = ""; document.removeEventListener("keydown", onKey, true); resolve(value); };
      const onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); done(false); } };
      document.addEventListener("keydown", onKey, true);
      wrap.onclick = (e) => {
        if (e.target === wrap) return done(false);
        const b = e.target.closest("[data-x]");
        if (b) done(b.dataset.x === "yes");
      };
      box.querySelector('[data-x="yes"]').focus();
    });
  }

  // ---------- 상태 갱신 ----------
  async function refresh() {
    S.status = await api("status");
    const st = S.status;
    const view = !st.source ? "welcome" : st.scan.state === "running" ? "scanning" : "main";
    if (view !== S.view) {
      S.view = view;
      render();
    } else if (view === "scanning") {
      updateScanning();
    } else if (view === "main") {
      updateCounts();
    }
    clearTimeout(S.pollTimer);
    if (view === "scanning") S.pollTimer = setTimeout(() => refresh().catch(fail), 700);
  }

  function render() {
    closeLightbox();
    if (S.view === "welcome") renderWelcome();
    else if (S.view === "scanning") renderScanning();
    else renderMain();
    window.scrollTo(0, 0);
  }

  // ---------- 첫 화면 ----------
  function renderWelcome() {
    const st = S.status;
    const recent = (st.recent || []).filter((r) => r.kind === "folder" && r.path);
    app.innerHTML = "";
    const root = el(`<div class="welcome">
      <h1>갤러리 정리</h1>
      <p class="lead">흐리거나 실수로 찍힌 사진을 골라내고, 여러 장 찍은 사진은 한 장만 고르고, 나머지는 종류별로 나눕니다.</p>
      <div class="privacy">🔒 사진은 이 컴퓨터 밖으로 나가지 않습니다</div>
      <div class="choices">
        <div class="choice">
          <h2>📷 사진 앱 보관함</h2>
          <p>맥의 ‘사진’ 앱에 있는 사진을 정리합니다. iCloud 사진을 쓰고 있다면 여기서 지운 사진은 <b>아이폰에서도 함께 지워집니다.</b></p>
          <p class="note">지운 사진은 ‘최근 삭제된 항목’에 30일 동안 남습니다.</p>
          <div class="grow"></div>
          ${st.photos_available ? "" : `<p class="note warn">${esc(st.photos_note || "이 컴퓨터에서는 사용할 수 없습니다.")}</p>`}
          <button class="btn primary" id="open-photos" ${st.photos_available ? "" : "disabled"}>사진 앱 보관함 정리하기</button>
        </div>
        <div class="choice">
          <h2>📁 폴더</h2>
          <p>사진 파일이 들어 있는 폴더를 정리합니다. 지운 사진은 휴지통으로 이동합니다.</p>
          <div class="row">
            <input class="input" id="folder-path" placeholder="${esc(st.home)}/Pictures/…" spellcheck="false" autocomplete="off">
            <button class="btn" id="pick-folder">폴더 선택…</button>
          </div>
          <label class="opt"><input type="checkbox" id="folder-recursive" checked> 하위 폴더도 포함</label>
          <div class="grow"></div>
          <button class="btn primary" id="open-folder">이 폴더 정리하기</button>
        </div>
      </div>
      ${st.model_ready || !st.use_ai ? "" : `<p class="note" style="margin-top:16px">처음 스캔할 때 사진 내용 분류용 AI 모델(약 335MB)을 한 번 내려받습니다.</p>`}
      ${st.heif ? "" : `<p class="note warn" style="margin-top:12px">HEIC(아이폰 기본 형식) 읽기 모듈이 없어 HEIC 사진은 건너뜁니다. <code>pip install pillow-heif</code></p>`}
      ${recent.length ? `<div class="recent"><h3>최근에 연 폴더</h3>${recent.map((r) => `<button data-recent="${esc(r.path)}">📁 ${esc(r.path)}</button>`).join("")}</div>` : ""}
      <div class="steps">
        <div><b>① 잘못 찍힌 사진</b><span>흐림·손떨림·너무 어두운 사진을 찾아 줍니다.</span></div>
        <div><b>② 비슷한 사진</b><span>연달아 찍은 사진 중 남길 한 장을 고릅니다.</span></div>
        <div><b>③ 분류</b><span>인물·음식·풍경·문서 등으로 나눕니다.</span></div>
      </div>
    </div>`);
    app.appendChild(root);
    const pathInput = root.querySelector("#folder-path");
    const openFolder = async (path) => {
      if (!path.trim()) { pathInput.focus(); return toast("폴더 경로를 입력하거나 ‘폴더 선택…’을 눌러 주세요.", true); }
      try {
        await api("open", { kind: "folder", path, recursive: root.querySelector("#folder-recursive").checked });
        await refresh();
      } catch (e) { fail(e); }
    };
    root.querySelector("#open-folder").onclick = () => openFolder(pathInput.value);
    pathInput.onkeydown = (e) => { if (e.key === "Enter") openFolder(pathInput.value); };
    root.querySelector("#pick-folder").onclick = async () => {
      try {
        const r = await api("pick-folder", {});
        if (r.path) pathInput.value = r.path;
      } catch (e) { fail(e); }
    };
    root.querySelector("#open-photos").onclick = async (e) => {
      const b = e.currentTarget;
      b.disabled = true; b.textContent = "권한 확인 중… (맥의 권한 창을 확인하세요)";
      try { await api("open", { kind: "photos" }); await refresh(); }
      catch (err) { fail(err); b.disabled = false; b.textContent = "사진 앱 보관함 정리하기"; }
    };
    root.querySelectorAll("[data-recent]").forEach((b) => { b.onclick = () => openFolder(b.dataset.recent); });
  }

  // ---------- 스캔 진행 ----------
  function renderScanning() {
    app.innerHTML = "";
    app.appendChild(el(`<div class="scanning">
      <h1>사진을 살펴보는 중입니다</h1>
      <p class="phase" id="scan-phase"></p>
      <div class="bar" id="scan-bar"><i></i></div>
      <p class="numbers" id="scan-numbers"></p>
      <p class="note" id="scan-warning"></p>
      <button class="btn" id="scan-cancel">중지</button>
    </div>`));
    document.getElementById("scan-cancel").onclick = async () => {
      try { await api("scan/cancel", {}); toast("지금까지 분석한 사진으로 결과를 보여 드립니다."); } catch (e) { fail(e); }
    };
    updateScanning();
  }
  function updateScanning() {
    const sc = S.status.scan;
    const phase = document.getElementById("scan-phase");
    if (!phase) return;
    const bar = document.getElementById("scan-bar");
    const numbers = document.getElementById("scan-numbers");
    let text = "", pct = null, detail = "";
    if (sc.phase === "list") { text = "사진 목록을 읽는 중…"; detail = sc.done ? `${num(sc.done)}장 찾음` : ""; }
    else if (sc.phase === "model") {
      text = "AI 모델을 준비하는 중… (처음 한 번만)";
      if (sc.total && sc.done) { pct = sc.done / sc.total; detail = `${bytes(sc.done)} / ${bytes(sc.total)}`; }
    } else if (sc.phase === "analyze") {
      text = "사진을 한 장씩 분석하는 중…";
      pct = sc.total ? sc.done / sc.total : 1;
      detail = `${num(sc.done)} / ${num(sc.total)}장` + (sc.eta != null ? ` · ${duration(sc.eta)}` : "") + (sc.failed ? ` · 읽지 못함 ${num(sc.failed)}` : "");
    } else if (sc.phase === "group") { text = "비슷한 사진을 묶는 중…"; }
    phase.textContent = text;
    numbers.textContent = detail;
    bar.classList.toggle("indeterminate", pct == null);
    bar.firstElementChild.style.width = pct == null ? "" : Math.round(pct * 100) + "%";
    document.getElementById("scan-warning").textContent = sc.warning || "";
  }

  // ---------- 본 화면 ----------
  const TABS = [
    { id: "bad", label: "잘못 찍힌 사진" },
    { id: "sim", label: "비슷한 사진" },
    { id: "cls", label: "분류" },
    { id: "fin", label: "정리 실행" },
  ];

  function renderMain() {
    const st = S.status;
    const src = st.source;
    app.innerHTML = "";
    const root = el(`<div>
      <div class="top"><div class="top-inner">
        <div class="titlebar">
          <h1>갤러리 정리</h1>
          <span class="source-chip" title="${esc(src.path || src.label)}">${src.kind === "photos" ? "📷" : "📁"} ${esc(src.kind === "photos" ? src.label : src.path)}</span>
          <span class="spacer"></span>
          <button class="btn small ghost" id="btn-errors" hidden></button>
          <button class="btn small" id="btn-rescan" title="새로 추가된 사진을 찾아 분석합니다">다시 스캔</button>
          <button class="btn small ghost" id="btn-close">다른 곳 정리하기</button>
        </div>
        <div class="tabs" role="tablist">
          ${TABS.map((t, i) => `<button class="tab" role="tab" data-tab="${t.id}"><span class="step">${i + 1}</span>${t.label}<span class="num" data-num="${t.id}"></span></button>`).join("")}
        </div>
      </div></div>
      <div class="content"><div id="banner"></div><div id="pane"></div></div>
    </div>`);
    app.appendChild(root);
    root.querySelectorAll(".tab").forEach((b) => { b.onclick = () => switchTab(b.dataset.tab); });
    root.querySelector("#btn-rescan").onclick = async () => { try { await api("scan", {}); await refresh(); } catch (e) { fail(e); } };
    root.querySelector("#btn-close").onclick = async () => { try { await api("close", {}); S.tab = "bad"; await refresh(); } catch (e) { fail(e); } };
    root.querySelector("#btn-errors").onclick = showErrors;
    updateCounts();
    const c = st.counts || {};
    if (S.tab === "bad" && !c.bad && c.groups) S.tab = "sim";
    switchTab(S.tab);
  }

  function updateCounts(counts) {
    if (counts) S.status.counts = counts;
    const c = (S.status && S.status.counts) || {};
    const set = (id, text, cls) => {
      const n = document.querySelector(`[data-num="${id}"]`);
      if (n) { n.textContent = text; n.className = "num" + (cls ? " " + cls : ""); n.hidden = !text; }
    };
    set("bad", c.bad ? num(c.bad) : "", "");
    set("sim", c.groups ? (c.groups_unresolved ? `${num(c.groups_unresolved)}묶음 남음` : "완료") : "", c.groups_unresolved ? "todo" : "");
    set("cls", c.total ? num(c.total) : "", "");
    set("fin", c.to_delete ? `삭제 ${num(c.to_delete)}장` : "", "hot");
    const eb = document.getElementById("btn-errors");
    if (eb) { eb.hidden = !c.errors; eb.textContent = `읽지 못한 파일 ${num(c.errors)}개`; }
    const banner = document.getElementById("banner");
    if (banner) {
      const sc = S.status.scan || {};
      const parts = [];
      if (sc.state === "error") parts.push(`스캔 중 오류가 발생했습니다: ${esc(sc.message)}`);
      if (sc.warning) parts.push(esc(sc.warning));
      if (S.status.source && S.status.source.limited) parts.push("사진 앱에서 ‘선택한 사진만’ 접근하도록 허용되어 있어 일부 사진만 보입니다.");
      banner.innerHTML = parts.length ? `<div class="banner">⚠️ <span>${parts.join("<br>")}</span></div>` : "";
    }
  }

  async function showErrors() {
    try {
      const r = await api("errors");
      await dialog({
        title: `읽지 못한 파일 ${num(r.total)}개`,
        html: `<p>손상되었거나 지원하지 않는 형식의 파일입니다. 이 파일들은 건드리지 않습니다.</p><div class="list">${r.items.map((i) => `<div><b>${esc(i.name)}</b> — ${esc(i.reason)}</div>`).join("")}</div>`,
        confirm: "닫기", cancel: false,
      });
    } catch (e) { fail(e); }
  }

  function switchTab(tab) {
    S.tab = tab;
    document.querySelectorAll(".tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
      b.setAttribute("aria-selected", b.dataset.tab === tab ? "true" : "false");
    });
    const pane = document.getElementById("pane");
    pane.innerHTML = "";
    ({ bad: renderBad, sim: renderSim, cls: renderCls, fin: renderFin })[tab](pane).catch(fail);
  }

  function moreButton(pane, loaded, total, onMore) {
    const old = pane.querySelector(".more");
    if (old) old.remove();
    if (loaded >= total) return;
    const wrap = el(`<div class="more"><button class="btn">더 보기 (${num(loaded)} / ${num(total)})</button></div>`);
    const btn = wrap.firstElementChild;
    let busy = false;
    const go = async () => { if (busy) return; busy = true; btn.disabled = true; try { await onMore(); } catch (e) { fail(e); } };
    btn.onclick = go;
    pane.appendChild(wrap);
    if ("IntersectionObserver" in window) {
      const io = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) { io.disconnect(); go(); } }, { rootMargin: "600px" });
      io.observe(wrap);
    }
  }

  function reasonBadges(item) {
    const names = (S.options && S.options.reasons) || {};
    return (item.reasons || []).map((r) => `<span class="badge">${esc(names[r] || r)}</span>`).join("");
  }
  function cardHtml(item) {
    return `<div class="card ${item.state}" data-id="${item.id}" title="${esc(item.name)} · ${esc(when(item.taken))}">
      <img loading="lazy" decoding="async" src="${thumb(item.id)}" alt="">
      <button class="zoom" data-zoom title="크게 보기" aria-label="크게 보기">⤢</button>
      <span class="pill">${item.state === "delete" ? "삭제" : "남김"}</span>
      <div class="badges">${reasonBadges(item)}</div>
    </div>`;
  }
  function paintCard(node, item) {
    node.classList.toggle("delete", item.state === "delete");
    node.classList.toggle("keep", item.state === "keep");
    const pill = node.querySelector(".pill");
    if (pill) pill.textContent = item.state === "delete" ? "삭제" : "남김";
  }
  async function setDecision(items, decision) {
    const r = await api("decide", { ids: items.map((i) => i.id), decision });
    items.forEach((i) => { i.state = decision; i.explicit = true; });
    updateCounts(r.counts);
  }

  // ---------- ① 잘못 찍힌 사진 ----------
  async function renderBad(pane) {
    const B = S.bad;
    B.items = [];
    const load = async () => {
      const r = await api(`bad?reason=${encodeURIComponent(B.reason)}&offset=${B.items.length}&limit=${PAGE}`);
      B.total = r.total; B.reasons = r.reasons;
      return r.items;
    };
    const first = await load();
    B.items = first;
    const st = S.status;
    const names = S.options.reasons;
    const allCount = Object.values(B.reasons).reduce((a, b) => a + b, 0);
    const levelSelect = `<label class="field">찾는 정도
      <select class="select" id="bad-level">${Object.entries(S.options.bad_levels).map(([k, v]) => `<option value="${k}" ${st.settings.bad_level === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>`;
    if (!allCount) {
      pane.innerHTML = `<div class="toolbar"><span class="spacer"></span>${levelSelect}</div>
        <div class="empty"><div class="big">✨</div><h2>잘못 찍힌 사진을 찾지 못했습니다</h2><p>‘찾는 정도’를 ‘엄격하게’로 바꾸면 조금 흐린 사진까지 찾아 줍니다.</p></div>`;
    } else {
      pane.innerHTML = `<div class="toolbar">
          <div class="chips">
            <button class="chip ${B.reason === "" ? "active" : ""}" data-reason="">전체 <b>${num(allCount)}</b></button>
            ${Object.keys(names).filter((k) => B.reasons[k]).map((k) => `<button class="chip ${B.reason === k ? "active" : ""}" data-reason="${k}">${esc(names[k])} <b>${num(B.reasons[k])}</b></button>`).join("")}
          </div>
          <span class="spacer"></span>
          ${levelSelect}
          <button class="btn small" id="bad-all-delete">모두 삭제로</button>
          <button class="btn small" id="bad-all-keep">모두 남기기</button>
        </div>
        <p class="hint">빨간 테두리가 <b>삭제 예정</b>입니다. 남기고 싶은 사진은 눌러서 바꾸세요. 실제 삭제는 ‘정리 실행’ 탭에서 한 번에 합니다.</p>
        <div class="grid" id="bad-grid">${B.items.map(cardHtml).join("")}</div>`;
      const grid = pane.querySelector("#bad-grid");
      const more = () => moreButton(pane, B.items.length, B.total, async () => {
        const next = await load();
        B.items.push(...next);
        grid.insertAdjacentHTML("beforeend", next.map(cardHtml).join(""));
        more();
      });
      more();
      grid.onclick = (e) => {
        const card = e.target.closest(".card");
        if (!card) return;
        const index = B.items.findIndex((i) => i.id === Number(card.dataset.id));
        if (index < 0) return;
        if (e.target.closest("[data-zoom]")) return openLightbox(B.items, index, { onChange: (item) => paintCard(grid.querySelector(`[data-id="${item.id}"]`), item) });
        const item = B.items[index];
        const next = item.state === "delete" ? "keep" : "delete";
        setDecision([item], next).then(() => paintCard(card, item)).catch(fail);
      };
      pane.querySelectorAll("[data-reason]").forEach((b) => { b.onclick = () => { B.reason = b.dataset.reason; switchTab("bad"); }; });
      const bulk = async (decision) => {
        try { const r = await api("decide-bad", { reason: B.reason, decision }); updateCounts(r.counts); switchTab("bad"); } catch (e) { fail(e); }
      };
      pane.querySelector("#bad-all-delete").onclick = () => bulk("delete");
      pane.querySelector("#bad-all-keep").onclick = () => bulk("keep");
    }
    pane.querySelector("#bad-level").onchange = async (e) => {
      try { S.status = await api("settings", { bad_level: e.target.value }); updateCounts(); B.reason = ""; switchTab("bad"); } catch (err) { fail(err); }
    };
  }

  // ---------- ② 비슷한 사진 ----------
  function groupHtml(g) {
    const first = g.items[0] || {};
    return `<section class="group ${g.resolved ? "resolved" : ""}" data-group="${g.id}">
      <div class="group-head">
        <h3>${esc(when(first.taken))}</h3><span class="meta">${g.items.length}장</span>
        <span class="status">${g.resolved ? "골랐음" : "고르는 중"}</span>
        <span class="spacer"></span>
        <button class="btn small" data-act="recommended" title="가장 선명한 사진 한 장만 남깁니다">추천 사진만 남기기</button>
        <button class="btn small" data-act="keep_all">모두 남기기</button>
        ${g.resolved ? `<button class="btn small ghost" data-act="reset">다시 고르기</button>` : ""}
      </div>
      <div class="gphotos">${g.items.map((it) => gphotoHtml(g, it)).join("")}</div>
    </section>`;
  }
  function gphotoHtml(g, it) {
    const cls = g.resolved || it.explicit ? it.state : "undecided";
    const bad = (it.reasons || []).map((r) => `<span class="tag bad">${esc(S.options.reasons[r] || r)}</span>`).join("");
    return `<figure class="gphoto ${cls}" data-id="${it.id}" title="${esc(it.name)}">
      <img loading="lazy" decoding="async" src="${thumb(it.id)}" alt="">
      <button class="zoom" data-zoom title="크게 보기" aria-label="크게 보기">⤢</button>
      ${it.id === g.best ? `<span class="star">★ 추천</span>` : ""}
      <span class="pill">${it.state === "delete" ? "삭제" : "남김"}</span>
      <figcaption><span>${esc(clock(it.taken))}</span><span>${it.w}×${it.h}</span><span>${bytes(it.size)}</span>${it.fav ? `<span class="tag">♥ 즐겨찾기</span>` : ""}${bad}</figcaption>
    </figure>`;
  }

  async function renderSim(pane) {
    const G = S.sim;
    G.groups = [];
    const load = async () => {
      const r = await api(`groups?filter=${G.filter}&offset=${G.groups.length}&limit=30`);
      G.total = r.total;
      return r.groups;
    };
    G.groups = await load();
    const c = S.status.counts;
    const st = S.status;
    const filters = [["todo", "아직 안 고른 묶음", c.groups_unresolved], ["done", "고른 묶음", c.groups - c.groups_unresolved], ["all", "전체", c.groups]];
    pane.innerHTML = `<div class="toolbar">
        <div class="chips">${filters.map(([k, label, n]) => `<button class="chip ${G.filter === k ? "active" : ""}" data-filter="${k}">${label} <b>${num(n)}</b></button>`).join("")}</div>
        <span class="spacer"></span>
        <label class="field">묶는 정도
          <select class="select" id="sim-level">${Object.entries(S.options.sim_levels).map(([k, v]) => `<option value="${k}" ${st.settings.sim_level === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>
        <button class="btn small" id="sim-all" ${c.groups_unresolved ? "" : "disabled"}>남은 묶음 모두 추천대로</button>
      </div>
      <p class="hint"><b>남길 사진을 누르세요.</b> 나머지는 삭제 예정이 됩니다. 여러 장을 남기려면 ⌘(또는 Ctrl)을 누른 채 클릭하세요. ⤢ 를 누르면 크게 보면서 ← → 로 비교할 수 있습니다.</p>
      <div id="sim-list"></div>`;
    const list = pane.querySelector("#sim-list");
    if (!G.groups.length) {
      list.innerHTML = c.groups
        ? `<div class="empty"><div class="big">👍</div><h2>${G.filter === "todo" ? "모든 묶음을 골랐습니다" : "해당하는 묶음이 없습니다"}</h2><p>‘정리 실행’ 탭에서 삭제를 마무리하세요.</p></div>`
        : `<div class="empty"><div class="big">✨</div><h2>비슷한 사진 묶음이 없습니다</h2><p>‘묶는 정도’를 ‘넉넉하게 묶기’로 바꾸면 더 많이 찾아 줍니다.</p></div>`;
    } else {
      list.innerHTML = G.groups.map(groupHtml).join("");
      const more = () => moreButton(pane, G.groups.length, G.total, async () => {
        const next = await load();
        G.groups.push(...next);
        list.insertAdjacentHTML("beforeend", next.map(groupHtml).join(""));
        more();
      });
      more();
    }
    const applyGroup = async (g, payload) => {
      const r = await api("group", Object.assign({ group: g.id }, payload));
      if (r.group) Object.assign(g, r.group);
      updateCounts(r.counts);
      const node = list.querySelector(`[data-group="${g.id}"]`);
      if (node) node.outerHTML = groupHtml(g);
      refreshSimChips(pane);
    };
    list.onclick = (e) => {
      const section = e.target.closest(".group");
      if (!section) return;
      const g = G.groups.find((x) => x.id === Number(section.dataset.group));
      if (!g) return;
      const act = e.target.closest("[data-act]");
      if (act) return applyGroup(g, { action: act.dataset.act }).catch(fail);
      const photo = e.target.closest(".gphoto");
      if (!photo) return;
      const id = Number(photo.dataset.id);
      if (e.target.closest("[data-zoom]")) {
        return openLightbox(g.items, g.items.findIndex((i) => i.id === id), {
          group: g,
          keepOnly: (item) => applyGroup(g, { action: "keep", keep: [item.id] }),
          onChange: () => { const node = list.querySelector(`[data-group="${g.id}"]`); if (node) { g.resolved = g.items.every((i) => i.explicit); node.outerHTML = groupHtml(g); } },
        });
      }
      let keep;
      if (e.metaKey || e.ctrlKey || e.shiftKey) {
        const current = new Set(g.resolved ? g.items.filter((i) => i.state === "keep").map((i) => i.id) : []);
        if (current.has(id)) current.delete(id); else current.add(id);
        if (!current.size) return toast("묶음에서 적어도 한 장은 남겨야 합니다.", true);
        keep = [...current];
      } else {
        keep = [id];
      }
      applyGroup(g, { action: "keep", keep }).catch(fail);
    };
    pane.querySelectorAll("[data-filter]").forEach((b) => { b.onclick = () => { G.filter = b.dataset.filter; switchTab("sim"); }; });
    pane.querySelector("#sim-level").onchange = async (e) => {
      try { S.status = await api("settings", { sim_level: e.target.value }); updateCounts(); switchTab("sim"); } catch (err) { fail(err); }
    };
    pane.querySelector("#sim-all").onclick = async () => {
      const n = S.status.counts.groups_unresolved;
      const ok = await dialog({
        title: `남은 ${num(n)}묶음을 추천대로 고를까요?`,
        html: "<p>각 묶음에서 <b>가장 선명한 사진 한 장</b>만 남기고 나머지를 삭제 예정으로 표시합니다. 표정이나 구도까지 판단하지는 못하니, 중요한 사진은 직접 확인하는 것이 좋습니다.</p><p>아직 실제로 지워지지는 않습니다.</p>",
        confirm: "추천대로 고르기",
      });
      if (!ok) return;
      try { const r = await api("groups/resolve-all", {}); updateCounts(r.counts); toast(`${num(r.resolved)}묶음을 골랐습니다.`); switchTab("sim"); } catch (e) { fail(e); }
    };
  }
  function refreshSimChips(pane) {
    const c = S.status.counts;
    const values = { todo: c.groups_unresolved, done: c.groups - c.groups_unresolved, all: c.groups };
    pane.querySelectorAll("[data-filter]").forEach((b) => { const n = b.querySelector("b"); if (n) n.textContent = num(values[b.dataset.filter]); });
    const all = pane.querySelector("#sim-all");
    if (all) all.disabled = !c.groups_unresolved;
  }

  // ---------- ③ 분류 ----------
  async function renderCls(pane) {
    const C = S.cls;
    C.selected = new Set();
    C.items = [];
    C.cats = (await api("categories")).categories;
    if (!C.cat || !C.cats.some((c) => c.id === C.cat && c.count)) {
      const firstWith = C.cats.find((c) => c.count);
      C.cat = firstWith ? firstWith.id : "";
    }
    const load = async () => {
      const r = await api(`items?cat=${encodeURIComponent(C.cat)}&offset=${C.items.length}&limit=${PAGE}`);
      C.total = r.total;
      return r.items;
    };
    if (C.cat) C.items = await load();
    const hasAi = S.status.counts.has_ai;
    const clsCard = (item) => `<div class="card ${item.state === "delete" ? "delete" : ""}" data-id="${item.id}" title="${esc(item.name)} · ${esc(when(item.taken))}">
        <img loading="lazy" decoding="async" src="${thumb(item.id)}" alt="">
        <button class="zoom" data-zoom title="크게 보기" aria-label="크게 보기">⤢</button>
        <span class="tick">✓</span>
        ${item.state === "delete" ? `<div class="badges"><span class="badge">삭제 예정</span></div>` : ""}
      </div>`;
    pane.innerHTML = `${hasAi ? "" : `<div class="banner">ℹ️ <span>AI 모델 없이 스캔되어 스크린샷·셀카 외에는 ‘기타’로 분류되었습니다. 인터넷에 연결한 뒤 ‘다시 스캔’을 누르면 내용별로 분류합니다.</span></div>`}
      <div class="split">
        <nav class="catlist">${C.cats.map((c) => `<button class="cat ${c.id === C.cat ? "active" : ""} ${c.count ? "" : "zero"}" data-cat="${c.id}"><span>${c.icon}</span>${esc(c.label)}<span class="n">${num(c.count)}</span></button>`).join("")}</nav>
        <div>
          <p class="hint">잘못 분류된 사진은 눌러서 선택한 뒤 아래에서 다른 분류로 옮길 수 있습니다. 폴더·앨범으로 실제로 나누는 것은 ‘정리 실행’ 탭에서 합니다.</p>
          <div class="grid" id="cls-grid">${C.items.map(clsCard).join("")}</div>
          ${C.items.length ? "" : `<div class="empty"><h2>이 분류에는 사진이 없습니다</h2></div>`}
          <div id="cls-more"></div>
          <div class="selbar" id="selbar" hidden>
            <span id="sel-count"></span>
            <select id="sel-target">${C.cats.filter((c) => c.id !== C.cat).map((c) => `<option value="${c.id}">${c.icon} ${esc(c.label)}</option>`).join("")}</select>
            <button class="btn small" id="sel-move">이 분류로 옮기기</button>
            <button class="btn small" id="sel-clear">선택 해제</button>
          </div>
        </div>
      </div>`;
    const grid = pane.querySelector("#cls-grid");
    const moreHost = pane.querySelector("#cls-more");
    const more = () => moreButton(moreHost, C.items.length, C.total, async () => {
      const next = await load();
      C.items.push(...next);
      grid.insertAdjacentHTML("beforeend", next.map(clsCard).join(""));
      more();
    });
    more();
    const selbar = pane.querySelector("#selbar");
    const syncSel = () => {
      selbar.hidden = !C.selected.size;
      pane.querySelector("#sel-count").textContent = `${num(C.selected.size)}장 선택`;
    };
    grid.onclick = (e) => {
      const card = e.target.closest(".card");
      if (!card) return;
      const id = Number(card.dataset.id);
      if (e.target.closest("[data-zoom]")) return openLightbox(C.items, C.items.findIndex((i) => i.id === id), { onChange: () => {} });
      if (C.selected.has(id)) C.selected.delete(id); else C.selected.add(id);
      card.classList.toggle("selected", C.selected.has(id));
      syncSel();
    };
    pane.querySelectorAll("[data-cat]").forEach((b) => { b.onclick = () => { C.cat = b.dataset.cat; switchTab("cls"); }; });
    pane.querySelector("#sel-clear").onclick = () => { C.selected.clear(); grid.querySelectorAll(".selected").forEach((n) => n.classList.remove("selected")); syncSel(); };
    pane.querySelector("#sel-move").onclick = async () => {
      try {
        const target = pane.querySelector("#sel-target").value;
        const n = C.selected.size;
        await api("category", { ids: [...C.selected], cat: target });
        toast(`${num(n)}장을 옮겼습니다.`);
        switchTab("cls");
      } catch (e) { fail(e); }
    };
  }

  // ---------- ④ 정리 실행 ----------
  async function renderFin(pane) {
    const F = S.fin;
    F.items = [];
    const st = S.status;
    const src = st.source;
    const isPhotos = src.kind === "photos";
    const load = async () => {
      const r = await api(`items?state=delete&offset=${F.items.length}&limit=${PAGE}`);
      F.total = r.total; F.bytes = r.bytes;
      return r.items;
    };
    F.items = await load();
    F.cats = (await api("categories")).categories.filter((c) => c.keep);
    const c = st.counts;
    const keepTotal = F.cats.reduce((a, x) => a + x.keep, 0);
    const miniCard = (item) => `<div class="card delete" data-id="${item.id}" title="${esc(item.name)} — 누르면 남깁니다">
      <img loading="lazy" decoding="async" src="${thumb(item.id)}" alt=""><button class="zoom" data-zoom title="크게 보기" aria-label="크게 보기">⤢</button></div>`;
    const delResult = F.deleteResult;
    const clsResult = F.classifyResult;
    pane.innerHTML = `<div class="panels">
      <section class="panel">
        <h2>🗑 삭제</h2>
        <p class="sub">${isPhotos
          ? "사진 앱의 <b>‘최근 삭제된 항목’</b>으로 옮깁니다. 30일 안에는 되살릴 수 있습니다. iCloud 사진을 쓰면 아이폰에서도 함께 지워집니다."
          : "맥의 <b>휴지통</b>으로 옮깁니다. 휴지통을 비우기 전까지는 되살릴 수 있습니다."}</p>
        <div class="bigstat"><b id="fin-n">${num(F.total)}</b><span>장 · <span id="fin-bytes">${bytes(F.bytes)}</span></span></div>
        ${c.groups_unresolved ? `<p class="note">아직 고르지 않은 비슷한 사진 묶음이 ${num(c.groups_unresolved)}개 있습니다. 그 사진들은 그대로 남습니다.</p>` : ""}
        ${delResult ? `<div class="result ${delResult.failed_count ? "bad" : ""}">${esc(delResult.text)}</div>` : ""}
        <div class="actions">
          <button class="btn danger big" id="fin-delete" ${F.total ? "" : "disabled"}>${F.total ? `${num(F.total)}장 삭제하기` : "삭제할 사진이 없습니다"}</button>
          ${isPhotos && F.total ? `<button class="btn" id="fin-album" title="지우지 않고 사진 앱의 앨범에 모아 두기만 합니다">지우지 않고 ‘삭제 후보’ 앨범에 모으기</button>` : ""}
        </div>
        ${F.total ? `<p class="hint" style="margin:14px 0 0">아래는 삭제될 사진입니다. 남기고 싶은 사진은 눌러서 빼세요.</p>` : ""}
        <div class="mini-grid" id="fin-grid">${F.items.map(miniCard).join("")}</div>
        <div id="fin-more"></div>
      </section>
      <section class="panel">
        <h2>🗂 분류 적용</h2>
        <p class="sub">${isPhotos
          ? "남길 사진을 사진 앱의 <b>‘정리 · 분류이름’ 앨범</b>에 넣습니다. 사진 자체는 그대로이며, 앨범은 언제든 지울 수 있습니다."
          : "남길 사진을 <b>분류 이름의 폴더</b>로 나눠 담습니다. (삭제 예정 사진은 제외)"}</p>
        <div class="bigstat"><b>${num(keepTotal)}</b><span>장 · ${F.cats.length}개 분류</span></div>
        <div class="catchecks">${F.cats.map((x) => `<label><input type="checkbox" data-catcheck="${x.id}" checked>${x.icon} ${esc(x.label)}<span class="n">${num(x.keep)}</span></label>`).join("")}</div>
        ${isPhotos ? "" : `
        <div class="formrow"><label for="fin-dest">담을 위치</label>
          <div class="row"><input class="input" id="fin-dest" value="${esc(st.default_dest || "")}" spellcheck="false"><button class="btn" id="fin-pick">선택…</button></div></div>
        <div class="formrow radio">
          <label><input type="radio" name="fin-mode" value="move" checked> 옮기기</label>
          <label><input type="radio" name="fin-mode" value="copy"> 복사하기 (원래 자리에도 남김)</label>
        </div>`}
        ${clsResult ? `<div class="result ${clsResult.failed_count ? "bad" : ""}">${clsResult.html}</div>` : ""}
        <div class="actions">
          <button class="btn primary big" id="fin-classify" ${keepTotal ? "" : "disabled"}>분류 적용하기</button>
          ${!isPhotos && st.can_undo ? `<button class="btn" id="fin-undo">마지막 옮기기 되돌리기</button>` : ""}
        </div>
        <p class="note" style="margin-top:12px">삭제를 먼저 실행한 뒤 분류를 적용하는 것을 권합니다.</p>
      </section>
    </div>`;

    const grid = pane.querySelector("#fin-grid");
    const moreHost = pane.querySelector("#fin-more");
    const more = () => moreButton(moreHost, F.items.length, F.total, async () => {
      const next = await load();
      F.items.push(...next);
      grid.insertAdjacentHTML("beforeend", next.map(miniCard).join(""));
      more();
    });
    more();
    grid.onclick = (e) => {
      const card = e.target.closest(".card");
      if (!card) return;
      const index = F.items.findIndex((i) => i.id === Number(card.dataset.id));
      if (index < 0) return;
      if (e.target.closest("[data-zoom]")) return openLightbox(F.items, index, { onChange: () => switchTab("fin") , deferChange: true });
      setDecision([F.items[index]], "keep").then(() => switchTab("fin")).catch(fail);
    };

    pane.querySelector("#fin-delete").onclick = async (e) => {
      const n = F.total;
      const ok = await dialog({
        title: `사진 ${num(n)}장을 삭제할까요?`,
        html: isPhotos
          ? "<ul><li>사진 앱의 ‘최근 삭제된 항목’으로 이동합니다 (30일 보관).</li><li>iCloud 사진을 쓰고 있다면 <b>아이폰에서도 지워집니다.</b></li><li>이어서 macOS가 한 번 더 확인 창을 띄웁니다.</li></ul>"
          : "<ul><li>맥의 휴지통으로 이동합니다.</li><li>라이브 포토의 짝 영상(.MOV)도 함께 이동합니다.</li><li>휴지통에서 ‘되돌려 놓기’로 복구할 수 있습니다.</li></ul>",
        confirm: `${num(n)}장 삭제`, danger: true,
      });
      if (!ok) return;
      const btn = e.currentTarget || pane.querySelector("#fin-delete");
      btn.disabled = true; btn.textContent = "삭제하는 중…";
      try {
        const r = await api("apply/delete", { expected: n });
        let text = `${num(r.deleted)}장을 삭제했습니다 (${bytes(r.bytes)} 확보).`;
        if (r.sidecars) text += ` 라이브 포토 영상 ${num(r.sidecars)}개 포함.`;
        if (r.failed_count) text += ` ${num(r.failed_count)}장은 실패했습니다: ${r.failed.slice(0, 3).map((f) => f.reason).join(" / ")}`;
        if (r.note) text += " " + r.note;
        F.deleteResult = { text, failed_count: r.failed_count };
        S.status = await api("status");
        updateCounts();
        switchTab("fin");
      } catch (err) { fail(err); switchTab("fin"); }
    };

    const album = pane.querySelector("#fin-album");
    if (album) album.onclick = async () => {
      album.disabled = true;
      try {
        const r = await api("apply/delete-album", {});
        F.deleteResult = r.failed
          ? { text: `앨범에 넣지 못했습니다: ${r.failed}`, failed_count: 1 }
          : { text: `사진 앱의 ‘${r.album}’ 앨범에 ${num(r.added)}장을 모았습니다. 사진 앱에서 앨범을 열어 확인한 뒤, 전체 선택(⌘A) 후 ⌘+Delete 로 지울 수 있습니다.`, failed_count: 0 };
        switchTab("fin");
      } catch (e) { fail(e); album.disabled = false; }
    };

    const pick = pane.querySelector("#fin-pick");
    if (pick) pick.onclick = async () => {
      try { const r = await api("pick-folder", { prompt: "분류한 사진을 담을 폴더를 선택하세요" }); if (r.path) pane.querySelector("#fin-dest").value = r.path; } catch (e) { fail(e); }
    };
    pane.querySelector("#fin-classify").onclick = async (e) => {
      const cats = [...pane.querySelectorAll("[data-catcheck]:checked")].map((n) => n.dataset.catcheck);
      if (!cats.length) return toast("적용할 분류를 하나 이상 선택해 주세요.", true);
      const mode = isPhotos ? "album" : pane.querySelector('input[name="fin-mode"]:checked').value;
      const dest = isPhotos ? "" : pane.querySelector("#fin-dest").value.trim();
      const count = F.cats.filter((x) => cats.includes(x.id)).reduce((a, x) => a + x.keep, 0);
      const ok = await dialog({
        title: isPhotos ? `사진 ${num(count)}장을 앨범에 넣을까요?` : `사진 ${num(count)}장을 ${mode === "copy" ? "복사" : "옮길"}까요?`,
        html: isPhotos
          ? "<p>‘정리 · 분류이름’ 앨범을 만들고 사진을 넣습니다. 사진 자체는 바뀌지 않습니다.</p>"
          : `<p><b>${esc(dest)}</b> 아래에 분류 이름의 폴더를 만들고 사진을 ${mode === "copy" ? "복사합니다." : "옮깁니다. ‘되돌리기’로 원래 자리로 돌릴 수 있습니다."}</p>`,
        confirm: "적용",
      });
      if (!ok) return;
      const btn = pane.querySelector("#fin-classify");
      btn.disabled = true; btn.textContent = "적용하는 중…";
      try {
        const r = await api("apply/classify", { cats, mode, dest });
        const lines = r.by_category.map((x) => `<li>${esc(x.label)} — ${num(x.count)}장</li>`).join("");
        let html = `<b>${num(r.total)}장</b>을 ${isPhotos ? "앨범에 넣었습니다." : (mode === "copy" ? "복사했습니다." : "옮겼습니다.")} ${isPhotos ? "" : esc(r.dest)}<ul>${lines}</ul>`;
        if (r.failed_count) html += `<p>${num(r.failed_count)}건 실패: ${esc(r.failed.slice(0, 3).map((f) => `${f.name} (${f.reason})`).join(", "))}</p>`;
        F.classifyResult = { html, failed_count: r.failed_count };
        S.status = await api("status");
        updateCounts();
        switchTab("fin");
      } catch (err) { fail(err); switchTab("fin"); }
    };
    const undo = pane.querySelector("#fin-undo");
    if (undo) undo.onclick = async () => {
      const ok = await dialog({ title: "마지막 옮기기를 되돌릴까요?", html: "<p>분류 폴더로 옮긴 사진을 원래 자리로 돌려놓습니다.</p>", confirm: "되돌리기" });
      if (!ok) return;
      try {
        const r = await api("apply/undo-classify", {});
        F.classifyResult = { html: `${num(r.restored)}장을 원래 자리로 돌려놓았습니다.` + (r.failed_count ? ` (${num(r.failed_count)}장은 찾지 못했습니다)` : ""), failed_count: r.failed_count };
        S.status = await api("status");
        updateCounts();
        switchTab("fin");
      } catch (e) { fail(e); }
    };
  }

  // ---------- 크게 보기 ----------
  const LB = { open: false, items: [], index: 0, ctx: {}, changed: false };
  const lightbox = document.getElementById("lightbox");

  function openLightbox(items, index, ctx) {
    if (index < 0 || !items.length) return;
    LB.open = true; LB.items = items; LB.index = index; LB.ctx = ctx || {}; LB.changed = false;
    lightbox.hidden = false;
    document.body.style.overflow = "hidden";
    drawLightbox();
  }
  function closeLightbox() {
    if (!LB.open) return;
    LB.open = false;
    lightbox.hidden = true;
    lightbox.innerHTML = "";
    document.body.style.overflow = "";
    if (LB.ctx.deferChange && LB.changed && LB.ctx.onChange) LB.ctx.onChange();
  }
  function drawLightbox() {
    const it = LB.items[LB.index];
    const cats = (S.options && S.options.categories) || [];
    const cat = cats.find((c) => c.id === it.cat);
    const reasons = (it.reasons || []).map((r) => S.options.reasons[r] || r).join(", ");
    const inGroup = !!LB.ctx.group;
    lightbox.innerHTML = `<div class="lb-stage">
        <img class="loading" src="${thumb(it.id)}" alt="${esc(it.name)}">
        <span class="lb-count">${LB.index + 1} / ${LB.items.length}${inGroup && it.id === LB.ctx.group.best ? " · ★ 추천" : ""}</span>
        <button class="lb-close" data-lb="close" aria-label="닫기">✕</button>
        ${LB.items.length > 1 ? `<button class="lb-nav prev" data-lb="prev" aria-label="이전">‹</button><button class="lb-nav next" data-lb="next" aria-label="다음">›</button>` : ""}
      </div>
      <div class="lb-bar">
        <div class="lb-info"><b>${esc(it.name)}</b> · ${esc(when(it.taken, true))} · ${it.w}×${it.h} · ${bytes(it.size)}${cat ? ` · ${cat.icon} ${esc(cat.label)}` : ""}${reasons ? ` · <span style="color:#ff8d8d">${esc(reasons)}</span>` : ""}</div>
        ${inGroup ? `<button class="btn" data-lb="only">이 사진만 남기기 <kbd>Enter</kbd></button>` : ""}
        <button class="btn ${it.state === "keep" ? "on-keep" : ""}" data-lb="keep">남기기 <kbd>K</kbd></button>
        <button class="btn ${it.state === "delete" ? "on-delete" : ""}" data-lb="delete">삭제 <kbd>D</kbd></button>
        ${S.status.source.can_reveal ? `<button class="btn" data-lb="reveal">Finder에서 보기</button>` : ""}
        <span class="keys"><kbd>←</kbd> <kbd>→</kbd> 넘기기 · <kbd>Esc</kbd> 닫기</span>
      </div>`;
    const img = lightbox.querySelector("img");
    const big = new Image();
    const id = it.id;
    big.onload = () => { if (LB.open && LB.items[LB.index].id === id) { img.src = big.src; img.classList.remove("loading"); } };
    big.src = full(it.id);
    // 이웃 사진을 미리 불러 두면 넘길 때 바로 보인다
    [LB.index + 1, LB.index - 1].forEach((i) => { if (LB.items[i]) { const p = new Image(); p.src = full(LB.items[i].id); } });
  }
  async function lbAction(action) {
    const it = LB.items[LB.index];
    try {
      if (action === "close") return closeLightbox();
      if (action === "prev") { LB.index = (LB.index - 1 + LB.items.length) % LB.items.length; return drawLightbox(); }
      if (action === "next") { LB.index = (LB.index + 1) % LB.items.length; return drawLightbox(); }
      if (action === "reveal") { await api("reveal", { id: it.id }); return; }
      if (action === "only" && LB.ctx.keepOnly) {
        await LB.ctx.keepOnly(it);
        LB.items = LB.ctx.group.items;
        LB.index = Math.max(0, LB.items.findIndex((i) => i.id === it.id));
        toast("이 사진만 남기고 나머지는 삭제 예정으로 표시했습니다.");
        return drawLightbox();
      }
      if (action === "keep" || action === "delete") {
        if (action === "delete" && LB.ctx.group) {
          const others = LB.ctx.group.items.filter((i) => i.id !== it.id && !(i.explicit && i.state === "delete"));
          if (!others.length) return toast("묶음에서 적어도 한 장은 남겨야 합니다.", true);
        }
        await setDecision([it], action);
        LB.changed = true;
        if (LB.ctx.onChange && !LB.ctx.deferChange) LB.ctx.onChange(it);
        return drawLightbox();
      }
    } catch (e) { fail(e); }
  }
  lightbox.onclick = (e) => {
    const b = e.target.closest("[data-lb]");
    if (b) return lbAction(b.dataset.lb);
    if (e.target.classList.contains("lb-stage")) closeLightbox();
  };
  document.addEventListener("keydown", (e) => {
    if (!LB.open || !document.getElementById("modal").hidden) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const map = { Escape: "close", ArrowLeft: "prev", ArrowRight: "next", k: "keep", K: "keep", "ㅏ": "keep", d: "delete", D: "delete", "ㅇ": "delete", Enter: "only" };
    const action = map[e.key];
    if (!action) return;
    e.preventDefault();
    lbAction(action);
  });

  // ---------- 시작 ----------
  (async () => {
    try {
      S.options = await api("options");
      await refresh();
    } catch (e) {
      app.innerHTML = `<div class="empty"><h2>프로그램에 연결할 수 없습니다</h2><p>${esc(e.message)}</p></div>`;
    }
  })();
})();
