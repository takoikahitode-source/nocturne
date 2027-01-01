"use strict";
// Nocturne front-end: hash-routed single page app, no build step.

const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
let ME = null;
let STATUS = { cost_chat: 1, cost_image: 10 };

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// *action* and （ト書き） are shown dimmed
function fmtMsg(s) {
  return esc(s).replace(/\*([^*\n]+)\*/g, "<em>$1</em>").replace(/（([^）\n]+)）/g, "<em>（$1）</em>")
    .replace(/^([┏┃┗].*)$/gm, '<span class="sw">$1</span>')
    .replace(/\n*^[▶►].*$/gm, "").replace(/\s+$/, "");
}

async function api(path, opts = {}) {
  const o = { method: opts.method || "GET", headers: {} };
  if (opts.body !== undefined) { o.method = opts.method || "POST"; o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(opts.body); }
  const r = await fetch(path, o);
  const txt = await r.text();
  const data = txt ? JSON.parse(txt) : null;
  if (!r.ok) throw new Error((data && data.detail) || `HTTP ${r.status}`);
  return data;
}

function toast(msg, err = false) {
  const d = document.createElement("div");
  d.textContent = msg; if (err) d.className = "err";
  $("#toast").appendChild(d);
  setTimeout(() => d.remove(), 3500);
}

function modal(html) {
  $("#modal-box").innerHTML = html;
  $("#modal").classList.remove("hidden");
  return $("#modal-box");
}
function askConfirm(msg, okLabel = "OK") {
  return new Promise((resolve) => {
    const box = modal(`<p style="margin:0 0 16px;line-height:1.7">${esc(msg)}</p>
      <div style="display:flex;gap:8px;justify-content:flex-end">
        <button type="button" class="btn" id="cf-no">キャンセル</button>
        <button type="button" class="btn primary" id="cf-yes">${esc(okLabel)}</button></div>`);
    const done = (v) => { closeModal(); resolve(v); };
    box.querySelector("#cf-no").onclick = () => done(false);
    box.querySelector("#cf-yes").onclick = () => done(true);
  });
}
function closeModal() { $("#modal").classList.add("hidden"); }
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });

const PALETTE = [["#ff5c93", "#8b6cff"], ["#ff9a5c", "#ff5c93"], ["#5cc8ff", "#8b6cff"], ["#3ccf91", "#5cc8ff"], ["#c56cff", "#ff5c93"]];
function coverHTML(c, big = false) {
  if (c.cover) return `<div class="cover"><img src="${esc(c.cover)}" alt="" loading="lazy"></div>`;
  const p = PALETTE[(c.id || 0) % PALETTE.length];
  return `<div class="cover" style="background:linear-gradient(140deg,${p[0]},${p[1]})"><div class="ph" style="${big ? "font-size:80px" : ""}">${esc((c.name || "?")[0])}</div></div>`;
}
function avatarHTML(c) {
  return `<div class="avatar">${c.cover ? `<img src="${esc(c.cover)}" alt="">` : esc((c.name || "?")[0])}</div>`;
}

function cardHTML(c, rank) {
  return `<a class="card" href="#/c/${c.id}">
    ${coverHTML(c)}
    ${c.nsfw ? '<span class="badge">R18</span>' : ""}
    ${rank ? `<span class="rank ${rank <= 3 ? "r" + rank : ""}">${rank}</span>` : ""}
    <div class="body">
      <div class="name">${esc(c.name)}</div>
      <div class="tl">${esc(c.tagline)}</div>
      <div class="stat"><span>💬 ${c.chat_count}</span><span>♥ ${c.likes ?? 0}</span></div>
    </div></a>`;
}
const gridHTML = (list, ranked = false) => list.length
  ? `<div class="grid">${list.map((c, i) => cardHTML(c, ranked ? i + 1 : 0)).join("")}</div>`
  : `<p class="muted">まだキャラがいません。</p>`;

// ------------------------------------------------------------ header
function renderMe() {
  const el = $("#me");
  if (!ME) { el.innerHTML = `<button class="btn small primary" onclick="loginModal()">ログイン / 登録</button>`; return; }
  el.innerHTML = `<span class="pts">🪙 <b id="pts">${ME.points}</b> pt</span>
    <a class="btn small" href="#/me">${esc(ME.name)}</a>`;
}
function setPoints(p) { if (ME && p !== undefined) { ME.points = p; const e = $("#pts"); if (e) e.textContent = p; } }

function loginModal(msg) {
  const box = modal(`
    <h2>ようこそ Nocturne へ</h2>
    ${msg ? `<p class="muted">${esc(msg)}</p>` : ""}
    <div class="seg"><button data-m="login" class="on">ログイン</button><button data-m="register">新規登録</button></div>
    <label class="f">ユーザー名</label><input type="text" id="l-name" autocomplete="username">
    <label class="f">パスワード</label><input type="password" id="l-pw" autocomplete="current-password">
    <div id="l-reg" style="display:none">
      <label class="f">生年月日 <small>18歳以上のみ登録できます</small></label><input type="date" id="l-bd">
      <label class="check"><input type="checkbox" id="l-terms"> 18歳以上であり、利用規約に同意します</label>
    </div>
    <div style="margin-top:18px;display:flex;gap:8px;justify-content:flex-end">
      <button class="btn" onclick="closeModal()">閉じる</button>
      <button class="btn primary" id="l-go">ログイン</button>
    </div>`);
  let mode = "login";
  box.querySelectorAll(".seg button").forEach((b) => b.onclick = () => {
    mode = b.dataset.m;
    box.querySelectorAll(".seg button").forEach((x) => x.classList.toggle("on", x === b));
    $("#l-reg").style.display = mode === "register" ? "" : "none";
    $("#l-go").textContent = mode === "register" ? "登録する" : "ログイン";
  });
  $("#l-go").onclick = async () => {
    try {
      const body = { name: $("#l-name").value, password: $("#l-pw").value };
      if (mode === "register") {
        if (!$("#l-terms").checked) return toast("年齢確認と規約への同意が必要です", true);
        body.birthdate = $("#l-bd").value;
      }
      ME = await api(mode === "register" ? "/api/register" : "/api/login", { body });
      closeModal(); renderMe(); route();
      toast(mode === "register" ? "登録しました！ボーナスポイントを付与しました" : "ログインしました");
    } catch (e) { toast(e.message, true); }
  };
}

function needLogin() {
  if (ME) return false;
  view.innerHTML = `<div class="agegate"><h1>ログインが必要です</h1><p class="muted">この機能を使うにはログインしてください。</p>
    <button class="btn primary" onclick="loginModal()">ログイン / 登録</button></div>`;
  return true;
}

// ------------------------------------------------------------ pages
async function pageHome() {
  const [fresh, popular, tags, chats] = await Promise.all([
    api("/api/characters?sort=new&limit=12"), api("/api/characters?sort=popular&limit=6"), api("/api/tags"),
    ME ? api("/api/chats") : []]);
  view.innerHTML = `
    ${chats.length ? `<h2>つづきから <a href="#/chats">すべて見る ›</a></h2>
      <div class="resume">${chats.filter((h, i) => h.novel || chats.findIndex((x) => x.char_id === h.char_id) === i).slice(0, 8).map((h) => `<a href="#/chat/${h.id}">${coverHTML({ id: h.char_id, name: h.name, cover: h.cover })}
        ${h.waiting ? '<span class="mail">📩 新着</span>' : ""}<b>${esc(h.name)}</b></a>`).join("")}</div>`
      : `<div class="hero"><h1>キャラと出会って、話して、落とそう。</h1><p>選んだ言葉で関係が変わり、結末も変わります。</p></div>`}
    <div class="quick"><button class="btn primary" id="lucky">🎲 今日の相手をおまかせ</button><a class="btn" href="#/album">🏁 エンディング図鑑</a></div>
    <h2>人気のキャラ <a href="#/rankings">ランキングを見る ›</a></h2>${gridHTML(popular, true)}
    <h2>タグでさがす</h2><div class="tags">${tags.map((t) => `<a class="tag" href="#/search?tag=${encodeURIComponent(t.tag)}">#${esc(t.tag)} <small>${t.count}</small></a>`).join("") || '<span class="muted">タグはまだありません</span>'}</div>
    <h2>新着キャラ <a href="#/search">もっと見る ›</a></h2>${gridHTML(fresh)}
    ${ME && !ME.nsfw ? `<p class="muted" style="margin-top:24px">R18キャラはマイページで「NSFW表示」をONにすると表示されます。</p>` : ""}`;
  $("#lucky").onclick = async () => {
    const all = await api("/api/characters?sort=new&limit=100");
    const met = new Set(chats.map((h) => h.char_id));
    const pool = all.some((c) => !met.has(c.id)) ? all.filter((c) => !met.has(c.id)) : all;  // prefer someone new
    if (pool.length) location.hash = `#/c/${pool[Math.floor(Math.random() * pool.length)].id}`;
  };
}

const KIND = { good: "💖", bad: "💔", secret: "🗝" };
const endingRows = (es) => es.map((e) => `<div class="ending ${e.got ? "got " + e.kind : ""}"><span>${e.got ? KIND[e.kind] || "🏁" : "🔒"}</span>
  <div><b>${esc(e.title)}</b><div class="muted">${e.got ? esc(e.got.slice(0, 10)) + " 到達" : "ヒント：" + esc(e.hint)}</div></div></div>`).join("");

async function pageAlbum() {
  if (needLogin()) return;
  const list = await api("/api/album");
  const n = (c) => c.endings.filter((e) => e.got).length;
  const all = list.reduce((a, c) => a + c.endings.length, 0), got = list.reduce((a, c) => a + n(c), 0);
  view.innerHTML = `<h1>エンディング図鑑</h1>
    <p class="muted">会話でパラメータが条件に届くと解放されます。</p>
    <div class="albumbar"><div class="bar"><i style="width:${all ? 100 * got / all : 0}%"></i></div><b>${got} / ${all}</b></div>
    ${[...list].sort((a, b) => n(b) - n(a)).map((c) => `<div class="sec albumrow"><a href="#/c/${c.id}">${avatarHTML(c)}<b>${esc(c.name)}</b><span class="muted">${n(c)}/${c.endings.length}</span></a>${endingRows(c.endings)}</div>`).join("")}`;
}

async function pageSearch(params) {
  const q = params.get("q") || "", tag = params.get("tag") || "", sort = params.get("sort") || "new";
  const [list, tags] = await Promise.all([
    api(`/api/characters?sort=${sort}&q=${encodeURIComponent(q)}&tag=${encodeURIComponent(tag)}&limit=60`), api("/api/tags")]);
  const link = (o) => { const p = new URLSearchParams({ q, tag, sort, ...o }); for (const [k, v] of [...p]) if (!v) p.delete(k); return "#/search?" + p; };
  view.innerHTML = `
    <h1>キャラをさがす</h1>
    <form class="searchbar" id="sf"><input type="text" id="sq" placeholder="名前・紹介文・タグで検索" value="${esc(q)}"><button class="btn primary">検索</button></form>
    <div class="tags" style="margin-bottom:14px">${tags.map((t) => `<a class="tag ${t.tag === tag ? "on" : ""}" href="${link({ tag: t.tag === tag ? "" : t.tag })}">#${esc(t.tag)}</a>`).join("")}</div>
    <div class="seg">${[["new", "新着"], ["popular", "人気"], ["likes", "いいね順"]].map(([k, l]) => `<button class="${sort === k ? "on" : ""}" onclick="location.hash='${link({ sort: k })}'">${l}</button>`).join("")}</div>
    <p class="muted">${list.length} 件${tag ? ` ・ #${esc(tag)}` : ""}</p>
    ${gridHTML(list)}`;
  $("#sf").onsubmit = (e) => { e.preventDefault(); location.hash = link({ q: $("#sq").value }); };
}

async function pageRankings(params) {
  const sort = params.get("sort") || "popular";
  const list = await api(`/api/characters?sort=${sort}&limit=30`);
  view.innerHTML = `<h1>ランキング</h1>
    <div class="seg">${[["popular", "総合"], ["likes", "いいね"]].map(([k, l]) => `<button class="${sort === k ? "on" : ""}" onclick="location.hash='#/rankings?sort=${k}'">${l}</button>`).join("")}</div>
    ${gridHTML(list, true)}`;
}

async function pageCharacter(id) {
  let c;
  try { c = await api(`/api/characters/${id}`); }
  catch (e) { view.innerHTML = `<div class="agegate"><h1>表示できません</h1><p class="muted">${esc(e.message)}</p><a class="btn" href="#/me">マイページへ</a></div>`; return; }
  const [comments, album] = await Promise.all([api(`/api/characters/${id}/comments`), ME ? api(`/api/album?char_id=${+id}`) : []]);
  const sec = (t, v) => v ? `<div class="sec"><h3>${t}</h3><p>${esc(v.replaceAll("{{user}}", ME ? ME.name : "あなた"))}</p></div>` : "";
  view.innerHTML = `
    <div class="detail">
      <div>${coverHTML(c, true)}</div>
      <div>
        ${c.nsfw ? '<span class="badge">R18</span> ' : ""}${!c.public ? '<span class="badge" style="background:#555">非公開</span>' : ""}${c.hidden ? ' <span class="badge" style="background:#a33">運営により非表示</span>' : ""}
        <h1>${esc(c.name)}</h1>
        <div class="muted">${c.age}歳 ・ 作者 ${esc(c.owner_name || "?")} ・ 💬 ${c.chat_count} ・ ♥ <span id="lk">${c.likes}</span></div>
        <p>${esc(c.tagline)}</p>
        <div class="tags">${(c.tags || "").split(",").filter(Boolean).map((t) => `<a class="tag" href="#/search?tag=${encodeURIComponent(t)}">#${esc(t)}</a>`).join("")}</div>
        <div class="actions">
          <button class="btn primary" id="start">💬 会話をはじめる</button>
          <button class="btn" id="like">${c.liked ? "♥ いいね済み" : "♡ いいね"}</button>
          ${c.can_edit ? `<a class="btn" href="#/edit/${c.id}">編集</a>` : ""}
          <button class="btn small danger" onclick="reportModal('character', ${c.id})">通報</button>
        </div>
        ${sec("プロフィール", c.profile)}${sec("性格・話し方", c.personality)}${sec("世界観", c.world)}${sec("はじまりの状況", c.scenario)}
        ${sec("最初のひとこと", c.first_message)}
        ${(() => { try { const st = JSON.parse(c.stats || "[]"); return st.length ? `<div class="sec"><h3>パラメータ</h3><p>${st.map((x) => `${esc(x.name)}：初期 ${x.init}（${x.min}〜${x.max}）`).join("\n")}</p></div>` : ""; } catch { return ""; } })()}
        ${album.length ? `<div class="sec"><h3>エンディング</h3>${endingRows(album[0].endings)}</div>` : ""}
        <h2>コメント</h2>
        <div class="sec">${comments.map((m) => `<div class="comment"><div class="who"><span>${esc(m.name)} ・ ${esc(m.created.slice(0, 10))}</span><a href="javascript:reportModal('comment', ${m.id})">通報</a></div>${esc(m.body)}</div>`).join("") || '<p class="muted">まだコメントはありません</p>'}</div>
      </div>
    </div>
    ${ME ? `<form class="cmbar" id="cmf"><input type="text" id="cm" placeholder="コメントを書く" maxlength="500" enterkeyhint="send"><button class="btn primary" id="cmgo">送信</button></form>` : ""}`;
  $("#start").onclick = async () => {
    if (!ME) return loginModal("会話するにはログインしてください");
    let alloc = [];
    try { alloc = JSON.parse(c.stats || "[]").filter((x) => x.alloc); } catch { alloc = []; }
    const go = async (vals) => {
      try { const r = await api("/api/chats", { body: { char_id: c.id, alloc: vals } }); closeModal(); location.hash = `#/chat/${r.id}`; }
      catch (e) { toast(e.message, true); }
    };
    if (!alloc.length) return go(undefined);
    allocModal(alloc, go);
  };
  $("#like").onclick = async () => {
    if (!ME) return loginModal();
    const r = await api(`/api/characters/${c.id}/like`, { body: {} });
    $("#like").textContent = r.liked ? "♥ いいね済み" : "♡ いいね"; $("#lk").textContent = r.likes;
  };
  if (ME) $("#cmf").onsubmit = async (ev) => {
    ev.preventDefault();
    const body = $("#cm").value.trim();
    if (!body) return;
    $("#cmgo").disabled = true;
    try { await api(`/api/characters/${c.id}/comments`, { body: { body } }); await pageCharacter(id); toast("コメントしました"); }
    catch (e) { toast(e.message, true); $("#cmgo").disabled = false; }
  };
}

// Distribute a fixed pool of points over the character's "alloc" stats before the chat starts
function allocModal(stats, done) {
  const budget = stats.reduce((a, x) => a + x.init, 0);
  const box = modal(`<h2>性格を決める</h2>
    <p class="muted">合計 ${budget} ポイントを振り分けてください。会話の中でも少しずつ変わっていきます。</p>
    ${stats.map((x, i) => `<label class="f">${esc(x.name)} <b id="av${i}">${x.init}</b></label>
      <input type="range" id="ar${i}" min="${x.min}" max="${x.max}" value="${x.init}" style="width:100%">`).join("")}
    <p id="arest" class="muted"></p>
    <div style="margin-top:14px;display:flex;gap:8px;justify-content:flex-end"><button class="btn" onclick="closeModal()">やめる</button><button class="btn primary" id="ago">この性格ではじめる</button></div>`);
  const vals = () => stats.map((x, i) => +$(`#ar${i}`, box).value);
  const upd = (changed) => {
    let v = vals(), over = v.reduce((a, b) => a + b, 0) - budget;
    if (over > 0 && changed !== undefined) { const el = $(`#ar${changed}`, box); el.value = +el.value - over; v = vals(); }
    v.forEach((n, i) => { $(`#av${i}`, box).textContent = n; });
    $("#arest", box).textContent = `残り ${budget - v.reduce((a, b) => a + b, 0)} ポイント`;
  };
  stats.forEach((x, i) => $(`#ar${i}`, box).addEventListener("input", () => upd(i)));
  upd();
  $("#ago", box).onclick = () => done(Object.fromEntries(stats.map((x, i) => [x.name, vals()[i]])));
}

function reportModal(type, id) {
  if (!ME) return loginModal("通報するにはログインしてください");
  const box = modal(`<h2>通報する</h2>
    <p class="muted">運営が確認して対応します。実在人物の性的な画像・未成年を思わせる内容・権利侵害などを見つけたら教えてください。</p>
    <select id="rp-kind"><option>未成年を思わせる内容</option><option>実在人物・ディープフェイク</option><option>権利侵害</option><option>暴力・差別</option><option>スパム</option><option>その他</option></select>
    <label class="f">詳細</label><textarea id="rp-text"></textarea>
    <div style="margin-top:14px;display:flex;gap:8px;justify-content:flex-end"><button class="btn" onclick="closeModal()">やめる</button><button class="btn primary" id="rp-go">送信</button></div>`);
  $("#rp-go", box).onclick = async () => {
    try {
      await api("/api/reports", { body: { target_type: type, target_id: id, reason: `[${$("#rp-kind").value}] ${$("#rp-text").value}` } });
      closeModal(); toast("通報を受け付けました。ありがとうございます");
    } catch (e) { toast(e.message, true); }
  };
}

async function pageChats() {
  if (needLogin()) return;
  const list = await api("/api/chats");
  view.innerHTML = `<h1>トーク</h1><div class="chatlist">${list.map((h) => `
    <div class="row"><a class="rowlink" href="#/chat/${h.id}">${avatarHTML({ name: h.name, cover: h.cover })}
      <div class="t"><b>${esc(h.name)}</b> ${h.waiting ? '<span class="badge mailb">📩 新着</span> ' : ""}${h.branch ? '<span class="badge" style="background:#4b6">🌿分岐</span> ' : ""}${h.nsfw ? '<span class="badge">R18</span>' : ""}<div class="last">${esc(h.last || "")}</div></div>
      <span class="muted">${esc((h.updated || "").slice(5, 16).replace("T", " "))}</span></a>
      <button type="button" class="delchat" data-del="${h.id}" title="このトークを削除" aria-label="削除">🗑</button></div>`).join("") || '<p class="muted">まだトークはありません。キャラのページから会話をはじめよう。</p>'}</div>`;
  view.querySelectorAll("[data-del]").forEach((b) => b.onclick = async (e) => {
    e.preventDefault(); e.stopPropagation();
    if (!(await askConfirm("このトークを削除しますか？（元に戻せません）", "削除する"))) return;
    try { await api(`/api/chats/${b.dataset.del}`, { method: "DELETE" }); toast("削除しました"); pageChats(); }
    catch (err) { toast(err.message, true); }
  });
}

let streaming = false;
async function pageChat(id) {
  if (needLogin()) return;
  let d;
  try { d = await api(`/api/chats/${id}`); } catch (e) { view.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  const ch = d.character;
  const nv = d.novel;
  document.body.classList.toggle("novelchat", !!nv);
  view.innerHTML = `<div class="chatwrap">
    <div class="chathead">${nv
      ? `<a href="#/novel/${nv.slug}" class="nvback" title="作品ページへ">📖</a><div class="nm">${esc(nv.title)}<div class="muted">第${nv.chapter}話の続きから ・ ▶の選択肢をタップ、または自由に行動を書けます</div></div>`
      : `<a href="#/c/${ch.id}">${avatarHTML(ch)}</a><div class="nm">${esc(ch.name)}<div class="muted">${esc(ch.tagline)}</div></div>`}
      <button class="btn small" id="cset" title="このトークの設定" aria-label="設定">⚙</button>
      <button class="btn small" id="regen" title="最後の返事を作り直す" aria-label="作り直す">↻</button>
</div>
    <div class="stats" id="stats"></div>
    <div class="log" id="log"></div>
  </div>`;
  // The composer lives in the bottom dock together with the tab bar, so it never scrolls away.
  $("#dockslot").innerHTML = `<div class="choices" id="choices"></div>
    <div class="tools" id="tools">
      ${d.waiting ? `<button type="button" data-t="greet" class="hot">📩 メッセージが届いています</button>` : ""}
      ${nv ? "" : `<button type="button" data-t="voice">💭 心の声</button>`}
      <button type="button" data-t="event">🎲 イベント</button>
      ${ch.nsfw && !nv ? `<button type="button" data-t="situ">💋 シチュ</button>` : ""}
      <button type="button" data-t="suggest">💡 返しの候補</button>
      <button type="button" data-t="cont">⏩ 続けて</button>
    </div><form class="composer" id="cf"><textarea id="ci" rows="1" placeholder="メッセージ（${d.cost} pt）"></textarea><button class="btn primary" id="cs">送信</button></form>`;
  setDockHeight();
  if (location.hash.includes("debug")) showViewportDebug();
  const log = $("#log");
  const renderStats = (state, deltas = {}) => {
    if (!d.stats || !d.stats.length) return;
    $("#stats").innerHTML = d.stats.map((st) => {
      const v = state[st.name], pct = Math.round(100 * (v - st.min) / (st.max - st.min));
      const dv = deltas[st.name];
      return `<div class="stat"><span class="sn">${esc(st.name)}</span><div class="bar"><i style="width:${pct}%"></i></div>
        <b>${v}</b>${dv ? `<span class="dv ${dv > 0 ? "up" : "down"}">${dv > 0 ? "+" : ""}${dv}</span>` : ""}</div>`;
    }).join("");
  };
  renderStats(d.state || {});
  // Supporting cast (e.g. the husband): lines like 蒼介「…」 get their own bubble with their icon
  const cast = d.cast || [];
  const castSegments = (text) => {
    const segs = [];
    for (const line of text.split("\n")) {
      const t = line.replace(/^\s*[（(][^）)]*[）)]\s*/, "");
      const who = cast.find((c) => t.startsWith(c.name + "「") || t.startsWith(c.name + "：") || t.startsWith(c.name + ":"));
      const last = segs[segs.length - 1];
      if (who) segs.push({ who, text: line.replace(who.name, "").replace(/^\s*[：:]\s*/, "") });
      else if (last && !last.who) last.text += "\n" + line;
      else segs.push({ who: null, text: line });
    }
    return segs.map((s) => ({ ...s, text: s.text.replace(/^\n+|\s+$/g, "") })).filter((s) => fmtMsg(s.text).trim());
  };
  const paint = (el, m) => {
    if (m.role === "event") { el.innerHTML = `<div class="evline">🎲 ${esc(m.content)}</div>`; if (m.id) el.querySelector(".evline").onclick = () => msgMenu(m); return; }
    const ep = m.role === "assistant" && m.content.startsWith("🏁 ");
    el.classList.toggle("epilogue", ep);
    const ops = m.id ? `<button type="button" class="ops" aria-label="メニュー">⋯</button>` : "";
    const segs = m.role === "assistant" && !nv && cast.length ? castSegments(m.content) : [];
    if (segs.some((s) => s.who)) {
      el.classList.add("multi");
      el.innerHTML = `<div class="subs">${segs.map((s) => `<div class="sub${s.who ? " cast" : ""}">${avatarHTML(s.who || ch)}<div class="bubble">${s.who ? `<div class="who">${esc(s.who.name)}</div>` : ""}${fmtMsg(s.text)}</div></div>`).join("")}</div>${ops}`;
    } else {
      el.classList.remove("multi");
      el.innerHTML = `${m.role === "assistant" && !nv ? avatarHTML(ch) : ""}<div class="bubble">${fmtMsg(m.content)}</div>${ops}`;
    }
    if (m.voice) addVoice(el, m.voice);
    const op = el.querySelector(".ops"); if (op) op.onclick = () => msgMenu(m);
  };
  const addVoice = (el, text) => {
    let v = el.querySelector(".voice");
    if (!v) { v = document.createElement("div"); v.className = "voice"; (el.querySelector(".subs") || el.querySelector(".bubble")).appendChild(v); }
    v.textContent = "💭 " + text;
  };
  // Rewind / branch / edit from any message
  function msgMenu(m) {
    if (streaming) return;
    const box = modal(`<h2>このメッセージ</h2><div class="menu">
      ${m.role === "user" ? '<button class="btn" data-a="edit">✏️ 書き直して送りなおす</button>' : ""}
      <button class="btn" data-a="rewind">⏪ ここまで巻き戻す</button>
      <button class="btn" data-a="branch">🌿 ここから別ルートを作る（今のトークは残る）</button>
      ${m.role === "event" ? "" : '<button class="btn" data-a="report">🚩 通報</button>'}
      <button class="btn" data-a="close">閉じる</button></div>`);
    box.querySelectorAll("[data-a]").forEach((b) => b.onclick = async () => {
      const a = b.dataset.a; closeModal();
      try {
        if (a === "report") reportModal("message", m.id);
        if (a === "branch") { const r = await api(`/api/chats/${id}/branch`, { body: { id: m.id } }); toast("別ルートを作りました"); location.hash = `#/chat/${r.id}`; }
        if (a === "rewind" || a === "edit") {
          if (!(await askConfirm(a === "edit" ? "この発言と、これより後の会話を消して書き直しますか？" : "これより後の会話を消しますか？（残したいときは「別ルート」）", "消して戻る"))) return;
          await api(`/api/chats/${id}/rewind`, { body: { id: m.id, inclusive: a === "edit" } });
          await pageChat(id);
          if (a === "edit") { $("#ci").value = m.content; $("#ci").dispatchEvent(new Event("input")); $("#ci").focus(); }
        }
      } catch (e) { toast(e.message, true); }
    });
  }
  // ‹ 2/3 › under the newest reply when it has been regenerated
  const showAlts = (el, m) => {
    log.querySelectorAll(".alts").forEach((x) => x.remove());
    if (!el || !m || m.role !== "assistant" || !(m.alts > 1)) return;
    const n = document.createElement("div"); n.className = "alts";
    n.innerHTML = `<button type="button" aria-label="前の返事">‹</button><span>${m.alt + 1}/${m.alts}</span><button type="button" aria-label="次の返事">›</button>`;
    const go = async (step) => {
      if (streaming) return;
      const i = m.alt + step;
      if (i < 0) return;
      if (i >= m.alts) return regen();
      try {
        const r = await api(`/api/chats/${id}/alt`, { body: { id: m.id, index: i } });
        Object.assign(m, { content: r.content, alt: r.alt, alts: r.alts, voice: "" });
        paint(el, m); renderStats(r.state); showChoices(m.content); showAlts(el, m);
      } catch (e) { toast(e.message, true); }
    };
    const [p, q] = n.querySelectorAll("button"); p.onclick = () => go(-1); q.onclick = () => go(1); p.disabled = m.alt === 0;
    el.after(n);
  };
  let lastMsg = d.messages[d.messages.length - 1] || null;
  const add = (m) => {
    const el = document.createElement("div");
    el.className = `msg ${m.role}`;
    paint(el, m);
    log.appendChild(el); log.scrollTop = log.scrollHeight;
    return el.querySelector(".bubble");
  };
  d.messages.forEach(add);
  showAlts(log.lastElementChild, lastMsg);
  const showEnding = (e, fresh) => {
    const box = document.createElement("div"); box.className = `endcard ${e.kind}`;
    box.innerHTML = `<small>${fresh ? "ENDING UNLOCKED" : "到達済みのエンディング"}</small><b>${KIND[e.kind] || "🏁"} ${esc(e.title)}</b>
      <button type="button" class="btn small primary">エピローグを読む</button><div class="muted">このまま会話も続けられます</div>`;
    box.querySelector("button").onclick = () => { if (!streaming) { box.remove(); run({ epilogue: e.id }); } };
    log.appendChild(box); log.scrollTop = log.scrollHeight;
  };
  // an ending whose epilogue has not been read yet
  (d.endings || []).filter((e) => !d.messages.some((m) => m.content.startsWith(`🏁 ${e.title}\n`))).slice(-1).forEach((e) => showEnding(e, false));
  let sinceEvent = 0;
  for (const m of d.messages) { if (m.role === "event") sinceEvent = 0; else if (m.role === "user") sinceEvent++; }
  const markEvent = () => { const b = $('[data-t="event"]'); if (b) b.classList.toggle("hot", sinceEvent >= 8); };
  markEvent();
  // ▶ lines in the newest narrator message become tap-to-send buttons
  const showChoices = (text) => {
    const box = $("#choices"); if (!box) return;
    const opts = text ? text.split("\n").map((l) => l.trim()).filter((l) => /^[▶►]/.test(l)).map((l) => l.replace(/^[▶►]\s*/, "")).slice(0, 4) : [];
    box.innerHTML = opts.map((o) => `<button type="button" class="choice">${esc(o)}</button>`).join("");
    box.querySelectorAll(".choice").forEach((b) => b.onclick = () => { if (!streaming) { box.innerHTML = ""; run({ text: b.textContent }); } });
    setDockHeight();
  };
  const lastA = [...d.messages].reverse().find((m) => m.role === "assistant");
  if (lastA && d.messages[d.messages.length - 1] === lastA) showChoices(lastA.content);
  const ci = $("#ci");
  ci.addEventListener("input", () => { ci.style.height = "auto"; ci.style.height = Math.min(ci.scrollHeight + 2, 140) + "px"; });
  ci.addEventListener("focus", () => setTimeout(() => { log.scrollTop = log.scrollHeight; }, 300));
  ci.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#cf").requestSubmit(); } });

  async function run(body) {
    if (streaming) return;
    streaming = true; $("#cs").disabled = true; showChoices(""); showAlts();
    const btns = [...document.querySelectorAll("#tools button")]; btns.forEach((b) => { b.disabled = true; });
    let bubble = null, redoEl = null; const old = lastMsg;
    try {
      const r = await fetch(`/api/chats/${id}/send`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (!r.ok) { const j = await r.json().catch(() => ({})); throw new Error(j.detail || `HTTP ${r.status}`); }
      let mine = null;
      if (body.text || body.event) {
        mine = { role: body.event ? "event" : "user", content: body.event || body.text };
        add(mine); mine.el = log.lastElementChild; lastMsg = mine;
        sinceEvent = body.event ? 0 : sinceEvent + 1; markEvent();
      }
      if (body.regenerate && old && old.role === "assistant") { redoEl = [...log.querySelectorAll(".msg.assistant")].pop(); redoEl.style.display = "none"; }
      bubble = add({ role: "assistant", content: "" }); bubble.classList.add("typing");
      let text = "";
      const reader = r.body.getReader(); const dec = new TextDecoder(); let buf = "";
      for (;;) {
        const { value, done } = await reader.read(); if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf("\n\n")) >= 0) {
          const line = buf.slice(0, i); buf = buf.slice(i + 2);
          if (!line.startsWith("data:")) continue;
          const ev = JSON.parse(line.slice(5));
          if (ev.user_id && mine) { mine.id = ev.user_id; paint(mine.el, mine); }
          if (ev.delta) { text += ev.delta; bubble.innerHTML = fmtMsg(text); log.scrollTop = log.scrollHeight; }
          if (ev.done) { const mel = bubble.closest(".msg"); if (redoEl) { redoEl.remove(); redoEl = null; } lastMsg = { role: "assistant", content: ev.content, id: ev.id, alt: ev.alt, alts: ev.alts }; paint(mel, lastMsg); showAlts(mel, lastMsg); if (ev.ending) showEnding(ev.ending, true); bubble = mel.querySelector(".bubble"); log.scrollTop = log.scrollHeight; showChoices(ev.content); setPoints(ev.points); if (ev.state) { d.state = ev.state; renderStats(ev.state, ev.deltas || {}); } }
          if (ev.error) { bubble.parentElement.remove(); setPoints(ev.points); toast(ev.error, true); }
        }
      }
    } catch (e) { toast(e.message, true); if (body.text) ci.value = body.text; }
    finally {
      if (bubble) bubble.classList.remove("typing");
      if (redoEl) { redoEl.style.display = ""; showAlts(redoEl, old); }  // regeneration failed: the old reply is still there
      streaming = false; if ($("#cs")) $("#cs").disabled = false;
      btns.forEach((b) => { b.disabled = false; });
    }
  }
  const regen = () => { if (lastMsg) run({ regenerate: true }); };
  $("#cf").onsubmit = (e) => { e.preventDefault(); const t = ci.value.trim(); if (!t) return; ci.value = ""; ci.style.height = ""; run({ text: t }); };
  $("#regen").onclick = regen;
  // Helper buttons that ask the model something without adding a turn
  const helper = async (btn, label, fn) => {
    if (streaming) return;
    streaming = true; const old = btn.innerHTML; btn.innerHTML = label; btn.disabled = true;
    try { return await fn(); } catch (e) { toast(e.message, true); }
    finally { streaming = false; btn.innerHTML = old; btn.disabled = false; }
  };
  const TOOL = {
    greet: (b) => { b.remove(); setDockHeight(); run({ greet: true }); },
    cont: () => run({ cont: true }),
    suggest: async (b) => {
      const r = await helper(b, "💡 考え中…", () => api(`/api/chats/${id}/suggest`, { body: {} }));
      if (r) showChoices(r.options.map((o) => "▶" + o).join("\n"));
    },
    voice: async (b) => {
      const el = [...log.querySelectorAll(".msg.assistant")].pop();
      if (!lastMsg || lastMsg.role !== "assistant" || !el) return toast("キャラの返事のあとに聞けます");
      const m = lastMsg, r = await helper(b, "💭 耳をすませ中…", () => api(`/api/chats/${id}/voice`, { body: { id: m.id } }));
      if (r) { m.voice = r.voice; addVoice(el, r.voice); log.scrollTop = log.scrollHeight; }
    },
    situ: async (b) => {
      const r = await helper(b, "💋 読み込み中…", () => api(`/api/chats/${id}/situations`));
      if (!r) return;
      const list = r.situations;
      if (!list.length) return toast("このキャラで使えるシチュはありません");
      const box = modal(`<h2>シチュエーション</h2><p class="muted">選ぶと、今のトークがその場面に切り替わります。</p>
        <button class="btn primary" id="sirnd">🎰 おまかせで始める</button>
        <div class="situs">${list.map((s, i) => `<button type="button" class="situ" data-i="${i}"><b>${s.own ? "★ " : ""}${esc(s.title)}</b><span>${esc(s.text)}</span></button>`).join("")}</div>`);
      const go = (s) => { closeModal(); run({ event: `【${s.title}】${s.text}` }); };
      $("#sirnd", box).onclick = () => go(list[Math.floor(Math.random() * list.length)]);
      box.querySelectorAll(".situ").forEach((x) => x.onclick = () => go(list[+x.dataset.i]));
    },
    event: async (b) => {
      const r = await helper(b, "🎲 カードを配っています…", () => api(`/api/chats/${id}/events`, { body: {} }));
      if (!r) return;
      const ICON = { "甘い": "🌸", "ハプニング": "⚡", "急展開": "🔥" };
      const box = modal(`<h2>イベントカード</h2><p class="muted">1枚選んでめくってください。</p>
        <div class="cards">${r.cards.map((c, i) => `<button type="button" class="evcard" data-i="${i}"><i>${ICON[c.kind] || "🎲"}</i>${esc(c.kind)}</button>`).join("")}</div>
        <div id="evres"></div>`);
      box.querySelectorAll(".evcard").forEach((x) => x.onclick = () => {
        const c = r.cards[+x.dataset.i];
        box.querySelectorAll(".evcard").forEach((y) => { y.disabled = true; y.classList.toggle("sel", y === x); });
        $("#evres", box).innerHTML = `<b>${esc(c.title)}</b><p>${esc(c.text)}</p>
          <div style="display:flex;gap:8px;justify-content:flex-end"><button class="btn" id="evno">やめておく</button><button class="btn primary" id="evgo">起こす！</button></div>`;
        $("#evno", box).onclick = closeModal;
        $("#evgo", box).onclick = () => { closeModal(); run({ event: `【${c.title}】${c.text}` }); };
      });
    },
  };
  document.querySelectorAll("#tools button").forEach((b) => b.onclick = () => { if (!streaming) { ci.blur(); TOOL[b.dataset.t](b); } });
  $("#cset").onclick = () => {
    const len = d.chat.reply_len || "";
    const box = modal(`<h2>このトークの設定</h2>
      <label class="f">返事の長さ</label><select id="st-len">${[["", "ふつう"], ["short", "短め（LINE風にテンポよく）"], ["long", "長め（小説風にじっくり）"]].map(([v, l]) => `<option value="${v}" ${v === len ? "selected" : ""}>${l}</option>`).join("")}</select>
      <label class="f">演出メモ<small>展開の希望・雰囲気・してほしい話し方など</small></label>
      <textarea id="st-note" maxlength="500" placeholder="例：もっと焦らしてほしい。関西弁で。来週ふたりで旅行に行く流れにしたい。">${esc(d.chat.note || "")}</textarea>
      <div style="margin-top:14px;display:flex;gap:8px;justify-content:flex-end"><button class="btn" onclick="closeModal()">やめる</button><button class="btn primary" id="st-go">保存</button></div>`);
    $("#st-go", box).onclick = async () => {
      try { Object.assign(d.chat, await api(`/api/chats/${id}/settings`, { body: { note: $("#st-note").value, reply_len: $("#st-len").value } })); closeModal(); toast("次の返事から反映されます"); }
      catch (e) { toast(e.message, true); }
    };
  };
}

const statsToText = (v) => { try { return JSON.parse(v || "[]").map((x) => [x.name, x.init, x.min, x.max, x.step].join(",")).join("\n"); } catch { return ""; } };
const EMPTY = { name: "", age: 20, tagline: "", profile: "", personality: "", world: "", scenario: "", first_message: "", examples: "", tags: "", nsfw: 0, cover: "", public: 1 };
async function pageEdit(id) {
  if (needLogin()) return;
  const c = id ? await api(`/api/characters/${id}`) : { ...EMPTY };
  const fld = (k, label, hint = "", ta = true) => `<label class="f">${label}${hint ? `<small>${hint}</small>` : ""}</label>
    ${ta ? `<textarea id="f-${k}">${esc(c[k])}</textarea>` : `<input type="text" id="f-${k}" value="${esc(c[k])}">`}`;
  view.innerHTML = `<div class="form">
    <h1>${id ? "キャラを編集" : "キャラをつくる"}</h1>
    <div class="covergen">
      <div id="cv">${coverHTML(c)}</div>
      <div>
        <label class="f" style="margin-top:0">立ち絵を生成 <small>英語タグがおすすめ・${STATUS.cost_image} pt</small></label>
        <textarea id="ip" style="min-height:70px" placeholder="1girl, long silver hair, red eyes, gothic dress, night city, upper body, smile"></textarea>
        <div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap">
          <button class="btn" id="igen">🎨 生成する</button>
          <button class="btn small" id="iclear">画像をはずす</button>
        </div>
        <p class="muted" id="istat">${STATUS.comfy ? "" : "※ 画像生成サーバー(ComfyUI)に接続できていません"}</p>
      </div>
    </div>
    <div class="row2">
      <div><label class="f">名前</label><input type="text" id="f-name" value="${esc(c.name)}" maxlength="40"></div>
      <div><label class="f">年齢 <small>18歳以上</small></label><input type="number" id="f-age" min="18" value="${esc(c.age)}"></div>
    </div>
    ${fld("tagline", "ひとこと紹介", "一覧に出る短い説明", false)}
    ${fld("tags", "タグ", "カンマかスペース区切り", false)}
    ${fld("profile", "プロフィール", "見た目・立場・経歴など")}
    ${fld("personality", "性格・話し方", "口調・一人称・口癖など")}
    ${fld("world", "世界観")}
    ${fld("scenario", "はじまりの状況", "会話がどんな場面から始まるか")}
    ${fld("first_message", "最初のひとこと", "{{user}} はユーザー名に置き換わります")}
    ${fld("examples", "会話例", "キャラの話し方のお手本。例: ユーザー: … / キャラ: …")}
    <label class="f">パラメータ<small>好感度など。1行に1つ「名前,初期値,最小,最大,1回の最大変動」。数値ごとの態度の変化は性格欄に書く</small></label>
    <textarea id="f-stats" style="min-height:60px" placeholder="親密度,100,0,200,5">${esc(statsToText(c.stats))}</textarea>
    <label class="check"><input type="checkbox" id="f-nsfw" ${c.nsfw ? "checked" : ""}> R18（大人向け）キャラにする</label>
    <label class="check"><input type="checkbox" id="f-public" ${c.public ? "checked" : ""}> みんなに公開する</label>
    <label class="check"><input type="checkbox" id="f-real" ${id ? "checked" : ""}> 実在の人物・他作品のキャラクターではありません</label>
    <div class="notice">キャラクターは全員18歳以上の架空の人物にしてください。R18キャラでは未成年を思わせる設定・言葉は使えません。実在人物を性的に扱う投稿は禁止です。</div>
    <div style="display:flex;gap:8px;margin-top:18px">
      <button class="btn primary" id="save">${id ? "保存する" : "公開する"}</button>
      ${id ? `<a class="btn" href="#/c/${id}">キャンセル</a><button class="btn danger" id="delc">削除</button>` : ""}
    </div></div>`;
  let cover = c.cover || "";
  const refreshCover = () => { $("#cv").innerHTML = coverHTML({ ...c, cover, name: $("#f-name").value || c.name }); };
  $("#igen").onclick = async () => {
    const b = $("#igen"); b.disabled = true; $("#istat").textContent = "生成中…（20〜40秒くらい）";
    try {
      const r = await api("/api/images/generate", { body: { prompt: $("#ip").value, nsfw: $("#f-nsfw").checked } });
      cover = r.url; setPoints(r.points); refreshCover(); $("#istat").textContent = "できました！気に入らなければもう一度生成できます";
    } catch (e) { $("#istat").textContent = ""; toast(e.message, true); }
    finally { b.disabled = false; }
  };
  $("#iclear").onclick = () => { cover = ""; refreshCover(); };
  $("#save").onclick = async () => {
    const body = { stats: $("#f-stats").value, cover, nsfw: $("#f-nsfw").checked, public: $("#f-public").checked ? 1 : 0, not_real_person: $("#f-real").checked };
    for (const k of ["name", "age", "tagline", "tags", "profile", "personality", "world", "scenario", "first_message", "examples"]) body[k] = $("#f-" + k).value;
    try {
      const r = id ? await api(`/api/characters/${id}`, { method: "PUT", body }) : await api("/api/characters", { body });
      toast("保存しました"); location.hash = `#/c/${r.id}`;
    } catch (e) { toast(e.message, true); }
  };
  if (id) $("#delc").onclick = async () => {
    if (!confirm("このキャラを削除しますか？")) return;
    await api(`/api/characters/${id}`, { method: "DELETE" }); location.hash = "#/me";
  };
}

async function pageMe() {
  if (needLogin()) return;
  ME = await api("/api/me"); renderMe();
  const [mine, shop, hist] = await Promise.all([api("/api/characters?mine=1&limit=100"), api("/api/shop"), api("/api/me/points")]);
  view.innerHTML = `
    <h1>マイページ</h1>
    <div class="sec"><h3>名前</h3>
      <p class="muted" style="margin-top:0">キャラはこの名前でキミを呼びます（会話中の {{user}}）</p>
      <form id="nmf" style="display:flex;gap:8px"><input type="text" id="nm" maxlength="20" value="${esc(ME.name)}"><button class="btn primary">変更</button></form></div>
    <div class="sec">
      <h3>ポイント</h3>
      <p style="font-size:26px;font-weight:800">🪙 ${ME.points} pt</p>
      <p class="muted">チャット 1回 ${STATUS.cost_chat} pt ・ 画像生成 1枚 ${STATUS.cost_image} pt</p>
      <div style="margin-top:10px"><button class="btn primary" id="bonus" ${ME.bonus_ready ? "" : "disabled"}>${ME.bonus_ready ? "🎁 今日のログインボーナスを受け取る" : "今日のボーナスは受け取り済み"}</button></div>
    </div>
    <div class="sec"><h3>ポイント購入 <span class="badge" style="background:#555">試作：決済はダミーです</span></h3>
      <div class="shop">${shop.map((s) => `<div class="item"><b>${s.points} pt</b><div class="muted">¥${s.yen}</div><button class="btn small" style="margin-top:8px" data-buy="${s.id}">購入</button></div>`).join("")}</div></div>
    <div class="sec"><h3>表示設定</h3>
      <label class="check"><input type="checkbox" id="nsfw" ${ME.nsfw ? "checked" : ""}> NSFW（R18）キャラを表示する・大人向けの会話を許可する</label>
      <p class="muted">18歳以上のアカウントのみ変更できます。</p></div>
    <h2>自分のキャラ <a href="#/create">＋ 新しくつくる</a></h2>${gridHTML(mine)}
    <h2>ポイント履歴</h2>
    <div class="sec">${hist.map((h) => `<div class="comment"><div class="who"><span>${esc(h.reason)}</span><span>${esc(h.created.replace("T", " "))}</span></div><b style="color:${h.delta > 0 ? "var(--ok)" : "var(--sub)"}">${h.delta > 0 ? "+" : ""}${h.delta}</b></div>`).join("")}</div>
    <div style="margin-top:20px;display:flex;gap:8px">
      ${ME.is_admin ? '<a class="btn" href="#/admin">🛡 通報の管理</a>' : ""}
      ${ME.single_user ? "" : '<button class="btn" id="logout">ログアウト</button>'}</div>`;
  $("#nmf").onsubmit = async (e) => {
    e.preventDefault();
    try { await api("/api/me/name", { body: { name: $("#nm").value } }); ME = await api("/api/me"); renderMe(); toast("名前を変更しました"); }
    catch (err) { toast(err.message, true); }
  };
  $("#bonus").onclick = async () => { try { const r = await api("/api/me/bonus", { body: {} }); setPoints(r.points); toast("ログインボーナスを受け取りました"); pageMe(); } catch (e) { toast(e.message, true); } };
  view.querySelectorAll("[data-buy]").forEach((b) => b.onclick = async () => {
    if (!confirm("試作版のためお金はかかりません。ポイントを追加しますか？")) return;
    const r = await api("/api/shop/buy", { body: { id: b.dataset.buy } }); setPoints(r.points); toast("ポイントを追加しました"); pageMe();
  });
  $("#nsfw").onchange = async (e) => {
    try { await api("/api/me/settings", { body: { nsfw: e.target.checked } }); ME.nsfw = e.target.checked ? 1 : 0; toast("設定を保存しました"); }
    catch (err) { e.target.checked = !e.target.checked; toast(err.message, true); }
  };
  if ($("#logout")) $("#logout").onclick = async () => { await api("/api/logout", { body: {} }); ME = null; renderMe(); location.hash = "#/"; };
}

async function pageAdmin() {
  if (needLogin()) return;
  let list;
  try { list = await api("/api/admin/reports"); } catch (e) { view.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  view.innerHTML = `<h1>通報の管理</h1>
    <table class="rep"><tr><th>日時</th><th>対象</th><th>理由</th><th>通報者</th><th></th></tr>
    ${list.map((r) => `<tr style="${r.status !== "open" ? "opacity:.5" : ""}">
      <td>${esc(r.created.replace("T", " "))}</td>
      <td>${r.target_type === "character" ? `<a href="#/c/${r.target_id}">${esc(r.target)}</a>` : esc(r.target)}</td>
      <td>${esc(r.reason)}</td><td>${esc(r.reporter)}</td>
      <td style="white-space:nowrap">${r.target_type !== "message" ? `<button class="btn small" data-hide="${r.target_type}:${r.target_id}">非表示</button> <button class="btn small" data-show="${r.target_type}:${r.target_id}">戻す</button>` : ""}
        ${r.status === "open" ? `<button class="btn small" data-close="${r.id}">対応済み</button>` : "済"}</td></tr>`).join("") || '<tr><td colspan="5" class="muted">通報はありません</td></tr>'}
    </table>`;
  view.querySelectorAll("[data-hide],[data-show]").forEach((b) => b.onclick = async () => {
    const [t, i] = (b.dataset.hide || b.dataset.show).split(":");
    await api("/api/admin/hide", { body: { target_type: t, target_id: +i, hidden: !!b.dataset.hide } }); toast("更新しました"); pageAdmin();
  });
  view.querySelectorAll("[data-close]").forEach((b) => b.onclick = async () => { await api(`/api/admin/reports/${b.dataset.close}/close`, { body: {} }); pageAdmin(); });
}

// ------------------------------------------------------------ novels
async function pageNovels() {
  const list = await api("/api/novels");
  view.innerHTML = `<h1>ノベル</h1>
    <p class="muted">Web小説を読んで、好きな話の続きから自分で物語を進められます。▶の選択肢をタップするか、自由に行動を書いてください。</p>
    <div class="novellist">${list.map((n) => `
      <a class="novelcard" href="#/novel/${n.slug}">
        <div class="ncover">${n.cover ? `<img src="${esc(n.cover)}" alt="">` : "📖"}</div>
        <div class="nbody">${n.nsfw ? '<span class="badge">R18</span> ' : ""}<b>${esc(n.title)}</b>
          <p class="muted">${esc(n.catch)}</p>
          <div class="tags">${(n.tags || "").split(",").filter(Boolean).map((t) => `<span class="tag">#${esc(t)}</span>`).join("")}</div>
          <div class="muted" style="font-size:12px">全${n.chapters}話 ＋ 続きはあなたが選ぶ</div></div>
      </a>`).join("") || '<p class="muted">作品はまだありません（R18作品はマイページでNSFWをONにすると表示されます）</p>'}</div>`;
}

async function pageNovel(slug) {
  const n = await api(`/api/novels/${slug}`);
  view.innerHTML = `
    <div class="novelhead">
      <div class="ncover big">${n.cover ? `<img src="${esc(n.cover)}" alt="">` : "📖"}</div>
      <div>${n.nsfw ? '<span class="badge">R18</span>' : ""}
        <h1 class="ntitle">${esc(n.title)}</h1>
        <p>${esc(n.catch)}</p>
        <div class="tags">${(n.tags || "").split(",").filter(Boolean).map((t) => `<span class="tag">#${esc(t)}</span>`).join("")}</div>
        <div class="actions">
          <a class="btn primary" href="#/novel/${n.slug}/1">📖 第1話から読む</a>
          ${n.plays.length ? `<a class="btn" href="#/chat/${n.plays[0].id}">▶ 前回のプレイを再開</a>` : ""}
        </div></div>
    </div>
    <div class="sec"><h3>あらすじ</h3><p>${esc(n.synopsis)}</p></div>
    <h2>ヒロイン</h2>
    <div class="heroines">${n.heroines.map((h) => `
      <div class="heroine">${h.image ? `<img src="${esc(h.image)}" alt="">` : `<div class="noimg">${esc(h.name.slice(0, 1))}</div>`}
        <div><b>${esc(h.name)}</b> <span class="muted">${h.age}歳</span><div class="htitle">${esc(h.title)}</div>
        <p class="muted">${esc(h.desc)}</p></div></div>`).join("")}</div>
    <h2>目次</h2>
    <div class="toc">${n.chapters.map((c) => `
      <div class="tocrow"><a href="#/novel/${n.slug}/${c.no}"><span class="muted">第${c.no}話</span> ${esc(c.title)}</a>
        <button class="btn small" data-play="${c.no}" title="この話の続きから自分で進める">▶ ここから進める</button></div>`).join("")}
      <div class="tocrow you"><span>第${n.chapters.length + 1}話〜</span> ここから先は、あなたが選ぶ物語</div>
    </div>
    ${n.plays.length ? `<h2>プレイ履歴</h2><div class="sec">${n.plays.map((p) => `<div class="comment"><a href="#/chat/${p.id}">第${p.novel_ch}話の続きから ・ ${esc((p.updated || "").slice(5, 16).replace("T", " "))}</a></div>`).join("")}</div>` : ""}`;
  view.querySelectorAll("[data-play]").forEach((b) => b.onclick = () => playNovel(slug, +b.dataset.play));
}

async function playNovel(slug, chapter) {
  if (!ME) return loginModal("プレイするにはログインしてください");
  try { const r = await api(`/api/novels/${slug}/play`, { body: { chapter } }); location.hash = `#/chat/${r.id}`; }
  catch (e) { toast(e.message, true); }
}

async function pageNovelChapter(slug, no) {
  const c = await api(`/api/novels/${slug}/${no}`);
  const last = no >= c.total;
  view.innerHTML = `
    <article class="reader">
      <a class="muted" href="#/novel/${slug}">‹ ${esc(c.novel_title)}</a>
      <div class="muted rno">第${no}話</div>
      <h1>${esc(c.title)}</h1>
      <div class="rbody">${fmtNovel(c.body)}</div>
      <div class="rnav">
        ${no > 1 ? `<a class="btn" href="#/novel/${slug}/${no - 1}">‹ 前の話</a>` : "<span></span>"}
        <a class="btn" href="#/novel/${slug}">目次</a>
        ${last ? "<span></span>" : `<a class="btn" href="#/novel/${slug}/${no + 1}">次の話 ›</a>`}
      </div>
      <div class="sec playbox">
        <h3>${last ? "ここから先は、あなたが選ぶ物語" : "この話の続きを、自分で進めてみる？"}</h3>
        <p class="muted">第${no}話の直後から、AIの語り手と一緒に物語を進めます。ヒロインたちの好感度は画面上部のバーで見えます。</p>
        <button class="btn primary" id="play">▶ 第${no}話の続きから進める</button>
        ${last ? "" : `<a class="btn" href="#/novel/${slug}/${no + 1}">先に第${no + 1}話を読む</a>`}
      </div>
    </article>`;
  $("#play").onclick = () => playNovel(slug, no);
}

function fmtNovel(s) {
  return esc(s).replace(/^([┏┃┗].*)$/gm, '<span class="sw">$1</span>')
    .replace(/^([《].*[》])$/gm, '<span class="sys">$1</span>')
    .replace(/^(\s*◇\s*◇\s*◇\s*)$/gm, '<span class="sep">$1</span>');
}

// ------------------------------------------------------------ router
async function route() {
  const [path, qs] = (location.hash.slice(1) || "/").split("?");
  const params = new URLSearchParams(qs || "");
  const parts = path.split("/").filter(Boolean);
  const key = parts[0] || "home";
  const navKey = key === "novel" ? "novels" : key;
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("on", a.dataset.nav === navKey));
  document.body.classList.remove("novelchat");
  document.body.classList.toggle("chatmode", key === "chat");
  if (key !== "chat") $("#dockslot").innerHTML = "";
  document.body.classList.toggle("cmmode", key === "c");
  setHeaderHeight();
  window.scrollTo(0, 0);
  try {
    if (key === "home") await pageHome();
    else if (key === "search") await pageSearch(params);
    else if (key === "rankings") await pageRankings(params);
    else if (key === "c") await pageCharacter(+parts[1]);
    else if (key === "chats") await pageChats();
    else if (key === "novels") await pageNovels();
    else if (key === "novel" && parts[2]) await pageNovelChapter(parts[1], +parts[2]);
    else if (key === "novel") await pageNovel(parts[1]);
    else if (key === "chat") await pageChat(+parts[1]);
    else if (key === "create") await pageEdit(0);
    else if (key === "edit") await pageEdit(+parts[1]);
    else if (key === "album") await pageAlbum();
    else if (key === "me") await pageMe();
    else if (key === "admin") await pageAdmin();
    else view.innerHTML = `<p class="muted">ページが見つかりません</p>`;
  } catch (e) { view.innerHTML = `<p class="muted">読み込みに失敗しました: ${esc(e.message)}</p>`; }
}

function setHeaderHeight() {
  const root = document.documentElement.style;
  root.setProperty("--hh", $(".top").offsetHeight + "px");
  setDockHeight();
}
function setDockHeight() {
  const dock = $("#dock");
  document.documentElement.style.setProperty("--dockh", (dock ? dock.offsetHeight : 0) + "px");
}
if (window.ResizeObserver) new ResizeObserver(setDockHeight).observe(document.getElementById("dock"));
window.addEventListener("resize", setHeaderHeight);

// Keep the chat composer on top of the on-screen keyboard (iOS does not resize the layout viewport).
function setKeyboardInset() {
  const vv = window.visualViewport;
  const root = document.documentElement.style;
  root.setProperty("--vvh", (vv ? vv.height : window.innerHeight) + "px");
  root.setProperty("--vvtop", (vv ? vv.offsetTop : 0) + "px");
  const log = document.getElementById("log");
  if (log && document.activeElement && document.activeElement.id === "ci") log.scrollTop = log.scrollHeight;
  const kb = vv ? Math.max(0, window.innerHeight - vv.height - vv.offsetTop) : 0;
  document.documentElement.style.setProperty("--kb", kb + "px");
  document.body.classList.toggle("kbopen", kb > 80);
}
window.addEventListener("resize", setKeyboardInset);
setKeyboardInset();
if (window.visualViewport) {
  visualViewport.addEventListener("resize", setKeyboardInset);
  visualViewport.addEventListener("scroll", setKeyboardInset);
}
document.addEventListener("focusin", (e) => { if (e.target.id === "ci") document.body.classList.add("typing"); });
document.addEventListener("focusout", (e) => { if (e.target.id === "ci") document.body.classList.remove("typing"); });
// Pressing a dock button must not blur the textarea first: the tab bar would reappear and move the button away mid-tap.
$("#dockslot").addEventListener("mousedown", (e) => { if (e.target.closest("button")) e.preventDefault(); });
window.addEventListener("hashchange", route);
(async () => {
  ME = await api("/api/me").catch(() => null);
  renderMe();
  api("/api/status").then((s) => { STATUS = s; }).catch(() => {});
  route();
})();

// Temporary: measure the real viewport on a phone (#/chat/<id>?debug)
function showViewportDebug() {
  const probe = (h) => { const d = document.createElement("div"); d.style.cssText = `position:absolute;visibility:hidden;height:${h}`; document.body.appendChild(d); const v = d.offsetHeight; d.remove(); return v; };
  const sa = () => { const d = document.createElement("div"); d.style.cssText = "position:fixed;visibility:hidden;padding-bottom:env(safe-area-inset-bottom);padding-top:env(safe-area-inset-top)"; document.body.appendChild(d); const cs = getComputedStyle(d); const v = cs.paddingTop + "/" + cs.paddingBottom; d.remove(); return v; };
  let box = document.getElementById("vpdebug");
  if (!box) { box = document.createElement("pre"); box.id = "vpdebug"; box.style.cssText = "position:fixed;top:60px;left:8px;z-index:99;background:#000c;color:#0f0;font-size:12px;padding:6px;margin:0;pointer-events:none;white-space:pre"; document.body.appendChild(box); }
  const r = (s) => { const e = document.querySelector(s); if (!e) return "-"; const b = e.getBoundingClientRect(); return Math.round(b.top) + "-" + Math.round(b.bottom); };
  const upd = () => {
    const vv = window.visualViewport;
    box.textContent = [
      `inner ${innerWidth}x${innerHeight}  outer ${outerHeight}  screen ${screen.height}`,
      `vv ${vv ? Math.round(vv.height) + " top " + Math.round(vv.offsetTop) : "-"}  docEl ${document.documentElement.clientHeight}`,
      `svh ${probe("100svh")} dvh ${probe("100dvh")} lvh ${probe("100lvh")}  safe ${sa()}`,
      `body ${r("body")} log ${r(".log")} cf ${r("#cf")} tab ${r(".tabbar")}`,
      `standalone ${navigator.standalone ? "yes" : "no"}`,
    ].join(String.fromCharCode(10));
  };
  upd();
  if (window.visualViewport) visualViewport.addEventListener("resize", upd);
  window.addEventListener("resize", upd);
  setInterval(upd, 1000);
}
