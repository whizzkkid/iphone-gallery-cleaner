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
    years: [],         // 결과를 볼 연도들 (비어 있으면 전체. 예: ["2024", "2023"], 날짜 없는 사진은 "none")
    bad: { reason: "", items: [], total: 0, reasons: {} },
    sim: { filter: "todo", groups: [], total: 0 },
    cls: { k0: "", k1: "", items: [], total: 0, selected: new Set(), tree: null },
    fin: { items: [], total: 0, bytes: 0, buckets: [], deleteResult: null, classifyResult: null },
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

  // 예상 소요 시간 (스캔 전, 연도 고르기 화면)
  function estimate(sec) {
    if (!sec || sec <= 0) return "";
    if (sec < 50) return "1분 미만";
    if (sec < 3570) return `약 ${Math.max(1, Math.round(sec / 60))}분`;
    const minutes = Math.round(sec / 60);
    return minutes % 60 ? `약 ${Math.floor(minutes / 60)}시간 ${minutes % 60}분` : `약 ${minutes / 60}시간`;
  }

  async function api(path, body) {
    const opts = { headers: { "X-Token": TOKEN } };
    // 연도를 골라 보고 있으면 요청마다 알려 준다: 목록·숫자·삭제·분류가 모두 그 해의 사진만 다룬다
    if (S.years.length) {
      const year = S.years.join(",");
      if (body !== undefined) body = Object.assign({}, body, { year });
      else path += (path.includes("?") ? "&" : "?") + "year=" + encodeURIComponent(year);
    }
    if (body !== undefined) {
      opts.method = "POST";
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetch("/api/" + path, opts);
    } catch (e) {
      throw new Error("프로그램과 연결이 끊겼습니다. 프로그램이 실행 중인지 확인해 주세요. (터미널에서 실행했다면 그 창을, 맥 앱으로 열었다면 앱을 다시 열어 주세요.)");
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
  const yearLabel = (key) => (key === "none" ? "날짜 없음" : `${key}년`);

  // 고른 연도들을 화면의 연도 순서대로 정리한다. 살펴본 연도를 전부 골랐거나 하나도 남지 않았으면 '전체'(빈 목록)다.
  function tidyYears(picked, known) {
    const kept = known.filter((k) => picked.includes(k));
    return kept.length === known.length ? [] : kept;
  }

  // 상태를 새로 읽는다. 보고 있던 연도에 볼 사진이 없어졌으면(모두 지웠거나 다른 곳을 열었으면) 그 연도는 뺀다.
  async function loadStatus() {
    S.status = await api("status");
    const st = S.status;
    const scanning = st.scan.state === "running" || st.scan.state === "choose";  // 스캔이 끝나면 고른 연도를 보여 주려고 그대로 둔다
    if (S.years.length && !scanning) {
      const next = tidyYears(S.years, ((st.source && st.years) || []).map((y) => y.key));
      if (next.join(",") !== S.years.join(",")) {
        S.years = next;
        if (st.source) S.status = await api("status");
      }
    }
    return S.status;
  }

  async function refresh() {
    const st = await loadStatus();
    const view = !st.source ? "welcome" : st.scan.state === "running" ? "scanning" : st.scan.state === "choose" ? "choose" : "main";
    if (view !== S.view) {
      const came = S.view;
      S.view = view;
      render();
      if (came === "scanning" && view === "main" && st.scan.info) toast(st.scan.info);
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
    if (S.view !== "main") S.fin.deleteResult = S.fin.classifyResult = null;  // 스캔이나 연도 고르기를 거치면 지난 실행 결과는 지운다
    if (S.view === "welcome") renderWelcome();
    else if (S.view === "scanning") renderScanning();
    else if (S.view === "choose") renderChoose();
    else renderMain();
    window.scrollTo(0, 0);
  }

  // ---------- 첫 화면 ----------
  function renderWelcome() {
    const st = S.status;
    const ic = st.icloud || {};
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
        <div class="choice wide" id="icloud-card">
        <div class="wide-text">
          <h2>☁️ iCloud 계정</h2>
          <p>맥의 ‘사진’ 앱을 쓰지 않아도, <b>iCloud 사진</b>을 쓰고 있다면 Apple 계정으로 로그인해서 정리할 수 있습니다. 윈도우·리눅스 컴퓨터에서도 됩니다. 여기서 지운 사진은 <b>아이폰에서도 함께 지워지고</b>, ‘최근 삭제된 항목’에 30일 동안 남습니다.</p>
          <p class="note">비밀번호는 Apple 로그인에만 쓰고 저장하지 않습니다. 로그인 상태만 이 컴퓨터에 저장되며 ‘로그아웃’하면 지워집니다. Apple이 공식으로 제공하는 방법이 아니라서(웹 iCloud와 같은 통로) Apple 쪽 변경으로 동작하지 않을 수 있습니다.</p>
        </div>
        <form class="wide-form" id="icloud-form" autocomplete="on">
          ${ic.available ? "" : `<p class="note warn">${esc(ic.note || "이 컴퓨터에서는 사용할 수 없습니다.")}</p>`}
          ${ic.available && ic.saved ? `<button type="button" class="btn primary" id="icloud-resume">${esc(ic.saved)} 계정으로 계속</button>
            <div class="or"><span>또는 다른 계정으로</span></div>` : ""}
          <input class="input" id="icloud-id" type="email" name="username" placeholder="Apple ID (이메일)" autocomplete="username" spellcheck="false" ${ic.available ? "" : "disabled"}>
          <input class="input" id="icloud-pw" type="password" name="password" placeholder="비밀번호" autocomplete="current-password" ${ic.available ? "" : "disabled"}>
          <button class="btn ${ic.available && ic.saved ? "" : "primary"}" id="icloud-login" ${ic.available ? "" : "disabled"}>iCloud 사진 정리하기</button>
          ${ic.available && ic.saved ? `<button type="button" class="linkbtn" id="icloud-forget">저장된 로그인 지우기</button>` : ""}
        </form>
        </div>
      </div>
      ${st.model_ready || !st.use_ai ? "" : `<p class="note" style="margin-top:16px">처음 스캔할 때 사진 내용 분류용 AI 모델(약 335MB)을 한 번 내려받습니다.</p>`}
      ${st.heif ? "" : `<p class="note warn" style="margin-top:12px">HEIC(아이폰 기본 형식) 읽기 모듈이 없어 HEIC 사진은 건너뜁니다. <code>pip install pillow-heif</code></p>`}
      ${recent.length ? `<div class="recent"><h3>최근에 연 폴더</h3>${recent.map((r) => `<button data-recent="${esc(r.path)}">📁 ${esc(r.path)}</button>`).join("")}</div>` : ""}
      <div class="steps">
        <div><b>① 잘못 찍힌 사진</b><span>흐림·손떨림·너무 어두운 사진을 찾아 줍니다.</span></div>
        <div><b>② 비슷한 사진</b><span>연달아 찍은 사진 중 남길 한 장을 고릅니다.</span></div>
        <div><b>③ 분류</b><span>인물·음식·풍경 같은 내용별로, 또는 찍은 기간별로 나눕니다.</span></div>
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

    // iCloud 계정 로그인
    const loginBtn = root.querySelector("#icloud-login");
    const working = (button, text) => { const old = button.textContent; button.disabled = true; button.textContent = text; return () => { button.disabled = false; button.textContent = old; }; };
    root.querySelector("#icloud-form").onsubmit = async (e) => {
      e.preventDefault();
      const id = root.querySelector("#icloud-id"), pw = root.querySelector("#icloud-pw");
      if (!id.value.trim()) { id.focus(); return toast("Apple ID(이메일)를 입력해 주세요.", true); }
      if (!pw.value) { pw.focus(); return toast("비밀번호를 입력해 주세요.", true); }
      const done = working(loginBtn, "로그인하는 중… (최대 1분)");
      try {
        const r = await api("icloud/login", { apple_id: id.value.trim(), password: pw.value });
        pw.value = "";
        if (r.need_code) { done(); if (await askCode(r)) await refresh(); }
        else await refresh();
      } catch (err) { pw.value = ""; done(); fail(err); }
    };
    const resume = root.querySelector("#icloud-resume");
    if (resume) resume.onclick = async () => {
      const done = working(resume, "로그인 상태 확인 중…");
      try { await api("icloud/resume", {}); await refresh(); }
      catch (err) { done(); fail(err); root.querySelector("#icloud-id").focus(); }
    };
    const forget = root.querySelector("#icloud-forget");
    if (forget) forget.onclick = async () => {
      try { await api("icloud/logout", {}); toast("이 컴퓨터에 저장된 iCloud 로그인을 지웠습니다."); S.view = ""; await refresh(); } catch (err) { fail(err); }
    };
  }

  // iCloud 확인 코드 입력 창. 로그인이 끝나면 true.
  function askCode(info) {
    return new Promise((resolve) => {
      const wrap = document.getElementById("modal");
      wrap.innerHTML = "";
      const box = el(`<form class="modal" role="dialog" aria-modal="true">
        <h2>확인 코드 입력</h2>
        <div class="body">
          <p><b>${esc(info.account || "")}</b> 계정의 이중 인증입니다. <span id="code-hint">${esc(info.hint || "")}</span></p>
          <input class="input code" id="code-input" inputmode="numeric" autocomplete="one-time-code" maxlength="7" placeholder="000000" aria-label="확인 코드 6자리">
          <p class="note warn" id="code-error" hidden></p>
        </div>
        <div class="actions">
          <button type="button" class="btn ghost" data-x="resend">코드 다시 받기</button>
          <button type="button" class="btn" data-x="no">취소</button>
          <button class="btn primary" data-x="yes">확인</button>
        </div></form>`);
      wrap.appendChild(box);
      wrap.hidden = false;
      const input = box.querySelector("#code-input");
      const error = box.querySelector("#code-error");
      const say = (text) => { error.textContent = text || ""; error.hidden = !text; };
      const close = (value) => { wrap.hidden = true; wrap.innerHTML = ""; resolve(value); };
      box.onsubmit = async (e) => {
        e.preventDefault();
        const yes = box.querySelector('[data-x="yes"]');
        yes.disabled = true; say("");
        try { await api("icloud/verify", { code: input.value }); close(true); }
        catch (err) { yes.disabled = false; input.value = ""; input.focus(); say(err.message || String(err)); }
      };
      box.querySelector('[data-x="no"]').onclick = async () => { try { await api("icloud/cancel", {}); } catch (e) { /* 이미 닫힘 */ } close(false); };
      box.querySelector('[data-x="resend"]').onclick = async (e) => {
        const b = e.currentTarget; b.disabled = true;
        try { const r = await api("icloud/resend", {}); box.querySelector("#code-hint").textContent = r.hint || ""; say(""); toast("확인 코드를 다시 요청했습니다."); }
        catch (err) { say(err.message || String(err)); }
        b.disabled = false; input.focus();
      };
      input.focus();
    });
  }

  // ---------- 스캔 진행 ----------
  function renderScanning() {
    app.innerHTML = "";
    app.appendChild(el(`<div class="scanning">
      <h1 id="scan-title"></h1>
      <p class="phase" id="scan-phase"></p>
      <div class="bar" id="scan-bar"><i></i></div>
      <p class="numbers" id="scan-numbers"></p>
      <p class="note" id="scan-warning"></p>
      <button class="btn" id="scan-cancel">중지</button>
      <div class="listing" id="scan-listing" hidden>
        <p class="note" id="scan-listing-note"></p>
        <div class="ly-rows" id="scan-listing-rows"></div>
        <button class="btn" id="scan-list-stop" hidden>여기까지만 읽고 연도 고르기</button>
        <p class="note" id="scan-list-stop-note" hidden>필요한 해가 다 읽혔으면 여기서 멈추고 바로 시작할 수 있습니다. 나머지 목록은 나중에 ‘연도 선택 · 다시 스캔’으로 읽습니다.</p>
      </div>
    </div>`));
    document.getElementById("scan-list-stop").onclick = async (e) => {
      e.currentTarget.disabled = true;
      try { await api("scan/list-stop", {}); toast("읽은 데까지만으로 연도별 사진 수와 예상 시간을 계산합니다."); } catch (err) { e.currentTarget.disabled = false; fail(err); }
    };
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
    const preparing = sc.job === "prepare";
    const cloud = (S.status.source || {}).kind === "icloud";
    document.getElementById("scan-title").textContent = preparing ? (cloud && sc.phase === "list" ? "iCloud에서 사진 목록을 받는 중입니다" : "사진 목록을 준비하는 중입니다") : "사진을 살펴보는 중입니다";
    document.getElementById("scan-cancel").hidden = preparing;  // 준비 단계가 끝나면 연도를 고른다
    if (sc.phase === "list") {
      text = cloud ? "연도별 사진 수와 예상 시간을 보여 드리려고 목록을 먼저 읽습니다…" : "사진 목록을 읽는 중…";
      if (sc.total) {   // 전체 개수를 아는 소스 (iCloud): 얼마나 읽었는지와 남은 시간
        pct = sc.done / sc.total;
        detail = `전체 ${num(sc.total)}개 중 ${num(sc.done)}개 읽음` + (sc.eta != null ? ` · ${duration(sc.eta)}` : "");
      } else detail = sc.done ? `${num(sc.done)}장 찾음` : "";
    }
    else if (sc.phase === "dates") {
      text = "찍은 날짜를 읽는 중… (연도별로 나누려고)";
      pct = sc.total ? sc.done / sc.total : null;
      detail = `${num(sc.done)} / ${num(sc.total)}장`;
    } else if (sc.phase === "speed") {
      text = "이 컴퓨터에서 얼마나 걸릴지 재는 중…";
      detail = "사진 몇 장을 미리 분석해 봅니다";
    } else if (sc.phase === "model") {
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
    // 목록을 나눠 받는 동안(iCloud): 지금까지 읽은 연도별 사진 수
    const box = document.getElementById("scan-listing");
    const li = sc.phase === "list" ? sc.listing : null;
    box.hidden = !li;
    if (li) {
      document.getElementById("scan-listing-note").innerHTML = "iCloud는 목록을 100장씩 나눠 주므로 사진이 많으면 몇 분 걸립니다. 지금은 <b>목록만 읽고 있으며</b> 사진을 분석하거나 바꾸지 않습니다. 다 읽으면 연도를 고르는 화면이 나옵니다.";
      document.getElementById("scan-listing-rows").innerHTML = li.years.length
        ? li.years.map((y) => `<div class="ly ${y.key === li.reading ? "reading" : ""}">
            <b>${y.key === "none" ? "날짜 없음" : `${esc(y.key)}년`}</b>
            <span>${num(y.count)}장${y.key === li.reading ? " · 읽는 중…" : ""}</span>
            <small>${li.sec ? (estimate(y.count * li.sec) || "") : ""}</small>
          </div>`).join("")
        : `<p class="note">곧 연도별 사진 수가 나타납니다…</p>`;
      const canStop = !!(li.can_stop && li.years.length);
      document.getElementById("scan-list-stop").hidden = !canStop;
      document.getElementById("scan-list-stop-note").hidden = !canStop;
    }
  }

  // ---------- 연도 고르기 ----------
  function renderChoose() {
    const st = S.status;
    const plan = st.plan || { years: [], speed: {} };
    const sec = Number(plan.speed.sec) || 0;
    const years = plan.years;
    const total = years.reduce((n, y) => n + y.total, 0);
    const pending = years.reduce((n, y) => n + y.pending, 0);
    const seen = ((st.counts || {}).all || {}).total || 0;  // 연도와 상관없이 지금까지 살펴본 사진 수
    const most = Math.max(1, ...years.map((y) => y.pending));
    const label = (y) => yearLabel(y.key);
    const canView = years.some((y) => y.scanned);  // 이미 살펴본 사진이 있는 연도는 다시 골라 함께 보거나, 그 해의 결과만 바로 볼 수 있다
    // 처음 고른 상태: 전부 해도 금방이면 전체, 오래 걸리면 가장 최근 연도만
    const todo = years.filter((y) => y.pending);
    const quick = pending * sec <= 180;
    const first = todo.find((y) => y.key !== "none") || todo[0];
    const checked = new Set(todo.filter((y) => quick || y === first).map((y) => y.key));
    const basis = plan.speed.basis === "scan"
      ? `예상 시간은 이 컴퓨터에서 <b>지난번 스캔에 실제로 걸린 속도</b>(사진 1장에 약 ${sec.toFixed(2)}초)로 계산했습니다.`
      : plan.speed.basis === "sample"
        ? `예상 시간은 방금 사진 ${num(plan.speed.n)}장을 <b>미리 분석해서 잰 속도</b>(사진 1장에 약 ${sec.toFixed(2)}초)로 계산했습니다. 실제로는 조금 다를 수 있습니다.`
        : "예상 시간은 어림값입니다. 스캔을 시작하면 실제 속도로 남은 시간을 보여 줍니다.";
    app.innerHTML = "";
    const root = el(`<div class="choose">
      <h1>어느 해의 사진을 살펴볼까요?</h1>
      <p class="lead">사진 <b>${num(total)}장</b>을 찾았습니다${seen ? ` (이미 살펴본 사진 ${num(seen)}장)` : ""}. 한꺼번에 하면 오래 걸릴 수 있으니 <b>연도를 골라서</b> 살펴보세요. 고르지 않은 연도는 나중에 이어서 할 수 있습니다.${canView ? " <b>이미 살펴본 연도도 함께 체크하면</b> 새로 살펴본 해와 같이 결과를 볼 수 있고, <b>결과 보기</b>를 누르면 그 해의 결과만 바로 봅니다." : ""}</p>
      ${st.scan.warning ? `<div class="banner">⚠️ <span>${esc(st.scan.warning)}</span></div>` : ""}
      <div class="year-tools">
        <button class="btn small" id="yr-all">전체 선택</button>
        <button class="btn small" id="yr-none">모두 해제</button>
        <span class="spacer"></span>
        <span class="note">전체: ${num(pending)}장 · ${estimate(pending * sec) || "곧 끝남"}</span>
      </div>
      <div class="years ${canView ? "has-view" : ""}" id="yr-list">
        ${years.map((y) => `<label class="year ${y.pending ? "" : "finished"}">
          <input type="checkbox" data-year="${esc(y.key)}" ${y.pending || y.scanned ? "" : "disabled"} ${checked.has(y.key) ? "checked" : ""}>
          <span class="yr-name">${label(y)}${plan.partial_year && y.key === plan.partial_year ? `<small class="yr-part">일부만 읽음</small>` : ""}</span>
          <span class="yr-count">${y.pending ? `${num(y.pending)}장` : `${num(y.total)}장`}${y.pending && y.pending < y.total ? `<small>전체 ${num(y.total)}장 중 남은 사진</small>` : ""}</span>
          <span class="yr-bar"><i style="width:${y.pending ? Math.max(2, Math.round((y.pending / most) * 100)) : 0}%"></i></span>
          <span class="yr-time">${y.pending ? (estimate(y.pending * sec) || "곧 끝남") : "살펴봄 ✓"}</span>
          ${canView ? `<span class="yr-view">${y.scanned ? `<button type="button" class="btn small" data-view="${esc(y.key)}" title="${y.key === "none" ? "날짜 없는 사진" : esc(label(y)) + " 사진"} 중 살펴본 ${num(y.scanned)}장의 결과만 봅니다">결과 보기</button>` : ""}</span>` : ""}
        </label>`).join("")}
      </div>
      <div class="choose-foot">
        <div class="sum" id="yr-sum"></div>
        <span class="spacer"></span>
        ${seen ? `<button class="btn ghost" id="yr-skip">지금까지의 결과 보기</button>` : `<button class="btn ghost" id="yr-close">다른 곳 정리하기</button>`}
        <button class="btn primary big" id="yr-start">스캔 시작</button>
      </div>
      <p class="note">${basis}${plan.with_ai === false ? "" : " 사진 내용 분류(AI)까지 포함한 시간입니다."} 스캔하는 동안 이 창을 닫거나 프로그램(터미널 또는 맥 앱)을 끝내지 마세요. 중간에 멈춰도 그때까지 살펴본 사진은 남습니다.</p>
    </div>`);
    app.appendChild(root);
    const boxes = [...root.querySelectorAll("[data-year]")];
    // 이미 살펴본 연도의 결과만 보기
    root.querySelectorAll("[data-view]").forEach((b) => {
      b.onclick = async (e) => {
        e.preventDefault();
        b.disabled = true;
        S.years = [b.dataset.view]; S.tab = "bad";
        try { await api("scan/skip", {}); await refresh(); } catch (err) { fail(err); b.disabled = false; }
      };
    });
    // 고른 연도 = 결과에서 볼 연도. 그중 아직 살펴보지 않은 사진만 새로 스캔하고, 이미 살펴본 사진은 그대로 함께 보여 준다.
    const pickedYears = () => years.filter((y) => { const b = boxes.find((x) => x.dataset.year === y.key); return b && b.checked && !b.disabled; });
    const sync = () => {
      const picked = pickedYears();
      const count = picked.reduce((n, y) => n + y.pending, 0);                 // 새로 스캔할 사진
      const already = picked.reduce((n, y) => n + (y.scanned || 0), 0);        // 이미 살펴본 사진
      root.querySelector("#yr-sum").innerHTML = !picked.length
        ? "살펴볼 연도를 골라 주세요"
        : count
          ? `<b>${num(count)}장</b> 선택 · 예상 <b>${estimate(count * sec) || "곧 끝남"}</b>${already ? `<small>이미 살펴본 ${num(already)}장과 함께 봅니다</small>` : ""}`
          : `이미 살펴본 <b>${num(already)}장</b>의 결과를 봅니다`;
      const start = root.querySelector("#yr-start");
      start.disabled = !picked.length;
      start.textContent = picked.length && !count ? "결과 보기" : "스캔 시작";
      boxes.forEach((b) => b.closest(".year").classList.toggle("picked", b.checked));
    };
    boxes.forEach((b) => { b.onchange = sync; });
    root.querySelector("#yr-all").onclick = () => { boxes.forEach((b) => { if (!b.disabled) b.checked = true; }); sync(); };
    root.querySelector("#yr-none").onclick = () => { boxes.forEach((b) => { b.checked = false; }); sync(); };
    root.querySelector("#yr-start").onclick = async (e) => {
      e.currentTarget.disabled = true;
      const picked = pickedYears();
      const todo = picked.filter((y) => y.pending).map((y) => y.key);
      const before = S.years;
      S.years = picked.map((y) => y.key);  // 스캔이 끝나면 고른 연도들의 결과를 보여 준다 (전부 골랐으면 전체)
      try {
        if (todo.length) await api("scan", { years: todo });
        else await api("scan/skip", {});     // 새로 스캔할 것이 없으면 바로 결과로
        await refresh();
      } catch (err) { S.years = before; fail(err); sync(); }
    };
    const skip = root.querySelector("#yr-skip");
    if (skip) skip.onclick = async () => { S.years = []; try { await api("scan/skip", {}); await refresh(); } catch (e) { fail(e); } };
    const close = root.querySelector("#yr-close");
    if (close) close.onclick = async () => { try { await api("close", {}); await refresh(); } catch (e) { fail(e); } };
    sync();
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
          <span class="source-chip" title="${esc(src.path || src.label)}">${SOURCE_ICON[src.kind] || "📁"} ${esc(src.kind === "folder" ? src.path : src.label)}</span>
          <span class="spacer"></span>
          <button class="btn small ghost" id="btn-errors" hidden></button>
          <button class="btn small" id="btn-rescan" title="새로 추가된 사진을 찾고, 살펴볼 연도를 고릅니다">연도 선택 · 다시 스캔</button>
          <button class="btn small ghost" id="btn-close">다른 곳 정리하기</button>
          ${src.kind === "icloud" ? `<button class="btn small ghost" id="btn-logout" title="Apple에서 로그아웃하고 이 컴퓨터에 저장된 로그인 상태를 지웁니다">로그아웃</button>` : ""}
        </div>
        <div class="yearbar" id="yearbar" hidden></div>
        <div class="tabs" role="tablist">
          ${TABS.map((t, i) => `<button class="tab" role="tab" data-tab="${t.id}"><span class="step">${i + 1}</span>${t.label}<span class="num" data-num="${t.id}"></span></button>`).join("")}
        </div>
      </div></div>
      <div class="content"><div id="banner"></div><div id="pane"></div></div>
    </div>`);
    app.appendChild(root);
    root.querySelectorAll(".tab").forEach((b) => { b.onclick = () => switchTab(b.dataset.tab); });
    const rescan = async () => { try { await api("scan/prepare", {}); await refresh(); } catch (e) { fail(e); } };
    root.querySelector("#btn-rescan").onclick = rescan;
    root.querySelector("#banner").onclick = (e) => { if (e.target.closest("[data-more-years]")) rescan(); };
    root.querySelector("#btn-close").onclick = async () => { try { await api("close", {}); S.tab = "bad"; await refresh(); } catch (e) { fail(e); } };
    root.querySelector("#btn-errors").onclick = showErrors;
    root.querySelector("#yearbar").onclick = (e) => { const chip = e.target.closest("[data-year]"); if (chip) setYear(chip.dataset.year); };
    const logout = root.querySelector("#btn-logout");
    if (logout) logout.onclick = async () => {
      if (!(await dialog({ title: "iCloud에서 로그아웃할까요?", html: "<p>이 컴퓨터에 저장된 로그인 상태를 지웁니다. 지금까지의 분석 결과와 선택은 남아 있어서, 다시 로그인하면 이어서 할 수 있습니다.</p>", confirm: "로그아웃" }))) return;
      try { await api("icloud/logout", {}); S.tab = "bad"; await refresh(); } catch (e) { fail(e); }
    };
    updateCounts();
    const c = st.counts || {};
    if (S.tab === "bad" && !c.bad && c.groups) S.tab = "sim";
    switchTab(S.tab);
  }

  // 결과를 연도별로 보기: 살펴본 사진이 있는 연도가 둘 이상이면 위쪽에 연도 칩을 보여 준다.
  // 연도 칩은 누를 때마다 켜지고 꺼져서 여러 해를 함께 볼 수 있다. 하나도 켜지 않은 것이 '전체'.
  function renderYearBar() {
    const bar = document.getElementById("yearbar");
    if (!bar) return;
    const years = (S.status && S.status.years) || [];
    bar.hidden = years.length < 2;
    if (bar.hidden) { bar.innerHTML = ""; return; }
    const all = years.reduce((n, y) => n + y.count, 0);
    const on = (key) => (key === "" ? !S.years.length : S.years.includes(key));
    const chip = (key, label, count) => `<button class="chip ${on(key) ? "active" : ""}" data-year="${esc(key)}" aria-pressed="${on(key)}">${label} <b>${num(count)}</b></button>`;
    bar.innerHTML = `<span class="yb-label">연도별로 보기</span><div class="chips">${chip("", "전체", all)}${years.map((y) => chip(y.key, yearLabel(y.key), y.count)).join("")}</div>`
      + (years.length > 2 ? `<span class="yb-hint">여러 해를 함께 고를 수 있습니다</span>` : "");
    const active = bar.querySelector(".chip.active");
    if (active && active.scrollIntoView) active.scrollIntoView({ block: "nearest", inline: "nearest" });
  }

  // 연도 칩을 눌렀다: '전체'는 모두 끄고, 연도는 켜져 있으면 끄고 꺼져 있으면 켠다
  async function setYear(key) {
    const known = ((S.status && S.status.years) || []).map((y) => y.key);
    const next = key === "" ? [] : tidyYears(S.years.includes(key) ? S.years.filter((k) => k !== key) : S.years.concat(key), known);
    if (next.join(",") === S.years.join(",")) return;
    S.years = next;
    S.bad.reason = "";
    S.fin.deleteResult = S.fin.classifyResult = null;  // 다른 연도에서 한 일의 결과는 보여 주지 않는다
    try { await refresh(); } catch (e) { return fail(e); }
    if (S.view !== "main") return;
    switchTab(S.tab);
    window.scrollTo(0, 0);
  }

  function updateCounts(counts) {
    if (counts) S.status.counts = counts;
    renderYearBar();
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
      const pendingAll = c.all ? c.all.pending : c.pending;  // 연도를 골라 보고 있어도 전체에서 남은 수를 알려 준다
      const parts = [];
      if (sc.state === "error") parts.push(`스캔 중 오류가 발생했습니다: ${esc(sc.message)}`);
      if (sc.warning) parts.push(esc(sc.warning));
      if (S.status.source && S.status.source.limited) parts.push("사진 앱에서 ‘선택한 사진만’ 접근하도록 허용되어 있어 일부 사진만 보입니다.");
      banner.innerHTML = (parts.length ? `<div class="banner">⚠️ <span>${parts.join("<br>")}</span></div>` : "")
        + (pendingAll ? `<div class="banner info">🗓 <span>아직 살펴보지 않은 사진이 <b>${num(pendingAll)}장</b> 있습니다. 여기에는 살펴본 사진만 보입니다.</span><span class="spacer"></span><button class="btn small" data-more-years>연도 골라서 더 살펴보기</button></div>` : "");
    }
  }

  async function showErrors() {
    try {
      const r = await api("errors");
      await dialog({
        title: `읽지 못한 파일 ${num(r.total)}개`,
        html: `<p>${(S.status.source || {}).kind === "photos"
          ? `사진 앱에서 불러오지 못한 사진입니다. 이 사진들은 건드리지 않습니다. 대부분이 여기에 있다면 터미널에서 <code>${esc(S.status.doctor || "./run.sh doctor")}</code> 를 실행해 원인을 확인해 주세요.`
          : (S.status.source || {}).kind === "icloud"
            ? "iCloud에서 받지 못한 사진입니다. 이 사진들은 건드리지 않습니다. ‘연도 선택 · 다시 스캔’을 누르면 다시 받아 봅니다."
          : "손상되었거나 지원하지 않는 형식의 파일입니다. 이 파일들은 건드리지 않습니다."}</p><div class="list">${r.items.map((i) => `<div><b>${esc(i.name)}</b> — ${esc(i.reason)}</div>`).join("")}</div>`,
        confirm: "닫기", cancel: false,
      });
    } catch (e) { fail(e); }
  }

  let paneTurn = 0;
  let paneQueue = Promise.resolve();
  function switchTab(tab) {
    S.tab = tab;
    document.querySelectorAll(".tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
      b.setAttribute("aria-selected", b.dataset.tab === tab ? "true" : "false");
    });
    // 탭이나 연도를 빠르게 바꿔도 목록이 섞이지 않게, 한 번에 하나씩 그리고 그사이 밀린 것은 마지막 것만 그린다
    const turn = ++paneTurn;
    paneQueue = paneQueue.then(() => {
      const pane = document.getElementById("pane");
      if (turn !== paneTurn || !pane) return null;
      pane.innerHTML = "";
      return ({ bad: renderBad, sim: renderSim, cls: renderCls, fin: renderFin })[tab](pane);
    }).catch(fail);  // 하나가 실패해도 다음 그리기는 이어진다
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
  const SOURCE_ICON = { photos: "📷", icloud: "☁️", folder: "📁" };

  // 오래 걸리는 작업(iCloud는 한 장씩 처리)의 진행을 버튼에 보여 준다. 돌려주는 함수를 부르면 멈춘다.
  function watchProgress(btn, label) {
    const timer = setInterval(async () => {
      try {
        const p = (await api("status")).progress;
        if (p && p.total) btn.textContent = `${label} ${num(p.done)} / ${num(p.total)}`;
      } catch (e) { /* 다음에 다시 */ }
    }, 1500);
    return () => clearInterval(timer);
  }
  const DELETE_BADGE = `<span class="badge del">삭제 예정</span>`;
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
  // 묶음에서 지금 '남김'으로 정해진 사진들 (아직 정하지 않은 사진은 빼고)
  function keptIds(g) {
    return g.items.filter((i) => (g.resolved || i.explicit) && i.state === "keep").map((i) => i.id);
  }
  function groupHtml(g) {
    const first = g.items[0] || {};
    const kept = keptIds(g).length;
    const noneKept = g.resolved && !kept;
    const status = !g.resolved ? "고르는 중" : noneKept ? `모두 삭제 · ${g.items.length}장` : `${kept}장 남김 · ${g.items.length - kept}장 삭제`;
    return `<section class="group ${g.resolved ? "resolved" : ""} ${noneKept ? "none-kept" : ""}" data-group="${g.id}">
      <div class="group-head">
        <h3>${esc(when(first.taken))}</h3><span class="meta">${g.items.length}장</span>
        <span class="status">${status}</span>
        <span class="spacer"></span>
        <button class="btn small" data-act="recommended" title="가장 선명한 사진 한 장만 남깁니다">추천 사진만 남기기</button>
        <button class="btn small" data-act="keep_all">모두 남기기</button>
        <button class="btn small" data-act="delete_all" title="이 묶음의 사진을 한 장도 남기지 않습니다">모두 삭제</button>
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
      <p class="hint"><b>남길 사진을 누르세요.</b> 나머지는 삭제 예정이 됩니다. <b>누를 때마다 남김/삭제가 바뀌므로</b> 여러 장을 남기거나 모두 지울 수도 있습니다. ⤢ 를 누르면 크게 보면서 ← → 로 비교할 수 있습니다.</p>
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
      // 누를 때마다 그 사진의 남김/삭제가 바뀐다. 아직 고르지 않은 묶음에서는 처음 누른 사진만 남는다.
      // ⌘(또는 Ctrl)을 누른 채 클릭하면 여러 장을 남겼더라도 그 사진 한 장만 남긴다.
      // 마지막으로 남긴 사진까지 빼면 그 묶음은 한 장도 남기지 않는다(모두 삭제).
      let keep;
      if (e.metaKey || e.ctrlKey) {
        keep = [id];
      } else {
        const current = new Set(keptIds(g));
        if (current.has(id)) current.delete(id); else current.add(id);
        keep = [...current];
      }
      applyGroup(g, keep.length ? { action: "keep", keep } : { action: "delete_all" }).catch(fail);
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
  const DIM_WORD = { content: "분류", period: "기간" };

  async function renderCls(pane) {
    const C = S.cls;
    C.selected = new Set();
    C.items = [];
    const tree = C.tree = await api("buckets");
    const cfg = S.status.classify;
    const [dim0, dim1] = tree.dims;
    const usesPeriod = tree.dims.includes("period");
    let cur = tree.nav.find((n) => n.key === C.k0 && n.count);
    if (!cur) { cur = tree.nav.find((n) => n.count); C.k0 = cur ? cur.key : ""; C.k1 = ""; }
    if (C.k1 && !(cur && cur.sub.some((s) => s.key === C.k1))) C.k1 = "";
    const load = async () => {
      const r = await api(`items?k0=${encodeURIComponent(C.k0)}&k1=${encodeURIComponent(C.k1)}&offset=${C.items.length}&limit=${PAGE}`);
      C.total = r.total;
      return r.items;
    };
    if (C.k0) C.items = await load();
    const hasAi = S.status.counts.has_ai;
    const usesContent = tree.dims.includes("content");
    const clsCard = (item) => `<div class="card ${item.state === "delete" ? "delete" : ""}" data-id="${item.id}" title="${esc(item.name)} · ${esc(when(item.taken))}">
        <img loading="lazy" decoding="async" src="${thumb(item.id)}" alt="">
        <button class="zoom" data-zoom title="크게 보기" aria-label="크게 보기">⤢</button>
        <span class="tick">✓</span>
        <div class="badges">${item.state === "delete" ? DELETE_BADGE : ""}</div>
      </div>`;
    const options = (map, selected) => Object.entries(map).map(([k, v]) => `<option value="${k}" ${selected === k ? "selected" : ""}>${esc(v)}</option>`).join("");
    const hint = (dim0 === "period"
      ? "사진을 눌러서 선택하면 아래에서 <b>다른 기간으로 옮기거나 삭제 예정으로</b> 표시할 수 있습니다."
      : "사진을 눌러서 선택하면 아래에서 <b>다른 분류로 옮기거나 삭제 예정으로</b> 표시할 수 있습니다.")
      + " 실제 삭제는 ‘정리 실행’ 탭에서 한 번 더 확인하고 합니다.";
    const here = () => { // 지금 보고 있는 목록(분류 또는 그 안의 작은 분류)의 사진 수
      const top = C.tree.nav.find((n) => n.key === C.k0);
      const node = top && C.k1 ? top.sub.find((s) => s.key === C.k1) : top;
      return node ? { label: node.label, count: node.count, del: node.count - node.keep } : { label: "", count: 0, del: 0 };
    };
    pane.innerHTML = `${hasAi || !usesContent ? "" : `<div class="banner">ℹ️ <span>AI 모델 없이 스캔되어 스크린샷·셀카 외에는 ‘기타’로 분류되었습니다. 인터넷에 연결한 뒤 ‘다시 스캔’을 누르면 내용별로 분류합니다.</span></div>`}
      <div class="toolbar">
        <label class="field">분류 방법
          <select class="select" id="cls-scheme">${options(S.options.schemes, cfg.scheme)}</select></label>
        ${usesPeriod ? `<label class="field">기간 단위
          <select class="select" id="cls-unit">${options(S.options.units, cfg.unit)}</select></label>
        <button class="btn small" id="cls-periods">📌 기간 직접 정하기${cfg.custom.length ? ` <b>${num(cfg.custom.length)}</b>` : ""}</button>` : ""}
      </div>
      <p class="hint">${usesPeriod
        ? "사진을 <b>찍은 날짜</b>로 나눕니다. 여행·행사처럼 따로 모으고 싶은 날은 ‘기간 직접 정하기’에서 이름을 붙이세요."
        : "사진에 찍힌 <b>내용</b>으로 나눕니다. 찍은 시기별로 나누려면 ‘분류 방법’을 바꾸세요."}
        폴더·앨범으로 실제로 나누는 것은 ‘정리 실행’ 탭에서 합니다.</p>
      <div class="split">
        <nav class="catlist">${tree.nav.map((n) => `<button class="cat ${n.key === C.k0 ? "active" : ""} ${n.count ? "" : "zero"}" data-k0="${esc(n.key)}" title="${esc(n.detail || n.label)}">
            <span>${n.icon}</span><span class="cat-label">${esc(n.label)}${n.detail ? `<small>${esc(n.detail)}</small>` : ""}</span><span class="n">${num(n.count)}</span></button>`).join("")}</nav>
        <div>
          ${dim1 && cur ? `<div class="chips" id="cls-sub">
            <button class="chip ${C.k1 === "" ? "active" : ""}" data-k1="">전체 <b>${num(cur.count)}</b></button>
            ${cur.sub.map((s) => `<button class="chip ${C.k1 === s.key ? "active" : ""}" data-k1="${esc(s.key)}">${s.icon} ${esc(s.label)} <b>${num(s.count)}</b></button>`).join("")}
          </div>` : ""}
          <p class="hint">${hint}</p>
          ${C.items.length ? `<div class="cls-head">
            <span id="cls-summary"></span><span class="spacer"></span>
            <button class="btn small" id="cls-del-all" title="이 목록의 사진을 모두 삭제 예정으로 표시합니다">이 목록 모두 삭제 예정으로</button>
            <button class="btn small ghost" id="cls-keep-all" title="이 목록의 사진을 모두 남깁니다">모두 남기기</button>
          </div>` : ""}
          <div class="grid" id="cls-grid">${C.items.map(clsCard).join("")}</div>
          ${C.items.length ? "" : `<div class="empty"><h2>${tree.nav.some((n) => n.count) ? "여기에는 사진이 없습니다" : "분류할 사진이 없습니다"}</h2></div>`}
          <div id="cls-more"></div>
          <div class="selbar" id="selbar" hidden>
            <span id="sel-count"></span>
            <select id="sel-target">${tree.targets.filter((t) => t.key !== C.k0).map((t) => `<option value="${esc(t.key)}">${t.icon} ${esc(t.label)}</option>`).join("")}
              <option value="">↩︎ 자동 분류로 되돌리기</option></select>
            <button class="btn small" id="sel-move">이 ${DIM_WORD[dim0]}${dim0 === "period" ? "으" : ""}로 옮기기</button>
            <span class="sep"></span>
            <button class="btn small del" id="sel-delete">삭제 예정으로</button>
            <button class="btn small" id="sel-keep">남기기</button>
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
    const summary = () => {
      const node = pane.querySelector("#cls-summary");
      if (!node) return;
      const h = here();
      node.innerHTML = `${esc(h.label)} <b>${num(h.count)}장</b>` + (h.del ? ` · <span class="del">삭제 예정 ${num(h.del)}장</span>` : "");
      pane.querySelector("#cls-del-all").disabled = h.del === h.count;
    };
    const paint = (item) => { // 남김/삭제 표시를 카드에 반영
      const card = grid.querySelector(`.card[data-id="${item.id}"]`);
      if (!card) return;
      card.classList.toggle("delete", item.state === "delete");
      card.querySelector(".badges").innerHTML = item.state === "delete" ? DELETE_BADGE : "";
    };
    const recount = async () => { C.tree = await api("buckets"); summary(); };
    summary();
    grid.onclick = (e) => {
      const card = e.target.closest(".card");
      if (!card) return;
      const id = Number(card.dataset.id);
      if (e.target.closest("[data-zoom]")) return openLightbox(C.items, C.items.findIndex((i) => i.id === id), { onChange: (it) => { paint(it); recount().catch(fail); } });
      if (C.selected.has(id)) C.selected.delete(id); else C.selected.add(id);
      card.classList.toggle("selected", C.selected.has(id));
      syncSel();
    };
    pane.querySelectorAll("[data-k0]").forEach((b) => { b.onclick = () => { C.k0 = b.dataset.k0; C.k1 = ""; switchTab("cls"); }; });
    pane.querySelectorAll("[data-k1]").forEach((b) => { b.onclick = () => { C.k1 = b.dataset.k1; switchTab("cls"); }; });
    const clearSel = () => { C.selected.clear(); grid.querySelectorAll(".selected").forEach((n) => n.classList.remove("selected")); syncSel(); };
    pane.querySelector("#sel-clear").onclick = clearSel;
    const decideSelected = async (decision) => {
      try {
        const picked = C.items.filter((i) => C.selected.has(i.id));
        await setDecision(picked, decision);
        picked.forEach(paint);
        clearSel();
        await recount();
        toast(decision === "delete"
          ? `${num(picked.length)}장을 삭제 예정으로 표시했습니다. 실제 삭제는 ‘정리 실행’ 탭에서 합니다.`
          : `${num(picked.length)}장을 남기기로 표시했습니다.`);
      } catch (e) { fail(e); }
    };
    pane.querySelector("#sel-delete").onclick = () => decideSelected("delete");
    pane.querySelector("#sel-keep").onclick = () => decideSelected("keep");
    const decideAll = async (decision) => {
      try {
        const h = here();
        if (decision === "delete" && !(await dialog({
          title: `‘${h.label}’의 사진 ${num(h.count)}장을 모두 삭제 예정으로 표시할까요?`,
          html: "<p>지금 바로 지워지지는 않습니다. ‘정리 실행’ 탭에서 한 번 더 확인한 뒤에 지웁니다. 남기고 싶은 사진은 다시 눌러서 ‘남기기’로 바꿀 수 있습니다.</p>",
          confirm: "모두 삭제 예정으로", danger: true,
        }))) return;
        const r = await api("decide-bucket", { k0: C.k0, k1: C.k1, decision });
        updateCounts(r.counts);
        toast(decision === "delete" ? `${num(r.changed)}장을 삭제 예정으로 표시했습니다.` : `${num(r.changed)}장을 남기기로 표시했습니다.`);
        switchTab("cls");
      } catch (e) { fail(e); }
    };
    const delAll = pane.querySelector("#cls-del-all");
    if (delAll) {
      delAll.onclick = () => decideAll("delete");
      pane.querySelector("#cls-keep-all").onclick = () => decideAll("keep");
    }
    pane.querySelector("#sel-move").onclick = async () => {
      try {
        const target = pane.querySelector("#sel-target").value;
        const n = C.selected.size;
        await api("assign", { ids: [...C.selected], dim: dim0, key: target });
        toast(target ? `${num(n)}장을 옮겼습니다.` : `${num(n)}장을 자동 분류로 되돌렸습니다.`);
        switchTab("cls");
      } catch (e) { fail(e); }
    };
    const change = async (payload) => {
      try { S.status = await api("classify", payload); C.k0 = ""; C.k1 = ""; switchTab("cls"); } catch (e) { fail(e); switchTab("cls"); }
    };
    pane.querySelector("#cls-scheme").onchange = (e) => change({ scheme: e.target.value });
    const unit = pane.querySelector("#cls-unit");
    if (unit) unit.onchange = (e) => change({ unit: e.target.value });
    const editor = pane.querySelector("#cls-periods");
    if (editor) editor.onclick = () => openPeriodEditor(() => switchTab("cls")).catch(fail);
  }

  // ---------- 기간 직접 정하기 ----------
  async function openPeriodEditor(onClose) {
    const wrap = document.getElementById("modal");
    let data = await api("periods");
    const form = { name: "", start: "", end: "" };
    const box = el(`<div class="modal wide" role="dialog" aria-modal="true">
      <h2>기간 직접 정하기</h2>
      <div class="body">
        <p>여행·행사처럼 따로 모으고 싶은 날에 이름을 붙이세요. 그 기간에 찍은 사진은 <b>그 이름의 폴더(앨범)</b>로 분류됩니다. 나머지 사진은 ‘기간 단위’대로 나뉩니다.</p>
        <div class="period-form">
          <input class="input" id="pe-name" maxlength="60" placeholder="이름 (예: 제주도 여행)" autocomplete="off">
          <input class="input date" type="date" id="pe-start" aria-label="시작하는 날">
          <span>~</span>
          <input class="input date" type="date" id="pe-end" aria-label="끝나는 날">
          <button class="btn primary" id="pe-add">추가</button>
        </div>
        <p class="note" id="pe-range"></p>
        <h3>내가 정한 기간 <span id="pe-count"></span></h3>
        <div id="pe-rows"></div>
        <div id="pe-sugg"></div>
      </div>
      <div class="actions"><button class="btn primary" data-close>완료</button></div>
    </div>`);
    wrap.innerHTML = "";
    wrap.appendChild(box);
    wrap.hidden = false;
    const $ = (sel) => box.querySelector(sel);
    const current = () => S.status.classify.custom.map((c) => ({ id: c.id, name: c.name, start: c.start, end: c.end }));

    const drawRows = () => {
      $("#pe-count").textContent = data.custom.length ? `${num(data.custom.length)}개` : "";
      $("#pe-rows").innerHTML = data.custom.length
        ? data.custom.map((c) => `<div class="period-row" data-id="${esc(c.id)}">
            <input class="input" data-f="name" maxlength="60" value="${esc(c.name)}" aria-label="이름">
            <input class="input date" type="date" data-f="start" value="${esc(c.start)}" aria-label="시작하는 날">
            <span>~</span>
            <input class="input date" type="date" data-f="end" value="${esc(c.end)}" aria-label="끝나는 날">
            <span class="n" data-n>${num(c.count)}장</span>
            <button class="btn small ghost" data-del title="이 기간을 지웁니다 (사진은 지워지지 않습니다)">지우기</button>
          </div>`).join("")
        : `<p class="note">아직 정한 기간이 없습니다. 위에 이름과 날짜를 넣고 ‘추가’를 누르세요.</p>`;
    };
    const drawCounts = () => {
      data.custom.forEach((c) => {
        const n = box.querySelector(`.period-row[data-id="${c.id}"] [data-n]`);
        if (n) n.textContent = `${num(c.count)}장`;
      });
    };
    const drawSuggestions = () => {
      $("#pe-range").textContent = data.first
        ? `사진이 있는 날짜: ${data.first} ~ ${data.last}` + (data.undated ? ` · 날짜를 알 수 없는 사진 ${num(data.undated)}장` : "")
        : "";
      $("#pe-sugg").innerHTML = data.suggestions.length
        ? `<h3>사진을 많이 찍은 날 <small>누르면 위 칸에 날짜가 채워집니다</small></h3>
          <div class="suggest-list">${data.suggestions.map((s) => `<button class="suggest" data-start="${s.start}" data-end="${s.end}">
            <span class="thumbs">${s.samples.map((id) => `<img loading="lazy" src="${thumb(id)}" alt="">`).join("")}</span>
            <span class="what"><b>${esc(s.label)}</b><span>${num(s.count)}장</span></span></button>`).join("")}</div>`
        : "";
    };
    const save = async (next) => {
      try {
        S.status = await api("classify", { custom: next });
        data = await api("periods");
        return true;
      } catch (e) { fail(e); return false; }
    };
    const close = () => {
      wrap.hidden = true; wrap.innerHTML = ""; wrap.onclick = null;
      document.removeEventListener("keydown", onKey, true);
      if (onClose) onClose();
    };
    const onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); close(); } };
    document.addEventListener("keydown", onKey, true);

    const add = async () => {
      form.name = $("#pe-name").value.trim(); form.start = $("#pe-start").value; form.end = $("#pe-end").value || form.start;
      if (!form.name) { $("#pe-name").focus(); return toast("기간 이름을 입력해 주세요.", true); }
      if (!form.start) { $("#pe-start").focus(); return toast("시작하는 날을 선택해 주세요.", true); }
      if (form.end < form.start) [form.start, form.end] = [form.end, form.start];
      if (await save(current().concat([{ name: form.name, start: form.start, end: form.end }]))) {
        $("#pe-name").value = ""; $("#pe-start").value = ""; $("#pe-end").value = "";
        drawRows(); drawSuggestions();
        $("#pe-name").focus();
      }
    };
    $("#pe-add").onclick = add;
    $("#pe-name").onkeydown = (e) => { if (e.key === "Enter") add(); };
    $("#pe-start").onchange = () => { if (!$("#pe-end").value || $("#pe-end").value < $("#pe-start").value) $("#pe-end").value = $("#pe-start").value; };

    $("#pe-rows").onchange = async (e) => {
      const row = e.target.closest(".period-row");
      if (!row) return;
      const get = (f) => row.querySelector(`[data-f="${f}"]`);
      // 시작과 끝이 뒤집히면 방금 고친 쪽에 맞춘다
      if (get("start").value && get("end").value && get("end").value < get("start").value) {
        if (e.target.dataset.f === "start") get("end").value = get("start").value; else get("start").value = get("end").value;
      }
      const next = current().map((c) => (c.id === row.dataset.id ? { id: c.id, name: get("name").value, start: get("start").value, end: get("end").value } : c));
      if (await save(next)) { drawCounts(); drawSuggestions(); } else { drawRows(); }
    };
    wrap.onclick = async (e) => {
      if (e.target === wrap || e.target.closest("[data-close]")) return close();
      const del = e.target.closest("[data-del]");
      if (del) {
        const id = del.closest(".period-row").dataset.id;
        if (await save(current().filter((c) => c.id !== id))) { drawRows(); drawSuggestions(); }
        return;
      }
      const sug = e.target.closest(".suggest");
      if (sug) {
        $("#pe-start").value = sug.dataset.start; $("#pe-end").value = sug.dataset.end;
        $("#pe-name").focus();
        $("#pe-name").scrollIntoView({ block: "nearest" });
      }
    };
    drawRows(); drawSuggestions();
    $("#pe-name").focus();
  }

  // ---------- ④ 정리 실행 ----------
  async function renderFin(pane) {
    const F = S.fin;
    F.items = [];
    const st = S.status;
    const src = st.source;
    const isPhotos = !!src.albums;                 // 분류를 앨범으로 만드는 소스 (사진 앱, iCloud)
    const isCloud = src.kind === "icloud";
    const lib = isCloud ? "iCloud 사진" : "사진 앱";
    const load = async () => {
      const r = await api(`items?state=delete&offset=${F.items.length}&limit=${PAGE}`);
      F.total = r.total; F.bytes = r.bytes;
      return r.items;
    };
    F.items = await load();
    const tree = await api("buckets");
    // 분류 방법대로 실제로 만들어질 폴더(앨범) 목록
    F.buckets = [];
    tree.nav.forEach((n) => {
      if (tree.dims.length === 1) { if (n.keep) F.buckets.push({ id: n.key, label: n.label, short: n.label, icon: n.icon, keep: n.keep, rest: n.key === "rest", group: "" }); }
      else n.sub.forEach((s) => { if (s.keep) F.buckets.push({ id: n.key + "|" + s.key, label: `${n.label} · ${s.label}`, short: s.label, icon: s.icon, keep: s.keep, rest: n.key === "rest" || s.key === "rest", group: n.key }); });
    });
    const check = (x) => `<label title="${esc(x.label)}"><input type="checkbox" data-bucket="${esc(x.id)}" data-in="${esc(x.group)}" ${x.rest ? "" : "checked"}><span class="cc-label">${x.icon} ${esc(x.short)}</span><span class="n">${num(x.keep)}</span></label>`;
    // 기준이 둘이면 첫째 기준(예: 기간)별로 묶어서 보여 준다
    const checks = tree.dims.length === 1
      ? `<div class="catchecks">${F.buckets.map(check).join("")}</div>`
      : tree.nav.filter((n) => n.keep).map((n) => `<div class="cc-group">
          <label class="cc-head"><input type="checkbox" data-group="${esc(n.key)}"><span class="cc-label">${n.icon} ${esc(n.label)}</span><span class="n">${num(n.keep)}</span></label>
          <div class="catchecks">${F.buckets.filter((x) => x.group === n.key).map(check).join("")}</div>
        </div>`).join("");
    const c = st.counts;
    // 연도를 골라 보고 있으면 그 해의 사진만 지우고 분류한다. 그 사실을 버튼과 확인 창에 분명히 적는다.
    const scopeName = !S.years.length ? ""
      : S.years.length === 1 ? (S.years[0] === "none" ? "날짜 없는 사진" : `${S.years[0]}년 사진`)
        : S.years.length <= 3 ? `${S.years.map(yearLabel).join("·")} 사진`
          : `고른 ${num(S.years.length)}개 연도의 사진`;
    const others = S.years.length ? Math.max(0, ((c.all || {}).to_delete || 0) - c.to_delete) : 0;
    const keepTotal = F.buckets.reduce((a, x) => a + x.keep, 0);
    const usesPeriod = tree.dims.includes("period");
    const method = S.options.schemes[tree.scheme] + (usesPeriod ? ` · ${S.options.units[tree.unit]}` : "");
    const place = isPhotos ? "앨범" : "폴더";
    const miniCard = (item) => `<div class="card delete" data-id="${item.id}" title="${esc(item.name)} — 누르면 남깁니다">
      <img loading="lazy" decoding="async" src="${thumb(item.id)}" alt=""><button class="zoom" data-zoom title="크게 보기" aria-label="크게 보기">⤢</button></div>`;
    const delResult = F.deleteResult;
    const clsResult = F.classifyResult;
    pane.innerHTML = `<div class="panels">
      <section class="panel">
        <h2>🗑 삭제</h2>
        <p class="sub">${isCloud
          ? "iCloud 사진의 <b>‘최근 삭제된 항목’</b>으로 옮깁니다. 30일 안에는 되살릴 수 있습니다. <b>아이폰·아이패드에서도 함께 지워집니다.</b> 한 장씩 처리하므로 많으면 시간이 걸립니다."
          : isPhotos
          ? "사진 앱의 <b>‘최근 삭제된 항목’</b>으로 옮깁니다. 30일 안에는 되살릴 수 있습니다. iCloud 사진을 쓰면 아이폰에서도 함께 지워집니다."
          : "맥의 <b>휴지통</b>으로 옮깁니다. 휴지통을 비우기 전까지는 되살릴 수 있습니다."}</p>
        ${scopeName ? `<p class="scope">📅 <span>지금은 <b>${scopeName}</b>만 보고 있습니다. 여기서 삭제하면 이 중 삭제 예정인 사진만 지웁니다.${others ? ` 다른 연도의 삭제 예정 <b>${num(others)}장</b>은 그대로 남습니다. 한꺼번에 지우려면 위에서 ‘전체’를 고르세요.` : ""}</span></p>` : ""}
        <div class="bigstat"><b id="fin-n">${num(F.total)}</b><span>장 · <span id="fin-bytes">${bytes(F.bytes)}</span></span></div>
        ${c.groups_unresolved ? `<p class="note">아직 고르지 않은 비슷한 사진 묶음이 ${num(c.groups_unresolved)}개 있습니다. 그 사진들은 그대로 남습니다.</p>` : ""}
        ${delResult ? `<div class="result ${delResult.failed_count ? "bad" : ""}">${esc(delResult.text)}</div>` : ""}
        <div class="actions">
          <button class="btn danger big" id="fin-delete" ${F.total ? "" : "disabled"}>${F.total ? `${scopeName ? scopeName + " " : ""}${num(F.total)}장 삭제하기` : "삭제할 사진이 없습니다"}</button>
          ${isPhotos && F.total ? `<button class="btn" id="fin-album" title="지우지 않고 ${lib}의 앨범에 모아 두기만 합니다">지우지 않고 ‘삭제 후보’ 앨범에 모으기</button>` : ""}
        </div>
        ${F.total ? `<p class="hint" style="margin:14px 0 0">아래는 삭제될 사진입니다. 남기고 싶은 사진은 눌러서 빼세요.</p>` : ""}
        <div class="mini-grid" id="fin-grid">${F.items.map(miniCard).join("")}</div>
        <div id="fin-more"></div>
      </section>
      <section class="panel">
        <h2>🗂 분류 적용</h2>
        <p class="sub">${isPhotos
          ? `남길 사진을 ${lib}의 <b>‘정리 · 이름’ 앨범</b>에 넣습니다. 사진 자체는 그대로이며, 앨범은 언제든 지울 수 있습니다.${isCloud ? " 한 장씩 넣으므로 많으면 시간이 걸립니다." : ""}`
          : "남길 사진을 아래 <b>이름의 폴더</b>로 나눠 담습니다. (삭제 예정 사진은 제외)"}</p>
        ${scopeName ? `<p class="scope">📅 <span>지금은 <b>${scopeName}</b>만 보고 있습니다. 여기서 적용하면 이 사진들만 분류합니다.</span></p>` : ""}
        <p class="method">분류 방법: <b>${esc(method)}</b> <button class="linkbtn" id="fin-method">바꾸기</button></p>
        <div class="bigstat"><b id="fin-sel-n">${num(keepTotal)}</b><span>장 · <span id="fin-sel-b">${F.buckets.length}</span>개 ${place}</span></div>
        ${F.buckets.length > 6 ? `<div class="checktools"><button class="linkbtn" data-checkall="1">모두 선택</button><button class="linkbtn" data-checkall="0">모두 해제</button></div>` : ""}
        <div class="cc-scroll" id="fin-checks">${checks}</div>
        ${F.buckets.some((x) => x.rest) ? `<p class="note" style="margin-top:8px">‘그 외 기간’은 직접 정한 기간에 들지 않는 사진입니다. 체크하면 그 사진들도 ‘그 외 기간’ ${place}에 모읍니다.</p>` : ""}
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
      const whole = S.status.counts.groups_none_kept || 0;  // 한 장도 남기지 않는 비슷한 사진 묶음
      const wholeNote = whole ? `<p><b>비슷한 사진 ${num(whole)}묶음은 한 장도 남기지 않고 모두 지웁니다.</b> 의도한 것이 아니라면 ‘비슷한 사진’ 탭에서 남길 사진을 골라 주세요.</p>` : "";
      const ok = await dialog({
        title: `${scopeName || "사진"} ${num(n)}장을 삭제할까요?`,
        html: (scopeName ? `<p>지금 보고 있는 <b>${scopeName}</b>만 지웁니다. 다른 연도의 사진은 건드리지 않습니다.</p>` : "") + wholeNote + (isCloud
          ? `<ul><li>iCloud 사진의 ‘최근 삭제된 항목’으로 이동합니다 (30일 보관).</li><li><b>아이폰·아이패드 등 같은 계정의 모든 기기에서 지워집니다.</b></li><li>한 장씩 처리하므로 많으면 몇 분 걸립니다. 버튼에 진행 상황이 나오니 끝날 때까지 이 창을 닫지 마세요.</li></ul>`
          : isPhotos
          ? "<ul><li>사진 앱의 ‘최근 삭제된 항목’으로 이동합니다 (30일 보관).</li><li>iCloud 사진을 쓰고 있다면 <b>아이폰에서도 지워집니다.</b></li><li>이어서 macOS가 한 번 더 확인 창을 띄웁니다.</li></ul>"
          : "<ul><li>맥의 휴지통으로 이동합니다.</li><li>라이브 포토의 짝 영상(.MOV)도 함께 이동합니다.</li><li>휴지통에서 ‘되돌려 놓기’로 복구할 수 있습니다.</li></ul>"),
        confirm: `${num(n)}장 삭제`, danger: true,
      });
      if (!ok) return;
      const btn = e.currentTarget || pane.querySelector("#fin-delete");
      btn.disabled = true; btn.textContent = "삭제하는 중…";
      const stop = watchProgress(btn, "삭제하는 중…");
      try {
        const r = await api("apply/delete", { expected: n }).finally(stop);
        let text = `${num(r.deleted)}장을 삭제했습니다 (${bytes(r.bytes)} 확보).`;
        if (r.sidecars) text += ` 라이브 포토 영상 ${num(r.sidecars)}개 포함.`;
        if (r.failed_count) text += ` ${num(r.failed_count)}장은 실패했습니다: ${r.failed.slice(0, 3).map((f) => f.reason).join(" / ")}`;
        if (r.note) text += " " + r.note;
        F.deleteResult = { text, failed_count: r.failed_count };
        await loadStatus();
        updateCounts();
        switchTab("fin");
      } catch (err) { fail(err); switchTab("fin"); }
    };

    const album = pane.querySelector("#fin-album");
    if (album) album.onclick = async () => {
      album.disabled = true;
      const stop = watchProgress(album, "앨범에 넣는 중…");
      try {
        const r = await api("apply/delete-album", {}).finally(stop);
        F.deleteResult = r.failed
          ? { text: `앨범에 넣지 못했습니다: ${r.failed}`, failed_count: 1 }
          : { text: isCloud
              ? `iCloud 사진의 ‘${r.album}’ 앨범에 ${num(r.added)}장을 모았습니다. 아이폰의 사진 앱이나 icloud.com 에서 앨범을 열어 확인한 뒤 지울 수 있습니다.`
              : `사진 앱의 ‘${r.album}’ 앨범에 ${num(r.added)}장을 모았습니다. 사진 앱에서 앨범을 열어 확인한 뒤, 전체 선택(⌘A) 후 ⌘+Delete 로 지울 수 있습니다.`, failed_count: 0 };
        switchTab("fin");
      } catch (e) { fail(e); album.disabled = false; }
    };

    const pick = pane.querySelector("#fin-pick");
    if (pick) pick.onclick = async () => {
      try { const r = await api("pick-folder", { prompt: "분류한 사진을 담을 폴더를 선택하세요" }); if (r.path) pane.querySelector("#fin-dest").value = r.path; } catch (e) { fail(e); }
    };
    const checked = () => [...pane.querySelectorAll("[data-bucket]:checked")].map((n) => n.dataset.bucket);
    const syncChecks = () => {
      const ids = new Set(checked());
      pane.querySelector("#fin-sel-n").textContent = num(F.buckets.filter((x) => ids.has(x.id)).reduce((a, x) => a + x.keep, 0));
      pane.querySelector("#fin-sel-b").textContent = num(ids.size);
      pane.querySelector("#fin-classify").disabled = !ids.size;
      pane.querySelectorAll("[data-group]").forEach((g) => {
        const kids = [...pane.querySelectorAll("[data-bucket]")].filter((n) => n.dataset.in === g.dataset.group);
        const on = kids.filter((n) => n.checked).length;
        g.checked = on > 0 && on === kids.length;
        g.indeterminate = on > 0 && on < kids.length;
      });
    };
    pane.querySelector("#fin-checks").onchange = (e) => {
      const g = e.target.dataset.group;
      if (g !== undefined) pane.querySelectorAll("[data-bucket]").forEach((n) => { if (n.dataset.in === g) n.checked = e.target.checked; });
      syncChecks();
    };
    pane.querySelectorAll("[data-checkall]").forEach((b) => {
      b.onclick = () => { pane.querySelectorAll("[data-bucket]").forEach((n) => { n.checked = b.dataset.checkall === "1"; }); syncChecks(); };
    });
    syncChecks();
    pane.querySelector("#fin-method").onclick = () => switchTab("cls");
    pane.querySelector("#fin-classify").onclick = async (e) => {
      const buckets = checked();
      if (!buckets.length) return toast("적용할 분류를 하나 이상 선택해 주세요.", true);
      const mode = isPhotos ? "album" : pane.querySelector('input[name="fin-mode"]:checked').value;
      const dest = isPhotos ? "" : pane.querySelector("#fin-dest").value.trim();
      const count = F.buckets.filter((x) => buckets.includes(x.id)).reduce((a, x) => a + x.keep, 0);
      const names = F.buckets.filter((x) => buckets.includes(x.id)).slice(0, 3).map((x) => `‘${esc(x.label.replace(/ · /g, isPhotos ? " · " : "/"))}’`).join(", ") + (buckets.length > 3 ? ` 등 ${num(buckets.length)}개` : "");
      const ok = await dialog({
        title: isPhotos ? `${scopeName || "사진"} ${num(count)}장을 앨범에 넣을까요?` : `${scopeName || "사진"} ${num(count)}장을 ${mode === "copy" ? "복사" : "옮길"}까요?`,
        html: isPhotos
          ? `<p>${lib}에 ${names} 앨범(이름 앞에 ‘정리 · ’가 붙습니다)을 만들고 사진을 넣습니다. 사진 자체는 바뀌지 않습니다.</p>${buckets.length > 40 ? `<p><b>앨범이 ${num(buckets.length)}개</b> 만들어집니다. 너무 많다면 ‘기간 단위’를 더 크게(연도별) 바꾸는 것이 좋습니다.</p>` : ""}`
          : `<p><b>${esc(dest)}</b> 아래에 ${names} 폴더를 만들고 사진을 ${mode === "copy" ? "복사합니다." : "옮깁니다. ‘되돌리기’로 원래 자리로 돌릴 수 있습니다."}</p>`,
        confirm: "적용",
      });
      if (!ok) return;
      const btn = pane.querySelector("#fin-classify");
      btn.disabled = true; btn.textContent = "적용하는 중…";
      const stop = watchProgress(btn, "적용하는 중…");
      try {
        const r = await api("apply/classify", { buckets, scheme: tree.scheme, mode, dest }).finally(stop);
        const lines = r.by_category.slice(0, 12).map((x) => `<li>${esc(x.label)} — ${num(x.count)}장</li>`).join("") + (r.by_category.length > 12 ? `<li>… 외 ${num(r.by_category.length - 12)}개</li>` : "");
        let html = `<b>${num(r.total)}장</b>을 ${isPhotos ? "앨범에 넣었습니다." : (mode === "copy" ? "복사했습니다." : "옮겼습니다.")} ${isPhotos ? "" : esc(r.dest)}<ul>${lines}</ul>`;
        if (r.failed_count) html += `<p>${num(r.failed_count)}건 실패: ${esc(r.failed.slice(0, 3).map((f) => `${f.name} (${f.reason})`).join(", "))}</p>`;
        F.classifyResult = { html, failed_count: r.failed_count };
        await loadStatus();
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
        await loadStatus();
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
