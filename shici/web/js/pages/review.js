// 复习：看词回忆 → 显示答案 → 忘记 / 模糊 / 认识。也负责拼写模式和自由拼写练习。
import { api, speak } from "../api.js";
import { h, $, fill, icons, letters, fitTerm, defBlock, exampleEl, wordExtras, toast, fail, ms, wait, EASE, reduced, countUp, autoGrow, editText, longPress } from "../ui.js";
import { app, refreshNav } from "../app.js";
import * as sfx from "../sfx.js";

const RATES = [
  { r: 1, cls: "again", name: "忘记" },
  { r: 2, cls: "hard", name: "模糊" },
  { r: 3, cls: "good", name: "认识" },
];
const norm = (s) => (s || "").trim().toLowerCase().replace(/\s+/g, " ");

export async function mount(root, query) {
  const mode = ["spell", "practice"].includes(query.mode) ? query.mode : "recall";
  const S = { mode, card: null, counts: null, revealed: false, busy: true, done: false, shownAt: 0, stage: null, spell: null,
              session: { n: 0, right: 0, start: Date.now() }, practice: [], practiceTotal: 0 };

  const bar = h("i");
  const nums = { new: h("b", { class: "num", text: "0" }), learning: h("b", { class: "num", text: "0" }), review: h("b", { class: "num", text: "0" }) };
  const undoBtn = h("button", { class: "icon-btn", title: "撤销上一个 (Z)", "aria-label": "撤销", html: icons.undo, onclick: () => undo() });
  const host = h("div", { class: "rv-host" });
  const modeName = { recall: "REVIEW<span class=\"sep\">·</span>复习", spell: "SPELL<span class=\"sep\">·</span>拼写", practice: "PRACTICE<span class=\"sep\">·</span>自由拼写" }[mode];
  root.append(h("div", { class: "review" },
    h("div", { class: "rv-top rise" },
      h("div", { class: "rv-bar" }, bar),
      h("span", { class: "label", html: `<b>01</b> / ${modeName}` }),
      h("div", { class: "rv-counts" },
        mode === "practice" ? null : [["新词", "new"], ["学习中", "learning"], ["待复习", "review"]].map(([t, k]) => h("span", {}, h("span", { class: "label", text: t }), nums[k])),
        mode === "practice" ? null : undoBtn,
        h("a", { class: "icon-btn", href: "#/home", title: "退出 (Esc)", "aria-label": "退出", html: icons.close })),
    ),
    host));

  let barShown = false;
  function setBar(v) {
    // 第一次：先让浏览器按 0 画一遍，再设成实际进度，进度条才会从左边长出来（否则和页面同一帧设好，直接就是满的）
    if (!barShown) { barShown = true; void bar.offsetWidth; }
    bar.style.transform = `scaleX(${v})`;
  }
  function updateTop() {
    const c = S.counts;
    if (mode === "practice") {
      setBar(S.practiceTotal ? S.session.n / S.practiceTotal : 0);
      return;
    }
    if (!c) return;
    for (const k of Object.keys(nums)) {
      if (nums[k].textContent !== String(c[k])) {
        nums[k].textContent = c[k];
        nums[k].classList.add("bump");
        setTimeout(() => nums[k].classList.remove("bump"), 500);
      }
    }
    const all = c.done + c.total;
    setBar(all ? c.done / all : 0);
    undoBtn.style.visibility = S.canUndo ? "visible" : "hidden";
    refreshNav(c);
  }

  const speakCard = () => { if (S.card) S.wordSay = speak(S.card.term, S.card.lang); };
  // 自动朗读例句：翻开答案后，等单词读完再读第一条例句。系统朗读不知道什么时候读完，按 1.1 秒估
  async function sayExample(stage) {
    const btn = stage.querySelector(".ex-say");
    if (!btn) return;
    const t0 = performance.now();
    const waited = await (S.wordSay || Promise.resolve(true)).catch(() => false);
    const rest = (waited ? 0 : Math.max(0, 1100 - (performance.now() - t0))) + 380;
    await new Promise((r) => setTimeout(r, rest));
    if (S.stage === stage && S.revealed) btn.click();
  }

  // ---------------------------------------------------------------- 出牌
  async function show(card, back = false) {
    const old = S.stage;
    if (old) {
      old.classList.add("out");
      setTimeout(() => old.remove(), ms(300));
      await wait(210);
    }
    S.card = card; S.revealed = false; S.spell = null;
    if (!card) return showDone();
    // 拼写：拼写模式、自由拼写；普通复习里标了「看释义拼写」的词也拼，「两种轮流」的隔一次拼一次
    const useSpell = !card.is_new && (mode !== "recall" || card.dir === 1 || (card.dir === 2 && card.reps % 2 === 1));
    const stage = useSpell ? buildSpell(card) : buildRecall(card);
    if (back) stage.classList.add("in-back");
    host.append(stage);
    S.stage = stage;
    S.shownAt = performance.now();
    S.busy = false;
    if (useSpell) S.spell.input.focus();
    else if (app.settings.autoplay) speakCard();
  }

  function tagText(card) {
    const src = card.sources?.[0] ? ` · ${card.sources[0]}` : "";
    if (card.is_new) return "NEW · 新词" + src;
    if (card.state !== 2) return "LEARNING · 学习中" + src;
    return `REVIEW · 第 ${card.reps + 1} 次` + src;
  }
  const isLong = (card) => card.term.length > (card.lang === "ja" ? 6 : 13);
  const readingText = (card) => (card.reading ? (card.lang === "ja" ? card.reading : `/${card.reading}/`) : "");

  function buildRecall(card) {
    const word = h("div", { class: "rv-word" },
      h("span", { class: "label rv-tag", text: tagText(card) }),
      h("h1", { class: "term" + (isLong(card) ? " long" : ""), lang: card.lang }, letters(card.term)),
      // 设置里开了「日语先隐藏假名」：翻开答案前不显示读音
      h("div", { class: "reading" + (card.lang === "ja" && app.settings.hide_kana && card.reading && card.reading !== card.term ? " kana-hide" : "") },
        h("span", { class: "rd", text: readingText(card) }),
        h("button", { class: "icon-btn", title: "朗读 (R)", "aria-label": "朗读", html: icons.speaker, onclick: (e) => { e.stopPropagation(); speakCard(); } })));
    const examples = app.settings.show_examples ? card.examples.slice(0, 2) : [];
    const extras = wordExtras(card, true);  // 词根、近反义词（设置里打开才有）
    const note = h("textarea", { class: "note-box", placeholder: "写一句帮自己记住它的话…", rows: 2 });
    note.value = card.note || "";
    note.addEventListener("change", () => api("item_update", { id: card.id, note: note.value }).then(() => { card.note = note.value; toast("助记已保存"); }).catch(fail));
    autoGrow(note);
    // 释义不对可以直接改（只改自己这里的这个词）
    // 长按释义（电脑上右键）就能改，不另放按钮
    const defHost = h("div", { class: "def-host", title: "长按（右键）可以改释义" }, defBlock(card.definition, 6, { class: "scroll" }));
    longPress(defHost, async () => {
        const v = await editText(`「${card.term}」的释义`, card.definition, "一行一个词性或意思，比如「n. 瓦；屋瓦」。只改你自己这里的这个词。");
        if (v == null || v === card.definition) return;
        try {
          await api("item_update", { id: card.id, definition: v });
          card.definition = v;
          card.auto_def = false;
          fill(defHost, defBlock(v, 6, { class: "scroll" }));
          stage.querySelector(".auto-def")?.remove();
          toast("释义已改好");
        } catch (er) { fail(er); }
    });
    const iv = card.intervals;
    const stage = h("div", { class: "rv-stage" },
      h("div", { class: "rv-main", "data-sfx": "none", onclick: () => reveal() },
        word,
        h("div", { class: "rv-hint" },
          h("span", { class: "label", text: "在心里回忆发音和释义" }),
          h("button", { class: "btn ghost" }, "显示答案", h("kbd", { text: "SPACE" }))),
        h("div", { class: "rv-answer" }, h("div", { class: "rule red" }), defHost,
          card.auto_def ? h("p", { class: "auto-def", text: "这条中文释义是程序自动匹配的，仅供参考：长按释义可以改成自己的，也可以在设置里换成英日释义。" }) : null)),
      h("div", { class: "rv-side" },
        h("div", { class: "slab" }, h("div", { class: "inner" },
          h("div", {}, h("span", { class: "label", text: "EXAMPLES · 例句" }),
            examples.length ? examples.map((ex) => exampleEl(ex, card.term, card.lang)) : h("div", { class: "ex none", text: "这个词暂时没有例句，可以在词库里自己加。" })),
          extras ? h("div", {}, h("span", { class: "label", text: "WORD FAMILY · 词根与近反义" }), extras) : null,
          h("div", {}, h("span", { class: "label", text: "MEMO · 助记" }), note),
          h("div", { class: "rv-meta" },
            h("div", {}, h("span", { class: "label", text: "已复习" }), h("span", { class: "num", text: `${card.reps} 次` })),
            h("div", {}, h("span", { class: "label", text: "遗忘" }), h("span", { class: "num", text: `${card.lapses} 次` })),
            h("div", {}, h("span", { class: "label", text: "认识后下次" }), h("span", { class: "num", text: iv["3"] }))))),
        h("div", { class: "slash" })),
      h("div", { class: "rv-actions", "data-sfx": "none" }, RATES.map((x, i) => {
        const btn = h("button", { class: `rate ${x.cls}`, "data-r": x.r, style: { "--i": i }, onclick: () => { if (btn._skip) { btn._skip = false; return; } rate(x.r); } },
          h("span", { class: "top" }, h("span", { class: "name", text: x.name }), h("kbd", { text: x.r })),
          h("span", { class: "iv", text: iv[String(x.r)] + "后" }));
        if (x.r === 3) holdEasy(btn, iv);
        return btn;
      })),
      h("button", { class: "rv-easy", "data-sfx": "none", onclick: () => rate(4) }, "太简单了", h("kbd", { text: "4" }), `直接安排到 ${iv["4"]}后`));
    stage._word = word;
    stage._note = note;
    return stage;
  }

  function reveal() {
    if (S.revealed || S.busy || !S.stage || S.spell) return;
    S.revealed = true;
    sfx.play("flip");
    const stage = S.stage, word = stage._word, term = $(".term", word);
    const a = word.getBoundingClientRect(), aw = term.getBoundingClientRect().width;
    stage.classList.add("revealed");
    fitTerm(term);  // 翻开后字号变了，重新按一行量一次（要在量位置做滑动动画之前）
    stage.scrollTop = 0;
    const b = word.getBoundingClientRect(), bw = term.getBoundingClientRect().width;
    // 手机上不做这个滑动：单词还在半路时释义已经出现，两者会叠在一起。手机改成整张答案从下往上浮现（phone.css）
    if (!reduced() && bw > 0 && !matchMedia("(max-width: 720px)").matches) {
      // 单词从屏幕中央滑到左上角：先量出前后位置，再用 transform 补间
      word.animate([{ transform: `translate(${a.left - b.left}px, ${a.top - b.top}px) scale(${aw / bw})` }, { transform: "none" }],
        { duration: 820, easing: EASE });
    }
    if (!app.settings.autoplay) speakCard();
    if (app.settings.autoplay_example) sayExample(stage);
  }

  // ---------------------------------------------------------------- 评分
  // 长按“认识”：按钮变成“熟识”（显示更长的间隔），松手就按“太简单了”记（评分 4）；按住时手指移开就取消
  function holdEasy(btn, iv) {
    let t = 0, held = false, done = false;
    const name = btn.querySelector(".name"), ivEl = btn.querySelector(".iv");
    const reset = () => {
      clearTimeout(t); t = 0;
      if (!held || done) return;
      held = false; btn.classList.remove("hold"); name.textContent = "认识"; ivEl.textContent = iv["3"] + "后";
    };
    btn.addEventListener("pointerdown", () => {
      clearTimeout(t);
      t = setTimeout(() => {
        held = true; btn.classList.add("hold"); name.textContent = "熟识"; ivEl.textContent = iv["4"] + "后";
        if (app.settings.haptic) try { window.ShiciAndroid?.vibrate("easy"); } catch { /* 旧版外壳 */ }
      }, 420);
    });
    btn.addEventListener("pointerup", () => {
      clearTimeout(t);
      if (held && !done) { done = true; btn._skip = true; rate(4); }
    });
    btn.addEventListener("pointerleave", reset);
    btn.addEventListener("pointercancel", reset);
    btn.addEventListener("contextmenu", (e) => e.preventDefault());
  }

  async function rate(r) {
    if (S.busy || !S.card || (!S.revealed && !S.spell)) return;
    S.busy = true;
    const card = S.card;
    S.stage.querySelector(`.rate[data-r="${r}"]`)?.classList.add("picked");
    S.session.n++;
    if (r > 1) S.session.right++;
    if (!S.spell) sfx.play(["again", "hard", "good", "easy"][r - 1]);
    try {
      if (mode === "practice") {
        await wait(140);
        updateTop();
        return show(S.practice.shift() || null);
      }
      const [res] = await Promise.all([
        api("answer", { id: card.id, rating: r, elapsed_ms: Math.round(performance.now() - S.shownAt), mode: S.spell ? "spell" : "recall" }),
        wait(140)]);
      S.counts = res.counts; S.canUndo = res.can_undo;
      updateTop();
      await show(res.card);
    } catch (e) {
      fail(e);
      S.session.n--;
      S.stage?.querySelector(".picked")?.classList.remove("picked");
      S.busy = false;
    }
  }

  async function undo() {
    if (S.busy || mode === "practice") return;
    S.busy = true;
    try {
      const r = await api("undo");
      if (!r.undone) { S.busy = false; return toast("没有可以撤销的"); }
      S.session.n = Math.max(0, S.session.n - 1);
      S.counts = r.counts; S.canUndo = r.can_undo; S.done = false;
      updateTop();
      await show(r.card, true);
      toast("已撤销上一个");
    } catch (e) { fail(e); S.busy = false; }
  }

  // ---------------------------------------------------------------- 拼写
  function buildSpell(card) {
    const input = h("input", { type: "text", autocomplete: "off", autocapitalize: "off", autocorrect: "off", spellcheck: "false", enterkeyhint: "next",
      placeholder: "· · · · ·", lang: card.lang, "aria-label": "输入单词" });
    // 对完答案后不能再改，但不设成只读：只读会让手机输入法收起来，下一个词又得点一下才弹出
    input.addEventListener("beforeinput", (e) => { if (S.spell?.checked) e.preventDefault(); });
    // 包一层表单：有的手机输入法按“下一项/回车”不发按键事件，只会提交表单
    const form = h("form", { class: "slots rise", style: { "--i": 1 }, onsubmit: (e) => { e.preventDefault(); enter(); } }, input);
    const verdict = h("div", { class: "verdict" });
    const prompt = (card.definition || "").split("\n").slice(0, 3).join("　");
    const box = h("div", { class: "spell" },
      h("span", { class: "label rv-tag", text: mode === "practice" ? "PRACTICE · 练习" + (card.sources?.[0] ? ` · ${card.sources[0]}` : "") : tagText(card).replace(/^[A-Z]+/, "SPELL") }),
      h("p", { class: "prompt rise", text: prompt || "（这个词还没有释义）" }),
      form,
      verdict,
      // 按下按钮时不让输入框失去焦点：手机输入法保持打开
      h("div", { class: "tools rise", style: { "--i": 2 }, onmousedown: (e) => { if (e.target.closest("button")) e.preventDefault(); } },
        h("button", { class: "btn ghost sm", onclick: () => { speakCard(); input.focus(); } }, "听发音"),
        h("button", { class: "btn ghost sm", onclick: () => hint() }, "提示", h("kbd", { text: "TAB" })),
        h("button", { class: "btn ghost sm", onclick: () => check(true) }, "不会"),
        h("button", { class: "btn sm", onclick: () => enter() }, "确认", h("kbd", { text: "ENTER" }))));
    S.spell = { input, verdict, box, hinted: false, checked: false, wrong: false };
    return h("div", { class: "rv-stage" }, h("div", { class: "rv-main" }, box));
  }

  function hint() {
    const sp = S.spell, card = S.card;
    if (!sp || sp.checked) return;
    sp.hinted = true;
    const answer = card.lang === "ja" && card.reading ? card.reading : card.term;
    fill(sp.verdict, h("span", { class: "label rise", text: `提示：${answer[0]}${" ·".repeat(Math.max(0, answer.length - 1))}　共 ${answer.length} 个字` }));
    sp.input.focus();
  }

  function check(giveUp = false) {
    const sp = S.spell, card = S.card;
    if (!sp || sp.checked || S.busy) return;
    const val = norm(sp.input.value);
    if (!val && !giveUp) return sp.input.focus();
    const answers = [card.term, card.lang === "ja" ? card.reading : null].filter(Boolean).map(norm);
    const ok = !giveUp && answers.includes(val);
    sp.checked = true;
    const truth = h("span", { class: "truth", lang: card.lang });
    if (ok) truth.textContent = card.term;
    else [...card.term].forEach((ch, i) => truth.append(val[i] === ch.toLowerCase() ? ch : h("u", { text: ch })));
    sp.box.classList.add(ok ? "ok" : "bad");
    sfx.play(ok ? "ok" : "error");
    fill(sp.verdict, 
      h("span", { class: "label rise", text: ok ? (sp.hinted ? "对了 · 用了提示" : "对了") : (giveUp ? "正确拼写" : "不对 · 正确拼写") }),
      h("span", { class: "rise", style: { "--i": 1 } }, truth, readingText(card) ? h("span", { class: "reading", style: { "margin-left": "14px" }, text: readingText(card) }) : null),
      ok ? null : h("span", { class: "label rise enter-hint", style: { "--i": 2 }, text: "按 ENTER 继续" }));
    speakCard();
    sp.box.querySelectorAll(".tools .ghost").forEach((b) => (b.style.display = "none"));
    if (ok) { sp.box.querySelector(".tools").style.visibility = "hidden"; setTimeout(() => rate(sp.hinted ? 2 : 3), ms(950)); }
    else { sp.wrong = true; sp.box.querySelector(".tools .btn:last-child").firstChild.textContent = "继续"; }
  }
  const enter = () => { const sp = S.spell; if (!sp) return; if (!sp.checked) check(); else if (sp.wrong) rate(1); };

  // ---------------------------------------------------------------- 结束
  function showDone() {
    S.done = true; S.busy = false; S.spell = null;
    const n = S.session.n, mins = Math.max(1, Math.round((Date.now() - S.session.start) / 60000));
    const br = () => h("br");
    let title, sub;
    if (mode === "practice") {
      title = n ? ["练习", br(), "结束了。"] : ["还没有", br(), "学过的词。"];
      sub = n ? "自由练习不会改动复习安排。" : "先背几个词，再回来练拼写。";
    } else if (n) {
      title = ["今天的词", br(), "背完了。"];
      sub = "到期的词明天会自己回来，不用惦记。";
    } else if (S.counts && !S.counts.new && S.counts.unseen) {
      title = ["今天的新词", br(), "学完了。"];
      sub = "到期的词明天会自己回来。还想多学，可以再来一组新词。";
    } else {
      title = ["现在没有", br(), "要背的词。"];
      sub = "可以去词库加一本词书，或者做一组自由拼写练习。";
    }
    const stat = (name, val, suffix = "") => { const el = h("span", { class: "num", text: "0" }); countUp(el, val, { fmt: (v) => Math.round(v) + suffix }); return h("div", {}, h("span", { class: "label", text: name }), el); };
    // 文字包一层：手机上让两个按钮正好落在屏幕中间（文字在按钮上方），电脑版布局不变
    const stage = h("div", { class: "rv-stage" }, h("div", { class: "done" }, h("div", { class: "done-text" },
      h("span", { class: "label rise", html: "<b>01</b> / DONE<span class=\"sep\">·</span>完成" }),
      h("h1", { class: "display rise", style: { "--i": 1 } }, title),
      h("p", { class: "home-sub rise", style: { "--i": 2 }, text: sub }),
      n ? h("div", { class: "done-stats rise", style: { "--i": 3 } }, stat("本次", n, " 次"), stat("用时", mins, " 分"), stat("记住", Math.round((S.session.right / n) * 100), "%")) : h("div", { class: "done-gap", style: { height: "36px" } })),
      h("div", { class: "home-cta rise", style: { "--i": 4 } },
        h("a", { class: "btn", href: "#/home" }, "回到今日", h("span", { class: "arr", text: "→" })),
        mode === "practice" ? [n ? h("button", { class: "btn ghost", onclick: () => restartPractice() }, "再练一组") : null,
                               h("button", { class: "btn ghost", onclick: () => practiceSetup() }, "换个范围")]
                            : [moreNew(), h("a", { class: "btn ghost", href: "#/review?mode=practice" }, "自由拼写练习")])));
    host.append(stage);
    S.stage = stage;
    if (n) setTimeout(() => sfx.play("done"), 260);
    if (mode !== "practice") refreshNav();
  }

  // 今天的新词学完了、词库里还有没学的：可以再学一组（一组 = 设置里的每天新词数）
  function moreNew() {
    const c = S.counts;
    if (!c || c.new > 0 || !c.unseen) return null;
    const n = Math.min(c.unseen, +app.settings.new_per_day || 20);
    return h("button", { class: "btn ghost more-new", onclick: async () => {
      try {
        const r = await api("extra_new", { n });
        const nx = await api("next");
        S.counts = nx.counts; S.canUndo = nx.can_undo; S.done = false;
        S.session = { n: 0, right: 0, start: Date.now() };
        updateTop();
        await show(nx.card);
        toast(`再学 ${n} 个新词，今天一共多学了 ${r.extra} 个`);
      } catch (e) { fail(e); }
    } }, `再学一组新词（${n} 个）`);
  }

  // ---------------------------------------------------------------- 自由拼写：先选范围
  // 记住上次选的范围；从词库进来（选中的词 / 当前列表）时只选数量
  const PKEY = "shici.practice";
  const pref = (() => { try { return { scope: "learned", source: "", n: 20, ...JSON.parse(localStorage.getItem(PKEY) || "{}") }; } catch { return { scope: "learned", source: "", n: 20 }; } })();
  const fromLib = query.lib && app.practiceReq ? app.practiceReq : null;
  let req = null;   // 这一组练习用的条件，“再练一组”沿用
  const SCOPES = [["learned", "学过的词", "随机抽"], ["today", "今天学的", "今天复习或新学的"], ["week", "最近 7 天", "这一周学过的"],
                  ["weak", "容易错的", "忘过的、难记的优先"], ["spell", "要拼写的", "标了「看释义拼写」的词"], ["new", "还没学的", "先练练新词"], ["all", "全部", "学过的和没学的"]];

  async function practiceSetup() {
    S.done = true; S.busy = false; S.spell = null; S.card = null;
    setBar(0);
    const old = S.stage;
    if (old) { old.classList.add("out"); setTimeout(() => old.remove(), 300); await wait(old ? 200 : 0); }
    const counts = h("div", { class: "pk-scopes" });
    const go = h("button", { class: "btn", onclick: () => { savePref(); restartPractice(true); } }, "开始练习", h("span", { class: "arr", text: "→" }));
    const savePref = () => { try { localStorage.setItem(PKEY, JSON.stringify({ scope: pref.scope, source: pref.source, n: pref.n })); } catch { /* 存不了就算了 */ } };
    const nSeg = h("div", { class: "seg" }, [[10, "10"], [20, "20"], [50, "50"], [0, "全部"]].map(([k, t]) =>
      h("button", { "data-k": String(k), text: t, onclick: () => { pref.n = k; syncN(); } })));
    const syncN = () => [...nSeg.children].forEach((b) => b.classList.toggle("on", b.dataset.k === String(pref.n)));
    syncN();
    let body;
    if (fromLib) {
      body = [h("div", { class: "pk-from" }, h("span", { class: "label", text: "范围" }), h("b", { text: fromLib.title }),
        h("span", { class: "pk-n", text: `${fromLib.total.toLocaleString("en-US")} 个词` }))];
    } else {
      const sel = h("select", { class: "field pk-src", "aria-label": "词书", onchange: () => { pref.source = sel.value; loadCounts(); } },
        h("option", { value: "", text: "全部词书和词表" }));
      body = [h("div", { class: "pk-row" }, h("span", { class: "label", text: "词书" }), sel),
        h("div", { class: "pk-row top" }, h("span", { class: "label", text: "范围" }), counts)];
      const loadCounts = async () => {
        let d;
        try { d = await api("practice_options", { source: pref.source }); } catch (e) { return fail(e); }
        if (sel.options.length === 1) {
          for (const o of d.sources) sel.append(h("option", { value: o.id, text: `${o.title}（${o.count.toLocaleString("en-US")}）` }));
          if (pref.source && !d.sources.some((o) => o.id === pref.source)) { pref.source = ""; return loadCounts(); }
          sel.value = pref.source;
        }
        if (!d.counts[pref.scope]) pref.scope = SCOPES.find(([k]) => d.counts[k])?.[0] || "learned";
        fill(counts, SCOPES.map(([k, name, tip]) => {
          const b = h("button", {
            class: "pk-scope" + (k === pref.scope ? " on" : ""), disabled: !d.counts[k], title: tip,
            onclick: () => { pref.scope = k; [...counts.children].forEach((x) => x.classList.toggle("on", x === b)); go.disabled = false; },
          }, h("b", { text: name }), h("span", { class: "num", text: d.counts[k].toLocaleString("en-US") }));
          return b;
        }));
        go.disabled = !d.counts[pref.scope];
      };
      loadCounts();
    }
    const stage = h("div", { class: "rv-stage" }, h("div", { class: "done pk" }, h("div", { class: "done-text" },
      h("span", { class: "label rise", html: "<b>01</b> / PRACTICE<span class=\"sep\">·</span>自由拼写" }),
      h("h1", { class: "display rise", style: { "--i": 1 } }, "练哪些词？"),
      h("p", { class: "home-sub rise", style: { "--i": 2 }, text: "自由练习不会改动复习安排，想练多少练多少。" }),
      h("div", { class: "pk-form rise", style: { "--i": 3 } }, body,
        h("div", { class: "pk-row" }, h("span", { class: "label", text: "数量" }), nSeg))),
      h("div", { class: "home-cta rise", style: { "--i": 4 } }, go)));
    host.append(stage);
    S.stage = stage;
    S.setupGo = go;
  }

  async function restartPractice(fresh = false) {
    S.setupGo = null;
    S.session = { n: 0, right: 0, start: Date.now() };
    S.done = false;
    if (fresh || !req) {
      req = fromLib ? { ...fromLib.params, n: pref.n } : { scope: pref.scope, source: pref.source || null, n: pref.n };
    }
    S.practice = (await api("practice", req)).cards;
    S.practiceTotal = S.practice.length;
    updateTop();
    show(S.practice.shift() || null);
  }

  // ---------------------------------------------------------------- 键盘
  app.keyHandler = (e, typing) => {
    const k = e.key.toLowerCase();
    if (k === "escape") { location.hash = "#/home"; return true; }
    if (S.done && S.setupGo) { if (k === "enter" && !typing && !S.setupGo.disabled) { S.setupGo.click(); return true; } return false; }
    if (S.done) { if (k === "enter" && !typing) { location.hash = "#/home"; return true; } return false; }
    if (S.spell) {
      if (k === "enter") { enter(); return true; }
      if (k === "tab") { hint(); return true; }
      return false;
    }
    if (typing) { if (k === "enter" && !e.shiftKey) { e.target.blur(); return true; } return false; }
    if (k === "z") { undo(); return true; }
    if (e.ctrlKey || e.metaKey || e.altKey) return false;
    if (k === "r") { speakCard(); return true; }
    if (k === "t" && S.revealed) { S.stage?.querySelector(".ex-say")?.click(); return true; }  // 读第一条例句
    // 没翻开答案时，空格、回车、1、2、3 都是“显示答案”（按钮上的提示仍然只写空格）
    if (!S.revealed) { if (k === " " || k === "enter" || k === "1" || k === "2" || k === "3") { reveal(); return true; } return false; }
    if (k.length === 1 && "1234".includes(k)) { rate(+k); return true; }
    if (k === "e") { S.stage?._note?.focus(); return true; }
    return k === " ";
  };

  // ---------------------------------------------------------------- 开始
  try {
    if (mode === "practice") await practiceSetup();
    else {
      const r = await api("next");
      S.counts = r.counts; S.canUndo = r.can_undo;
      updateTop();
      await show(r.card);
    }
  } catch (e) { fail(e); }
}
