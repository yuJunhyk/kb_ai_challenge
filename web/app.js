/* 「(KB) Dot.」 프론트엔드 — 프레임워크 없는 SPA.
 *
 * 서버(server.py)는 core/ 판정 로직의 직렬화만 하고, 화면 상태(쿨다운·해제·
 * 반론 열림)는 전부 여기 메모리에 있다 — 새로고침하면 초기화되고,
 * 데이터(원칙·거래)는 서버에 영속된다.
 *
 * 지켜야 할 것 (설계서 §1-2, §8.2):
 *   · 입력이 바뀌면 버튼 없이 즉시 판정한다.
 *   · 버튼 순서는 [10분 뒤 다시 보기] → [이유가 있습니다] → [그래도 매수].
 *   · [그래도 매수]는 어떤 경우에도 비활성화하지 않는다.
 *   · 준수 메시지에 종목명을 넣지 않는다 — 매수 추천으로 읽힌다.
 */

"use strict";

const $ = (sel, el = document) => el.querySelector(sel);
const esc = (s) =>
  String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
const won = (n) => Math.round(n).toLocaleString("ko-KR");

async function api(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    // 서버가 이유를 적어 보낸다(예: 409 중복). 화면이 그대로 옮길 수 있게
    // 상태코드와 본문을 에러에 실어 둔다.
    const detail = await res.json().then((d) => d.detail).catch(() => null);
    const err = new Error(detail || `${method} ${url} → ${res.status}`);
    err.status = res.status;
    err.detail = detail;
    throw err;
  }
  return res.json();
}

/* ── 전역 상태 ─────────────────────────────────────────── */
const S = {
  boot: null,
  page: "principles",
  confirmDel: null,        // 삭제 2단계 확인 중인 원칙 id
  draft: null,             // 확인 대기 중인 해석 결과 — 아직 저장되지 않았다
  lastUnderstood: null,    // 판정에 연결하지 못한 채 저장된 원칙 (배너용)
  addError: null,          // 원칙 추가 실패 사유 (중복 등)
  sending: false,          // 해석 요청 진행 중 — 재진입을 막는다
  order: {
    ticker: null, type: "limit", amount: 1_000_000, split: false,
    cleared: new Set(),    // 반론이 수용된 원칙 id
    cooldownUntil: null, cooldownKey: null,
    rebuttalOpen: false, rebuttalMsg: null, rebuttalAccepted: null,
    executedNotice: null, lastKey: null,
  },
};
let cooldownTimer = null;

const FOOTER = `
  <div class="notice">
    거래·보유 내역은 가상 샘플이며 시세만 FinanceDataReader 실데이터입니다.<br>
    이 화면은 종목을 추천하지 않으며, 투자 판단과 책임은 본인에게 있습니다.
  </div>`;

const HEADS = {
  principles: ["나의 매매 원칙", "지키고 싶은 원칙을 고르고 기준을 정하세요. 변경은 즉시 저장됩니다."],
  order: ["주문", "입력을 바꾸면 버튼 없이 바로 원칙과 대조합니다."],
  review: ["돌아보기", "최근 3개월 동안 원칙을 얼마나 지켰는지 봅니다."],
};

function pagehead(page) {
  const [t, d] = HEADS[page];
  return `<div class="pagehead"><p class="t">${t}</p><p class="d">${d}</p></div>`;
}

/* ── 부트스트랩 ────────────────────────────────────────── */
async function refreshState() {
  S.boot = await api("GET", "/api/state");
}

async function init() {
  await refreshState();

  const q = new URLSearchParams(location.search);
  const t = q.get("ticker");
  S.order.ticker =
    (t && S.boot.universe.some((u) => u.ticker === t)) ? t : S.boot.universe[0].ticker;
  if (q.get("type") === "market") S.order.type = "market";
  if (q.get("split") === "1") S.order.split = true;

  document.querySelectorAll(".tab").forEach((b) =>
    b.addEventListener("click", () => route(b.dataset.page)));

  const page = q.get("page");
  route(["principles", "order", "review"].includes(page) ? page : "principles");
}

function route(page) {
  S.page = page;
  S.confirmDel = null;
  S.lastUnderstood = null;
  if (cooldownTimer) { clearInterval(cooldownTimer); cooldownTimer = null; }
  document.querySelectorAll(".tab").forEach((b) =>
    b.classList.toggle("on", b.dataset.page === page));
  window.scrollTo(0, 0);
  if (page === "principles") renderPrinciples();
  else if (page === "order") renderOrder();
  else renderReview();
}

/* ══════════════════════════════════════════════════════════
   화면 1 — 나의 매매 원칙 (온보딩, §8.1)
   ══════════════════════════════════════════════════════════ */

/* 슬라이더 사양은 원칙 id가 아니라 **시그널** 기준이다 — LLM이 만든 커스텀
   원칙도 시그널만 정해지면 같은 설정 카드를 얻는다 (GenUI의 실체).
   사양 자체는 서버(core/rebuttal.py SIGNAL_PARAM_SPECS)가 유일한 출처이고
   여기서는 /api/state로 받아 쓴다 — 예전엔 같은 숫자를 양쪽에 적어뒀다. */
const specsOf = (signal) => (signal && S.boot.signal_specs[signal]) || [];
const specFor = (signal, key) =>
  specsOf(signal).find((s) => s.key === key);

/* 표시 문자열. core/rebuttal.py ParamSpec.format과 같은 규칙이다. */
const fmtSpec = (s, v) => `${s.is_int ? v : Math.round(v)}${s.unit}`;

/* 판정 조건을 "언제 알려주는지"로 되읽는 문장.
   템플릿은 서버(core/rebuttal.py SIGNAL_CONDITION_TEMPLATES)에서 오고, 여기서는
   자리표시자만 채운다 — 슬라이더를 움직이는 동안 서버에 되묻지 않기 위해서다.
   부호를 버리는 것까지 ParamSpec.quantize와 같은 규칙이어야 한다 (손실 원칙의
   params는 -15지만 문장은 "15% 이상 손실"로 읽힌다). */
function conditionOf(signal, params) {
  const template = S.boot.signal_conditions[signal];
  if (!template) return null;
  return template.replace(/\{(\w+)\}/g, (_, key) => {
    const s = specFor(signal, key);
    const v = Math.abs(params[key] ?? s.default);
    return String(s.is_int ? v : Math.round(v));
  });
}

function renderPrinciples() {
  const b = S.boot;
  const sc = b.self_correction;

  // §6.4 자가수정 배너 — "서비스가 사용자에게 적응한다"의 실제 구현체.
  const banners = sc.candidates.map((c) => {
    const cleared = c.recent.filter(Boolean).length;
    const dots = c.recent.map((x) => `<span class="d${x ? " on" : ""}"></span>`).join("");
    return `
      <div class="prin sc" style="--pc:${c.color}">
        <p class="hist"><span class="dots">${dots}</span>
          최근 ${c.recent.length}번 중 <b>${cleared}번</b> 해제</p>
        <p class="msg"><b>“${esc(c.label)}”</b> 원칙이 본인과 맞지 않을 수 있습니다.</p>
        <div class="btnrow" style="margin:0">
          <button class="btn" data-sc="adjust" data-id="${c.id}">기준 조정</button>
          <button class="btn" data-sc="off" data-id="${c.id}">원칙 해제</button>
          <button class="btn" data-sc="keep" data-id="${c.id}">유지</button>
        </div>
      </div>`;
  }).join("");

  const cards = b.principles.map((p) => {
    const open = p.enabled;
    const sliders = specsOf(p.signal).map((s) => {
      // 기본값은 서버 사양에서 온다. min으로 대신하면 params가 빈 원칙에서
      // 화면 표시값과 core/engine.py의 실제 판정값이 어긋난다.
      const v = p.params[s.key] ?? s.default;
      const fill = ((v - s.min) / (s.max - s.min)) * 100;
      return `
        <div class="slider">
          <div class="top"><label for="sl_${p.id}_${s.key}">${esc(s.label)}</label>
            <output id="out_${p.id}_${s.key}">${fmtSpec(s, v)}</output></div>
          <input type="range" id="sl_${p.id}_${s.key}" data-id="${p.id}"
                 data-signal="${p.signal}" data-key="${s.key}"
                 min="${s.min}" max="${s.max}" step="${s.step}" value="${v}"
                 style="--fill:${fill}%">
        </div>`;
    }).join("");

    // 문장 속 숫자와 실제 기준이 어긋날 때만 나온다 — 문장은 고치지 않는다.
    const applied = p.applied_note
      ? `<p class="prin-note applied">${esc(p.applied_note)}</p>`
      : "";

    // 커스텀 원칙은 어떤 기준으로 판정되는지(또는 상기 전용인지)를 항상 밝힌다.
    const customNote = p.kind === "custom"
      ? p.signal
        ? `<p class="prin-note tie">「${esc(p.signal_name)}」 기준으로 판정에
             반영됩니다.</p>`
        : `<p class="prin-note tie">자동 판정에 연결하지 못했습니다 — 주문
             화면에서 상기 문구로만 보여드립니다.</p>`
      : "";
    const body = open
      ? `<div class="prin-body">${customNote}${sliders ||
          (p.signal ? '<p class="prin-note">기준값 없이 항상 적용됩니다.</p>' : "")}
         ${applied}</div>`
      : "";

    const confirm = S.confirmDel === p.id
      ? `<div class="btnrow confirm" style="margin:0.8rem 0 0">
           <button class="btn danger" data-del-yes="${p.id}">삭제</button>
           <button class="btn" data-del-no>취소</button>
         </div>`
      : "";

    return `
      <div class="prin${open ? "" : " off"}" style="--pc:${p.color}" id="prin_${p.id}">
        <div class="prin-head">
          <span class="lbl"><span class="pdot" style="background:${p.color}"></span>
            ${esc(p.label)}</span>
          <button class="del" data-del="${p.id}" aria-label="${esc(p.label)} 삭제"
                  title="삭제">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"
              stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg>
          </button>
          <button class="switch" role="switch" aria-checked="${p.enabled}"
                  aria-label="${esc(p.label)} 사용" data-toggle="${p.id}"><i></i></button>
        </div>
        ${body}${confirm}
      </div>`;
  }).join("");

  // '원칙 추가' — 문장을 적으면 LLM이 구조화해 카드로 만든다 (GenUI).
  //
  // 해석이 끝나면 곧바로 저장하지 않고 먼저 되읽어준다. "무엇으로 판정하는지"
  // (signal_name)만으로는 언제 알림을 받는지 알 수 없고, 잘못 이해했을 때
  // 되돌릴 지점도 없기 때문이다. 매핑에 실패한 문장은 조정할 기준값이 없어
  // 확인시킬 내용도 없으므로 그대로 저장하고 배너로만 알린다.
  const d = S.draft;
  const dup = d?.duplicate_of;
  // 매핑되지 않은 문장은 조건이 없으니 대신 사정을 말한다.
  const cond = d?.condition
    || "자동 판정에는 연결하지 못했어요 — 주문할 때 이 문장을 그대로 보여드릴게요";
  // 중복이면 안내는 그 한 줄로 끝낸다. 저장되지 않을 문장이라 해석 결과를 함께
  // 되읽어주면 안내가 겹치고, 매핑 실패 문구("주문할 때 보여드릴게요")는 사실도
  // 아니게 된다. 조정할 것도 없으니 슬라이더 대신 다시 쓸 기회만 남긴다.
  const draftBody = dup
    ? `<p class="draft-dup">이미 같은 원칙이 있습니다 — “${esc(dup.label)}”</p>`
    : `<p class="draft-lead">이렇게 이해했습니다 —</p>
       <p class="draft-cond" id="draft-cond">${esc(cond)}</p>
       ${specsOf(d?.signal).map((s) => {
         const v = d.params[s.key] ?? s.default;
         const fill = ((v - s.min) / (s.max - s.min)) * 100;
         return `
           <div class="slider">
             <div class="top">
               <label for="dr_${s.key}">${esc(s.short_label)} (${esc(s.unit)})</label>
               <output id="drout_${s.key}">${fmtSpec(s, v)}</output></div>
             <input type="range" id="dr_${s.key}" data-draft-key="${s.key}"
                    min="${s.min}" max="${s.max}" step="${s.step}" value="${v}"
                    style="--fill:${fill}%">
           </div>`;
       }).join("")}`;
  const draft = d
    ? `<div class="draft">
         ${draftBody}
         <div class="btnrow" style="margin:1.1rem 0 0">
           ${dup ? "" : '<button class="btn primary" id="draft-ok">맞습니다</button>'}
           <button class="btn" id="draft-redo">다시 쓸게요</button>
         </div>
       </div>`
    : "";

  const u = S.lastUnderstood;
  const understood = u
    ? `<div class="banner info" style="margin:0.7rem 0 0">
         자동 판정에 연결하지 못했습니다 — 주문 화면에서 상기 문구로
         보여드립니다.</div>`
    : "";
  const addError = S.addError
    ? `<div class="banner warn" style="margin:0.7rem 0 0">${esc(S.addError)}</div>`
    : "";
  const presets = b.available_presets.map((pr) =>
    `<button class="chip preset" data-preset="${pr.id}">
       <span class="pdot" style="background:${pr.color}"></span>+ ${esc(pr.label)}
     </button>`).join("");

  $("#view").innerHTML = `
    ${pagehead("principles")}
    ${banners}
    ${cards}
    <div class="card addcard">
      <p class="card-title">원칙 추가</p>
      <input type="text" id="add-text"
             placeholder="예: 10% 넘게 빠진 종목은 물타기하지 않는다">
      <button class="btn primary wide" id="add-send" style="margin-top:0.7rem">
        원칙으로 만들기</button>
      ${draft}${addError}${understood}
      ${presets ? `<p class="preset-title">삭제한 기본 원칙 다시 가져오기</p>
        <div class="chips wrap">${presets}</div>` : ""}
      <p class="caption" style="margin-top:0.8rem">적은 문장이 어떤 기준(급등 추격
        ·손실 추가 매수·주문 방식·비중·매매 횟수)인지 해석해 판정에 연결합니다.
        연결되지 않으면 상기 문구로만 보여드립니다.</p>
    </div>
    <p class="caption">기본값은 참고치입니다. 같은 원칙을 최근 ${sc.window}번 중
      ${sc.threshold}번 이상 해제하면 조정을 제안해 드립니다.
      현재 ${b.active_count}개 원칙이 켜져 있습니다.</p>
    ${FOOTER}`;

  const rerender = async () => { await refreshState(); renderPrinciples(); };

  // 토글
  document.querySelectorAll("[data-toggle]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      S.lastUnderstood = null; S.confirmDel = null; S.draft = null;
      const on = btn.getAttribute("aria-checked") !== "true";
      await api("PATCH", `/api/principles/${btn.dataset.toggle}`, { enabled: on });
      rerender();
    }));

  // 슬라이더 — input: 라벨·트랙만, change: 저장
  // [data-id]로 좁힌다. 확인 단계의 슬라이더까지 잡으면 아직 존재하지도 않는
  // 원칙에 PATCH를 날린다.
  document.querySelectorAll('input[type="range"][data-id]').forEach((sl) => {
    const spec = specFor(sl.dataset.signal, sl.dataset.key);
    sl.addEventListener("input", () => {
      const v = Number(sl.value);
      $(`#out_${sl.dataset.id}_${sl.dataset.key}`).textContent = fmtSpec(spec, v);
      sl.style.setProperty("--fill",
        `${((v - spec.min) / (spec.max - spec.min)) * 100}%`);
    });
    sl.addEventListener("change", async () => {
      S.lastUnderstood = null;
      await api("PATCH", `/api/principles/${sl.dataset.id}`,
        { params: { [sl.dataset.key]: Number(sl.value) } });
      rerender();   // cap_* 는 라벨 문장이, 커스텀은 applied_note가 바뀐다
    });
  });

  // 삭제 — 2단계 확인. 실수로 원칙이 사라지면 신뢰가 깨진다.
  document.querySelectorAll("[data-del]").forEach((btn) =>
    btn.addEventListener("click", () => {
      S.confirmDel = btn.dataset.del; S.lastUnderstood = null; S.draft = null;
      renderPrinciples();
      $(`#prin_${btn.dataset.del}`)?.scrollIntoView({ block: "nearest" });
    }));
  document.querySelectorAll("[data-del-yes]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      S.confirmDel = null;
      await api("DELETE", `/api/principles/${btn.dataset.delYes}`);
      rerender();
    }));
  document.querySelectorAll("[data-del-no]").forEach((btn) =>
    btn.addEventListener("click", () => { S.confirmDel = null; renderPrinciples(); }));

  // 자가수정 배너
  document.querySelectorAll("[data-sc]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      S.lastUnderstood = null;
      const r = await api("POST",
        `/api/self_correction/${btn.dataset.id}/${btn.dataset.sc}`);
      await rerender();
      if (r.expand) $(`#prin_${btn.dataset.id}`)?.scrollIntoView({ block: "center" });
    }));

  // 확인 단계 슬라이더 — 서버에는 아직 아무것도 없다. S.draft만 고치고
  // 조건 문장을 그 자리에서 다시 쓴다.
  document.querySelectorAll("[data-draft-key]").forEach((sl) => {
    const key = sl.dataset.draftKey;
    const spec = specFor(S.draft.signal, key);
    sl.addEventListener("input", () => {
      const v = Number(sl.value);
      S.draft.params[key] = v;
      $(`#drout_${key}`).textContent = fmtSpec(spec, v);
      sl.style.setProperty("--fill",
        `${((v - spec.min) / (spec.max - spec.min)) * 100}%`);
      $("#draft-cond").textContent = conditionOf(S.draft.signal, S.draft.params);
    });
  });

  // 확인 후 저장 — parsed:true라 서버는 LLM을 다시 부르지 않는다.
  const commit = async (understood) => {
    const r = await api("POST", "/api/principles", {
      text: understood.text, parsed: true, signal: understood.signal,
      label: understood.label, params: understood.params,
    });
    S.draft = null; S.confirmDel = null; S.addError = null;
    S.lastUnderstood = r.understood.signal ? null : r.understood;
    await rerender();
    const card = $(`#prin_${r.principle.id}`);
    card?.classList.add("flash");
    card?.scrollIntoView({ block: "center", behavior: "smooth" });
  };

  $("#draft-ok")?.addEventListener("click", () => commit(S.draft));
  $("#draft-redo")?.addEventListener("click", () => {
    const text = S.draft.text;
    S.draft = null; S.addError = null;
    renderPrinciples();          // 저장된 것이 없으니 서버를 다시 읽지 않는다
    const input = $("#add-text");
    input.value = text; input.focus();
  });

  // 원칙 추가 (GenUI) — LLM 해석 동안 버튼이 상태를 말한다.
  //
  // ⚠️ 재진입을 막는다. 버튼만 disabled로 두면 Enter 키가 그대로 통과해,
  // 해석을 기다리는 2~3초 사이에 같은 문장이 두 번 저장된다.
  const send = async () => {
    if (S.sending) return;
    const input = $("#add-text");
    const text = input.value.trim();
    if (!text) { input.focus(); return; }
    const btn = $("#add-send");
    S.sending = true;
    btn.textContent = "문장을 해석하는 중…"; btn.disabled = true;
    try {
      const understood = await api("POST", "/api/principles/preview", { text });
      if (understood.signal || understood.duplicate_of) {
        // 저장은 [맞습니다]를 눌러야 일어난다. 중복이면 그 버튼도 없다.
        S.draft = understood; S.lastUnderstood = null;
        S.confirmDel = null; S.addError = null;
        renderPrinciples();
        $(".draft")?.scrollIntoView({ block: "center", behavior: "smooth" });
      } else {
        // 조정할 기준값이 없다 — 확인시킬 내용도 없으므로 바로 저장한다.
        await commit(understood);
      }
    } catch (e) {
      // 409(중복)처럼 이유가 분명하면 그대로 옮긴다.
      S.addError = e.status === 409 ? e.detail : null;
      if (S.addError) { S.draft = null; renderPrinciples(); }
      else { btn.textContent = "다시 시도"; btn.disabled = false; }
    } finally {
      S.sending = false;
    }
  };
  $("#add-send").addEventListener("click", send);
  $("#add-text").addEventListener("keydown", (e) => {
    if (e.key === "Enter") send();
  });

  // 프리셋 복구
  document.querySelectorAll("[data-preset]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      S.lastUnderstood = null; S.addError = null;
      try {
        await api("POST", `/api/principles/preset/${btn.dataset.preset}`);
      } catch (e) {
        if (e.status !== 409) throw e;
        S.addError = e.detail;   // 같은 판정을 하는 원칙을 이미 만들어 뒀다
      }
      rerender();
    }));
}

/* ══════════════════════════════════════════════════════════
   화면 2 — 주문 (§8.2)
   ══════════════════════════════════════════════════════════ */

const orderKey = () =>
  `${S.order.ticker}|${S.order.type}|${S.order.amount}|${S.order.split}`;

function resetOrderState() {
  Object.assign(S.order, {
    cleared: new Set(), cooldownUntil: null, cooldownKey: null,
    rebuttalOpen: false, rebuttalMsg: null, rebuttalAccepted: null,
    executedNotice: null,
  });
}

function renderOrder() {
  const o = S.order;
  const key = orderKey();
  if (o.lastKey !== key) { o.lastKey = key; resetOrderState(); }

  const options = S.boot.universe.map((u) =>
    `<option value="${u.ticker}"${u.ticker === o.ticker ? " selected" : ""}>
       ${esc(u.name)} (${u.ticker})</option>`).join("");
  const chips = S.boot.amount_presets.map((a) =>
    `<button class="chip${a === o.amount ? " on" : ""}" data-amount="${a}">
       ${won(a)}원</button>`).join("");

  $("#view").innerHTML = `
    ${pagehead("order")}
    <div class="card">
      <div class="field"><label for="ord-stock">종목</label>
        <div class="select"><select id="ord-stock">${options}</select></div></div>
      <div class="field"><label>주문 유형</label>
        <div class="seg" role="group" aria-label="주문 유형">
          <button data-type="limit" class="${o.type === "limit" ? "on" : ""}">지정가</button>
          <button data-type="market" class="${o.type === "market" ? "on" : ""}">시장가</button>
        </div></div>
      <div class="field"><label>주문 금액</label><div class="chips">${chips}</div></div>
      <div class="field switchrow"><span class="lbl">분할 매수</span>
        <button class="switch" role="switch" aria-checked="${o.split}"
                aria-label="분할 매수" id="ord-split"><i></i></button></div>
      <div id="facts"></div>
    </div>

    <div id="verdict"></div>

    <div class="section">판정의 근거
      <span class="sub">시세만 실데이터, 보유 내역은 가상 샘플</span></div>
    <div class="card chart" id="chart-card"></div>
    <details class="fold" id="holdings-fold">
      <summary>보유 종목</summary>
      <div class="fold-body" id="holdings-body"></div>
    </details>
    ${FOOTER}`;

  $("#ord-stock").addEventListener("change", (e) => {
    o.ticker = e.target.value; renderOrder();
  });
  document.querySelectorAll(".seg button").forEach((b) =>
    b.addEventListener("click", () => { o.type = b.dataset.type; renderOrder(); }));
  document.querySelectorAll(".chip").forEach((c) =>
    c.addEventListener("click", () => { o.amount = Number(c.dataset.amount); renderOrder(); }));
  $("#ord-split").addEventListener("click", () => { o.split = !o.split; renderOrder(); });

  loadJudgement();
  loadChart();
}

async function loadJudgement() {
  const o = S.order;
  const res = await api("POST", "/api/judge", {
    ticker: o.ticker, order_type: o.type, amount_krw: o.amount, is_split: o.split,
  });
  if (orderKey() !== o.lastKey) return;   // 입력이 그새 바뀌었다

  // 주문 정보 한 줄 — 전부 실가격
  const f = res.facts;
  $("#facts").innerHTML = f
    ? f.quantity < 1
      ? `<p class="facts">현재가 <b>${won(f.price)}원</b> ·
           이 금액으로는 1주도 살 수 없습니다.</p>`
      : `<p class="facts">현재가 <b>${won(f.price)}원</b><span class="sep-dot">·</span>
           예상 수량 <b>${won(f.quantity)}주</b><span class="sep-dot">·</span>
           예상 체결금액 <b>${won(f.est_total)}원</b></p>`
    : "";

  renderVerdict(res);
  loadHoldings(res);
}

function verdictBlock(v, withNote) {
  const cls = v.is_number ? "figure" : "figure txt";
  let html = `
    <p class="said"><span class="pdot" style="background:${v.color}"></span>
      “${esc(v.label)}”</p>
    <p class="${cls}">${esc(v.figure)}</p>`;
  if (withNote && v.is_number && v.evidence)
    html += `<p class="note">${esc(v.evidence)}</p>`;
  return html;
}

function renderVerdict(res) {
  const o = S.order;
  const el = $("#verdict");
  const violations = res.violations.filter((v) => !o.cleared.has(v.principle_id));
  const reminders = res.reminders.map((r) =>
    `<p class="recall">스스로 적으신 원칙 — “${esc(r.label)}”</p>`).join("");

  let top = "";
  if (o.executedNotice)
    top += `<div class="banner good">${esc(o.executedNotice)}</div>`;
  if (o.rebuttalMsg && o.rebuttalAccepted)
    top += `<div class="banner info">${esc(o.rebuttalMsg)}</div>`;

  /* 보류(쿨다운) — 유일한 실효 개입 수단. 판정 숫자와 같은 급으로 조판한다. */
  if (o.cooldownUntil && o.cooldownKey === o.lastKey && o.cooldownUntil > Date.now()) {
    el.innerHTML = `${top}
      <div class="hero">
        <p class="h-title">이 주문은 잠시 보류하고 있습니다</p>
        <p class="figure" id="cd-timer">--:--</p>
        <p class="note">주문은 취소되지 않았습니다. 시간이 지나면 판정을 다시
           보여드립니다.</p>
      </div>
      <button class="btn wide" id="cd-skip">지금 다시 보기</button>
      ${reminders}`;
    const tick = () => {
      const left = Math.max(0, Math.ceil((o.cooldownUntil - Date.now()) / 1000));
      if (left <= 0) {
        clearInterval(cooldownTimer); cooldownTimer = null;
        o.cooldownUntil = null; o.cooldownKey = null;
        loadJudgement(); return;
      }
      const m = String(Math.floor(left / 60)).padStart(2, "0");
      const s = String(left % 60).padStart(2, "0");
      const t = $("#cd-timer"); if (t) t.textContent = `${m}:${s}`;
    };
    if (cooldownTimer) clearInterval(cooldownTimer);
    cooldownTimer = setInterval(tick, 250); tick();
    $("#cd-skip").addEventListener("click", () => {
      clearInterval(cooldownTimer); cooldownTimer = null;
      o.cooldownUntil = null; o.cooldownKey = null;
      loadJudgement();
    });
    return;
  }

  if (violations.length) {
    /* 위반 — 이 화면의 잉크 카드. 당신의 문장 → 반박하는 숫자 → 출처. */
    const blocks = violations.map((v) => verdictBlock(v, true))
      .join('<div class="sep"></div>');
    const minutes = Math.max(1, Math.floor(S.boot.cooldown_seconds / 60));
    let rejected = (o.rebuttalMsg && o.rebuttalAccepted === false)
      ? `<div class="banner info">${esc(o.rebuttalMsg)}</div>` : "";

    /* 버튼 순서를 바꾸지 말 것 (§8.2). [그래도 매수]가 왼쪽이면 마찰이 0이 된다.
       [그래도 매수]는 어떤 경우에도 비활성화되지 않는다 (§1-2). */
    el.innerHTML = `${top}
      <div class="hero">
        <p class="h-title">설정하신 원칙과 다릅니다
          <span class="h-count">${violations.length}건</span></p>
        ${blocks}
      </div>
      <div class="btnrow">
        <button class="btn primary" id="btn-wait">${minutes}분 뒤 다시 보기</button>
        <button class="btn" id="btn-reason">이유가 있습니다</button>
        <button class="btn ghost" id="btn-buy">그래도 매수</button>
      </div>
      ${rejected}
      <div id="rebuttal"></div>
      ${reminders}`;

    $("#btn-wait").addEventListener("click", () => {
      o.cooldownUntil = Date.now() + S.boot.cooldown_seconds * 1000;
      o.cooldownKey = o.lastKey;
      renderVerdict(res);
    });
    $("#btn-reason").addEventListener("click", () => {
      o.rebuttalOpen = true; renderVerdict(res);
    });
    $("#btn-buy").addEventListener("click", () => executeOrder(violations));

    if (o.rebuttalOpen) {
      $("#rebuttal").innerHTML = `
        <div class="card rebuttal">
          <p class="card-title">이 주문을 하는 이유를 적어주세요</p>
          <textarea id="rb-text"
            placeholder="예: 원래 3분할로 모으려던 계획의 2차분입니다"></textarea>
          <button class="btn primary wide" id="rb-send">확인</button>
        </div>`;
      $("#rb-send").addEventListener("click", async () => {
        const btn = $("#rb-send");
        btn.textContent = "해석 중…";
        const r = await api("POST", "/api/rebuttal", {
          ticker: o.ticker, order_type: o.type, amount_krw: o.amount,
          is_split: o.split, text: $("#rb-text").value,
          violated_ids: violations.map((v) => v.principle_id),
        });
        o.rebuttalMsg = r.message;
        o.rebuttalAccepted = r.accepted;
        if (r.accepted) {
          violations.forEach((v) => o.cleared.add(v.principle_id));
          o.rebuttalOpen = false;
        }
        await refreshState();     // 해제 이력 → 자가수정 배너 갱신
        renderVerdict(res);
      });
    }
    return;
  }

  /* 준수 — 같은 컴포넌트가 조용해진 상태. 종목명을 넣지 않는다 (§8.2). */
  const shown = res.verdicts.map((v) => verdictBlock(v, false))
    .join('<div class="sep"></div>');
  const m = res.month;
  const monthCap = m.total
    ? `<p class="caption">이번 달 원칙 준수 ${m.complied} / ${m.total}건
         (${Math.round((m.complied / m.total) * 100)}%)</p>`
    : "";
  el.innerHTML = `${top}
    <div class="hero ok">
      <p class="h-title">원칙대로 매매하고 계십니다</p>
      ${shown}
    </div>
    ${monthCap}
    ${o.executedNotice ? "" :
      '<button class="btn primary wide" id="btn-confirm">매수</button>'}
    ${reminders}`;
  $("#btn-confirm")?.addEventListener("click", () => executeOrder([]));
}

async function executeOrder(violations) {
  const o = S.order;
  const r = await api("POST", "/api/execute", {
    ticker: o.ticker, order_type: o.type, amount_krw: o.amount, is_split: o.split,
    violated_ids: violations.map((v) => v.principle_id),
  });
  o.executedNotice = r.notice;
  loadJudgement();   // 거래가 늘었다 — 당일 횟수 원칙 등이 다시 계산된다
}

/* 차트 — 종가 + 판정에 쓰인 구간. 투자의견성 요소는 그리지 않는다 (§11). */
async function loadChart() {
  const ticker = S.order.ticker;
  let d;
  try { d = await api("GET", `/api/chart/${ticker}`); }
  catch { $("#chart-card").innerHTML = ""; return; }
  if (S.order.ticker !== ticker || !$("#chart-card")) return;

  const W = 600, H = 250, L = 52, R = 10, T = 12, B = 28;
  const n = d.closes.length;
  const lo = Math.min(...d.closes), hi = Math.max(...d.closes);
  const pad = Math.max((hi - lo) * 0.12, 1);
  const y0 = lo - pad, y1 = hi + pad;
  const px = (i) => L + (i / (n - 1)) * (W - L - R);
  const py = (v) => T + (1 - (v - y0) / (y1 - y0)) * (H - T - B);

  const line = d.closes.map((v, i) =>
    `${i ? "L" : "M"}${px(i).toFixed(1)},${py(v).toFixed(1)}`).join("");
  const w0 = n - 1 - d.window;
  const seg = d.closes.slice(w0).map((v, i) =>
    `${i ? "L" : "M"}${px(w0 + i).toFixed(1)},${py(v).toFixed(1)}`).join("");
  const area = d.closes.slice(w0).map((v, i) =>
    `${px(w0 + i).toFixed(1)},${py(v).toFixed(1)}`).join(" ")
    + ` ${px(n - 1).toFixed(1)},${H - B} ${px(w0).toFixed(1)},${H - B}`;

  const ticks = [0, 1, 2, 3].map((k) => {
    const v = y0 + ((k + 0.5) / 4) * (y1 - y0);
    const y = py(v).toFixed(1);
    return `<line x1="${L}" y1="${y}" x2="${W - R}" y2="${y}"
              stroke="var(--hair)" stroke-width="1"/>
            <text x="${L - 8}" y="${y}" text-anchor="end" dominant-baseline="middle"
              font-size="11" fill="var(--mute)">${won(v)}</text>`;
  }).join("");
  const xt = [0, Math.floor(n / 2), n - 1].map((i) =>
    `<text x="${px(i).toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="11"
       fill="var(--mute)">${d.dates[i]}</text>`).join("");

  $("#chart-card").innerHTML = `
    <p class="legend"><span class="sw"></span>
      노랗게 표시된 구간 = 판정에 쓴 직전 ${d.window}영업일</p>
    <svg viewBox="0 0 ${W} ${H}" role="img"
         aria-label="최근 ${n}영업일 종가 차트">
      ${ticks}
      <polygon points="${area}" fill="var(--kb)" opacity="0.25"/>
      <path d="${line}" fill="none" stroke="var(--body)" stroke-width="2"
            stroke-linejoin="round" stroke-linecap="round"/>
      <path d="${seg}" fill="none" stroke="var(--kb-deep)" stroke-width="3"
            stroke-linejoin="round" stroke-linecap="round"/>
      ${xt}
    </svg>
    <p class="caption">최근 ${n}영업일 종가 · 표시된 구간이 판정에 쓰인 직전
      ${d.window}영업일입니다. 실제 시세 데이터입니다.</p>`;
}

/* 보유 종목 — 손실 추가매수·비중 판정의 근거. */
async function loadHoldings(judgeRes) {
  const ticker = S.order.ticker;
  const d = await api("GET", `/api/holdings?ticker=${ticker}`);
  if (S.order.ticker !== ticker || !$("#holdings-body")) return;
  if (!d.rows.length) { $("#holdings-body").innerHTML = ""; return; }

  const span = Math.max(...d.rows.map((r) => Math.abs(r.pnl_pct))) || 1;
  const rows = d.rows.map((r) => {
    const tone = r.pnl_pct > 0 ? "up" : r.pnl_pct < 0 ? "down" : "";
    const half = (Math.abs(r.pnl_pct) / span) * 50;
    const left = r.pnl_pct >= 0 ? 50 : 50 - half;
    return `<tr${r.here ? ' class="here"' : ""}>
      <td>${esc(r.name)}</td>
      <td class="num">${won(r.quantity)}주</td>
      <td class="num">${won(r.avg_price)}</td>
      <td class="num">${won(r.price)}</td>
      <td class="num ${tone}">${r.pnl_pct >= 0 ? "+" : ""}${r.pnl_pct.toFixed(1)}%</td>
      <td><span class="dv"><span class="mid"></span>
        <span class="fill ${tone}" style="left:${left.toFixed(1)}%;width:${half.toFixed(1)}%">
        </span></span></td>
      <td class="num">${r.weight_pct.toFixed(1)}%</td>
    </tr>`;
  }).join("");

  $("#holdings-body").innerHTML = `
    <div class="tablewrap"><table class="htable">
      <thead><tr><th>종목</th><th>수량</th><th>평단</th><th>현재가</th>
        <th>평가손익</th><th></th><th>비중</th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>
    <p class="caption">평가액 ${won(d.total)}원 · 보유 내역은 가상 샘플이고
      현재가만 실데이터입니다.</p>`;

  // 보유 때문에 걸린 판정이 있을 때만 펼쳐 둔다.
  const matters = judgeRes.violations.some((v) =>
    ["no_avg_down", "cap_weight"].includes(v.principle_id));
  $("#holdings-fold").open = matters;
}

/* ══════════════════════════════════════════════════════════
   화면 3 — 돌아보기 (§8.3)
   ══════════════════════════════════════════════════════════ */

async function renderReview() {
  const d = await api("GET", "/api/review");
  if (S.page !== "review") return;
  const s = d.summary;

  if (!s.total) {
    $("#view").innerHTML = `${pagehead("review")}
      <div class="banner info">아직 집계할 거래가 없습니다.</div>${FOOTER}`;
    return;
  }

  const rate = (s.rate * 100).toFixed(1);

  /* 가장 자주 어긴 원칙 — 이 화면의 메인 (§8.3). 순위는 숫자로도 적는다. */
  const top = Math.max(...d.bars.map((b) => b.count), 1);
  const bars = d.bars.length
    ? d.bars.map((b, i) => `
        <div class="vbar">
          <div class="head">
            <span class="lbl"><span class="rank">${i + 1}</span>
              <span class="pdot" style="background:${b.color}"></span>
              ${esc(b.label)}</span>
            <span class="cnt">${b.count}회</span>
          </div>
          <div class="track"><div class="fill"
            style="width:${(b.count / top) * 100}%;background:${b.color}"></div></div>
        </div>`).join("")
    : `<div class="banner good" style="margin:0">최근 3개월간 원칙을 어긴 매매가
         없습니다.</div>`;

  /* 월별 준수율 — 해석 문구·추세선 없이 기록만. 건수를 반드시 함께 적는다. */
  const months = d.months.length >= 2
    ? `<div class="card">
        <p class="card-title">월별 준수율</p>
        ${d.months.map((m) => `
          <div class="trow"><span class="m">${esc(m.label)}</span>
            <span class="track"><span class="fill"
              style="width:${(m.rate * 100).toFixed(1)}%"></span></span>
            <span class="r">${(m.rate * 100).toFixed(1)}%</span>
            <span class="n">${m.complied}/${m.total}건</span></div>`).join("")}
        <p class="caption">월별 표본이 10여 건이라 달 사이의 차이는 통계적으로
          의미를 두기 어렵습니다. 기록으로만 보세요.</p>
      </div>`
    : "";

  /* 성과 비교 — 표본 30건 미만이면 수익률을 말하지 않는다 (§7.2). */
  const ex = d.excess;
  const excess = ex.available
    ? `<div class="card">
        <p class="card-title">원칙 준수와 성과</p>
        <div class="ring-side" style="gap:0.6rem">
          <div class="row" style="border-color:var(--hair)">
            <span class="k" style="color:var(--mute)">준수 ${ex.complied_n}건</span>
            <span class="v" style="color:var(--ink)">
              ${ex.complied_mean_excess >= 0 ? "+" : ""}${ex.complied_mean_excess.toFixed(2)}%</span></div>
          <div class="row" style="border:0">
            <span class="k" style="color:var(--mute)">위반 ${ex.violated_n}건</span>
            <span class="v" style="color:var(--ink)">
              ${ex.violated_mean_excess >= 0 ? "+" : ""}${ex.violated_mean_excess.toFixed(2)}%</span></div>
        </div>
        <p class="caption">※ ${esc(ex.disclaimer)}</p>
      </div>`
    : `<div class="card">
        <p class="card-title">원칙 준수와 성과</p>
        <div class="banner info" style="margin:0 0 0.6rem">${esc(ex.notice)}</div>
        <p class="caption">현재 ${esc(ex.reason)}. 소표본으로 수익률을 비교하면
          시장 상황이 결과를 지배해, 원칙을 어기는 쪽이 유리해 보이는 화면이
          나올 수 있습니다.</p>
      </div>`;

  $("#view").innerHTML = `
    ${pagehead("review")}
    <div class="hero">
      <div class="ring-hero">
        <div class="ring" style="--p:${rate}">
          <div class="in"><span class="v">${rate}%</span>
            <span class="k">원칙 준수율</span></div>
        </div>
        <div class="ring-side">
          <div class="row"><span class="k">최근 3개월 매매</span>
            <span class="v">${s.total}건</span></div>
          <div class="row"><span class="k">원칙 준수</span>
            <span class="v">${s.complied}건</span></div>
          <div class="row"><span class="k">원칙과 다른 매매</span>
            <span class="v">${s.violated}건</span></div>
        </div>
      </div>
    </div>
    ${s.period_start ? `<p class="caption" style="margin-bottom:1rem">집계 기간
       ${s.period_start} ~ ${s.period_end}</p>` : ""}
    <div class="card">
      <p class="card-title">가장 자주 어긴 원칙 <span class="sub">최근 3개월</span></p>
      ${bars}
    </div>
    ${months}
    ${excess}
    ${FOOTER}`;
}

init();
