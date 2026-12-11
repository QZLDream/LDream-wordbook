// 词库：词书、我的词表、单词列表、单词详情、添加单词、导入词表。
import { api, speak } from "../api.js";
import { h, $, fill, icons, defBlock, exampleEl, toast, fail, openLayer, ask, fmtDue, pct, STATUS, debounce, bindTips, wordExtras, autoGrow, saveDownload } from "../ui.js";
import { app, refreshNav } from "../app.js";
import { curveChart } from "../charts.js";

const FILTERS = [["all", "全部"], ["new", "未学"], ["learning", "学习中"], ["young", "复习中"], ["mature", "已掌握"], ["suspended", "已搁置"], ["spell", "要拼写"]];
const DIRS = [[0, "看单词想意思", "复习时看单词，回想意思（默认）"], [1, "看释义拼写", "复习时看中文释义，把单词拼出来"], [2, "两种轮流", "两种方式轮流考"]];
const PAGE = 60;

export async function mount(root) {
  const S = { q: "", filters: new Set(), source: null, sort: "due", offset: 0, total: 0, now: Date.now() / 1000,
              selecting: false, sel: new Set(), last: -1 };
  const filterParam = () => (S.filters.size ? [...S.filters] : "all");
  const booksEl = h("div", { class: "books scroll" });
  let booksShown = false;
  const wordsEl = h("div", { class: "words scroll" });
  const headEl = h("div", { class: "words-head rise", style: { "--i": 3 } }, ["单词", "读音", "释义", "状态", "下次复习"].map((t) => h("span", { class: "label", text: t })));
  // 列表右边有滚动条，会比表头窄一截；量出滚动条宽度补到表头和排序按钮上，
  // 让表头的线、每一行（包括悬停高亮）和排序按钮右端对齐
  const alignHead = () => { headEl.style.marginRight = sortSeg.style.marginRight = Math.max(0, wordsEl.offsetWidth - wordsEl.clientWidth) + "px"; };
  const ro = new ResizeObserver(alignHead);
  ro.observe(wordsEl);
  const titleEl = h("h2", { class: "h2", text: "全部单词" });
  const countEl = h("span", { class: "label" });
  // 手机上词书列表放不下：顶部放一张“当前词书”卡片，点开后从底部弹出完整的词书列表（就是电脑版左栏那份）
  const phone = () => matchMedia("(max-width: 720px)").matches;
  const pickTitle = h("b", { class: "pick-t", text: "全部单词" }), pickMeta = h("span", { class: "pick-m" });
  const pickEl = h("button", { class: "book-pick rise", style: { "--i": 1 }, onclick: () => openPicker() },
    h("span", { class: "pick-txt" }, h("span", { class: "label", text: "BOOK · 当前词书" }), pickTitle, pickMeta),
    h("span", { class: "pick-go" }, "切换", h("i", { html: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6l6 6-6 6"/></svg>' })));
  let sheet = null;
  function openPicker() {
    const home = booksEl.parentNode;
    sheet = openLayer("sheet", (close) => [
      h("div", { class: "sheet-head" }, h("i", { class: "grab" }),
        h("div", {}, h("span", { class: "label", text: "BOOKS · 词书" }), h("h3", { class: "h2", text: "选择词书" })),
        h("button", { class: "icon-btn", "aria-label": "关闭", html: icons.close, onclick: close })),
      h("p", { class: "sheet-tip", text: "点一本词书查看它的单词；点右边的按钮加入或移出学习计划。" }),
      h("div", { class: "sheet-body scroll" }, booksEl),
    ], { onClose: () => { home.append(booksEl); sheet = null; } });
  }
  // 筛选标签可以同时选几个（比如“未学 + 学习中”）；点“全部”清空
  const chips = h("div", { class: "chips" }, FILTERS.map(([k, t]) => h("button", { class: "chip" + (k === "all" ? " on" : ""), "data-f": k, text: t,
    onclick: () => {
      if (k === "all") S.filters.clear(); else if (S.filters.has(k)) S.filters.delete(k); else S.filters.add(k);
      [...chips.children].forEach((c) => c.classList.toggle("on", c.dataset.f === "all" ? !S.filters.size : S.filters.has(c.dataset.f)));
      loadWords(true);
    } })));
  // 手机上：上面那排标签太挤还要横着滑，换成排序右边的一个下拉菜单（可以多选，和标签是同一套逻辑）
  const fLabel = h("span");
  const fItems = FILTERS.map(([k, t]) => h("button", { class: "fitem", "data-f": k, onclick: (e) => {
    e.stopPropagation();
    chips.querySelector(`[data-f="${k}"]`).click();
    if (k === "all") closeMenu();
  } }, h("span", { text: t }), h("i", { class: "tick" })));
  const fMenu = h("div", { class: "fmenu", role: "menu" }, fItems);
  const syncFilter = () => {
    const on = FILTERS.filter(([k]) => S.filters.has(k));
    fLabel.textContent = !on.length ? "全部状态" : on.length === 1 ? on[0][1] : `${on[0][1]} 等 ${on.length} 项`;
    fItems.forEach((b) => b.classList.toggle("on", b.dataset.f === "all" ? !on.length : S.filters.has(b.dataset.f)));
    fBtn.classList.toggle("active", !!on.length);
  };
  const closeMenu = () => { fWrap.classList.remove("open"); document.removeEventListener("pointerdown", outside, true); };
  const outside = (e) => { if (!fWrap.contains(e.target)) closeMenu(); };
  const fBtn = h("button", { class: "fbtn", "aria-haspopup": "menu", onclick: () => {
    if (fWrap.classList.contains("open")) return closeMenu();
    // 下面放不下（离底部标签栏太近）就往上展开
    const r = fBtn.getBoundingClientRect(), tabs = document.querySelector("#tabs")?.getBoundingClientRect().top ?? innerHeight;
    fWrap.classList.toggle("up", r.bottom + fMenu.offsetHeight + 70 > tabs);
    fWrap.classList.add("open");
    document.addEventListener("pointerdown", outside, true);
  } }, fLabel, h("i", { html: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6 6-6"/></svg>' }));
  const fWrap = h("div", { class: "fwrap" }, fBtn, fMenu);
  chips.addEventListener("click", () => syncFilter());
  syncFilter();
  const search = h("input", { class: "field", type: "search", placeholder: "搜索单词", "aria-label": "搜索单词" });
  search.addEventListener("input", debounce(() => { S.q = search.value; loadWords(true); }));
  // 搜索范围（手机版显示在搜索框右边）：在所有词里搜，还是只在当前选的词书里搜。电脑版不显示，保持只搜当前词书
  S.scope = phone() ? "all" : "book";
  const scopeSeg = h("div", { class: "sscope", role: "group", "aria-label": "搜索范围" }, [["all", "全部"], ["book", "本书"]].map(([k, t]) =>
    h("button", { "data-k": k, class: S.scope === k ? "on" : "", text: t, title: k === "all" ? "在所有词里搜索" : "只在当前词书里搜索", onclick: () => {
      S.scope = k; [...scopeSeg.children].forEach((b) => b.classList.toggle("on", b.dataset.k === k));
      search.placeholder = k === "all" ? "在全部单词里搜索" : "在当前词书里搜索";
      if (S.q) loadWords(true);
    } })));
  const searchBox = h("div", { class: "search" }, h("span", { html: icons.search }), search, scopeSeg);
  const syncScope = () => {
    searchBox.classList.toggle("scoped", S.source !== null);  // 选的是“全部单词”时两种范围一样，不显示切换
    search.placeholder = S.source === null ? "搜索单词" : S.scope === "all" ? "在全部单词里搜索" : "在当前词书里搜索";
  };
  const sortSeg = h("div", { class: "seg" }, [["due", "到期"], ["term", "字母"], ["added", "最近添加"]].map(([k, t]) =>
    h("button", { class: k === "due" ? "on" : "", text: t, onclick: (e) => { S.sort = k; [...sortSeg.children].forEach((b) => b.classList.toggle("on", b === e.target)); loadWords(true); } })));

  // ---- 多选：勾选一批词，一起优先学 / 搁置 / 恢复 / 重新学 / 删除 ----
  const multiBtn = h("button", { class: "chip multi", title: "勾选多个词一起操作（按住 Shift 点击可以连选）", onclick: () => setSelecting(!S.selecting) }, h("i"), h("span", { text: "多选" }));
  const cntEl = h("b", { text: "0" });
  const bulkBtns = {};
  const bulkBtn = (key, text, cls) => (bulkBtns[key] = h("button", { class: cls || "", "data-k": key, text, onclick: () => bulk(key) }));
  const allBtn = h("button", { text: "全选", onclick: () => selectAll() });
  const bulkbar = h("div", { class: "bulkbar", "data-sfx": "bar" },
    h("span", { class: "cnt" }, "已选", cntEl, "个"), allBtn, h("span", { class: "sepv" }),
    bulkBtn("prioritize", "优先学"), bulkBtn("suspend", "搁置"), bulkBtn("lists", "加入词表"), bulkBtn("delete", "删除", "warn"),
    bulkBtn("more", "更多…"),
    h("span", { class: "sepv" }), h("button", { text: "完成", onclick: () => setSelecting(false) }));
  let mainEl;
  function setSelecting(on) {
    S.selecting = on; S.last = -1;
    app.backHook = on ? () => setSelecting(false) : null;  // 安卓返回键先退出多选
    if (!on) S.sel.clear();
    mainEl.classList.toggle("selecting", on);
    mainEl.parentElement.classList.toggle("selecting", on);
    multiBtn.classList.toggle("on", on);
    multiBtn.lastChild.textContent = on ? "退出多选" : "多选";
    paintSel();
  }
  function paintSel() {
    if (S.selecting) cntEl.textContent = S.sel.size.toLocaleString("en-US");  // 退出多选时不把数字改成 0（栏正在淡出）
    for (const b of Object.values(bulkBtns)) b.disabled = !S.sel.size;
    const allOn = S.total && S.sel.size >= S.total;
    allBtn.textContent = allOn ? "全不选" : phone() ? "全选" : `全选 ${S.total.toLocaleString("en-US")} 个`;  // 手机上不写个数，一排放得下
    for (const r of wordsEl.querySelectorAll(".word-row")) r.classList.toggle("picked", S.sel.has(+r.dataset.id));
  }
  function pick(row, e) {
    const rows = [...wordsEl.querySelectorAll(".word-row")], i = rows.indexOf(row), id = +row.dataset.id;
    if (e.shiftKey && S.last >= 0 && S.last < rows.length) {      // Shift 连选：从上次点的那一行到这一行
      const on = !S.sel.has(id), [a, b] = [Math.min(S.last, i), Math.max(S.last, i)];
      for (let k = a; k <= b; k++) on ? S.sel.add(+rows[k].dataset.id) : S.sel.delete(+rows[k].dataset.id);
    } else if (S.sel.has(id)) S.sel.delete(id); else S.sel.add(id);
    S.last = i;
    paintSel();
  }
  // 长按一个词：进入多选并选中它（手机上没有“多选”按钮，靠长按；电脑上也能用）
  let holdT = 0, holdXY = null;
  const cancelHold = () => { clearTimeout(holdT); holdT = 0; };
  wordsEl.addEventListener("pointerdown", (e) => {
    const row = e.target.closest(".word-row");
    S.held = false;  // 长按后手机有时不再触发 click，下一次按下时清掉标记，免得吞掉下一次点击
    if (!row || e.button > 0) return;
    holdXY = [e.clientX, e.clientY];
    cancelHold();
    holdT = setTimeout(() => {
      holdT = 0; S.held = true;
      if (!S.selecting) setSelecting(true);
      if (!S.sel.has(+row.dataset.id)) pick(row, {});
      if (app.settings.haptic) try { window.ShiciAndroid?.vibrate("hard"); } catch { /* 旧版外壳 */ }
    }, 460);
  });
  wordsEl.addEventListener("pointermove", (e) => { if (holdT && Math.hypot(e.clientX - holdXY[0], e.clientY - holdXY[1]) > 8) cancelHold(); });
  for (const t of ["pointerup", "pointercancel", "pointerleave"]) wordsEl.addEventListener(t, cancelHold);
  wordsEl.addEventListener("contextmenu", (e) => { if (e.target.closest(".word-row")) e.preventDefault(); });
  async function selectAll() {
    try {
      if (S.total && S.sel.size >= S.total) S.sel.clear();
      else S.sel = new Set((await api("item_ids", { q: S.q, filter: filterParam(), source: S.source })).ids);   // 包括还没滚动加载出来的
      paintSel();
    } catch (e) { fail(e); }
  }
  async function bulk(action) {
    const n = S.sel.size, ids = [...S.sel];
    if (!n) return;
    if (action === "more") {
      const inList = S.source === "manual" || S.source?.startsWith("list:");
      const k = await choose(`对选中的 ${n} 个词`, null, [
        phone() ? ["prioritize", "优先学", "排到新词最前面"] : null,
        ["dir", "考察方式…", "设成看释义拼写、两种轮流，或者改回看单词想意思"],
        inList ? ["unlist", `移出「${titleEl.textContent}」`, "只是从这个词表里拿掉，词和学习记录都留着"] : null,
        ["resume", "恢复", "搁置的词重新出现在复习里"],
        ["reset", "重新学", "学习记录清零，当作新词"],
        ["dictation", "听写纸", "排成 A4 听写纸"],
        ["practice", "练拼写", "用这些词做自由拼写练习"],
      ].filter(Boolean));
      if (!k) return;
      action = k;
    }
    if (action === "dictation") return dictationModal({ ids, total: n, title: titleEl.textContent });
    if (action === "practice") return practiceFrom({ ids }, n, `选中的 ${n} 个词`);
    if (action === "lists") return listPicker(`把选中的 ${n} 个词加入词表`, async (target) => {
      const r = await api("list_members", { ids, op: "add", ...target });
      toast(`已把 ${n} 个词加入「${r.title}」${r.count < n ? `（${n - r.count} 个本来就在里面）` : ""}`);
      S.sel.clear(); await reload();
    });
    if (action === "unlist") {
      try {
        await api("list_members", { ids, op: "remove", id: S.source });
        toast(`已从「${titleEl.textContent}」移出 ${n} 个词${S.source !== "manual" ? "，不在别的词书里的放进了「自己添加的词」" : ""}`);
        S.sel.clear(); await reload();
      } catch (e) { fail(e); }
      return;
    }
    if (action === "dir") {
      const d = await choose(`选中的 ${n} 个词怎么考？`, "设成「看释义拼写」的词，复习时会给出中文释义，要把单词拼出来，也按记忆曲线安排复习。", DIRS.map(([k, t, d2]) => [String(k), t, d2]));
      if (d == null) return;
      try { await api("items_dir", { ids, dir: +d }); toast(`已把 ${n} 个词设成「${DIRS[+d][1]}」`); S.sel.clear(); await reload(); } catch (e) { fail(e); }
      return;
    }
    const sure = { reset: ["重新学这 " + n + " 个词？", "它们的学习记录会清零，当作新词重新出现。", { ok: "重新学" }],
                   delete: ["删除这 " + n + " 个词？", "这些词和它们的学习记录会从词库里删掉，不能恢复。", { ok: "删除", danger: true }] }[action];
    if (sure && !(await ask(...sure))) return;
    try {
      await api("items_bulk", { ids, action });
      toast({ prioritize: `${n} 个词已排到新词最前面`, suspend: `已搁置 ${n} 个词，不会再出现在复习里`, resume: `已恢复 ${n} 个词`,
              reset: `${n} 个词已重置为新词`, delete: `已删除 ${n} 个词` }[action]);
      S.sel.clear(); S.last = -1;
      await reload();
    } catch (e) { fail(e); }
  }

  root.append(h("div", { class: "library" },
    h("aside", { class: "lib-side" },
      h("div", { class: "rise" }, h("span", { class: "label", html: "<b>02</b> / LIBRARY<span class=\"sep\">·</span>词库" })),
      h("div", { class: "acts rise", style: { "--i": 1 } },
        h("button", { class: "btn sm", onclick: () => addWordModal(reload, S.source === "manual" || S.source?.startsWith("list:") ? S.source : null) }, "＋ 添加单词"),
        h("button", { class: "btn ghost sm", onclick: () => importModal(reload) }, "导入词表"),
        // 手机上一排放不下：听写纸、练拼写、快速过词收进「更多…」
        h("button", { class: "btn ghost sm acts-more", onclick: async () => {
          const k = await choose(S.source ? `「${titleEl.textContent}」` : "全部单词", null, [
            ["dict", "听写纸", "把当前列表里的词排成 A4 听写纸"], ["spell", "练拼写", "用当前列表里的词做自由拼写练习"],
            ["check", "快速过词", "把还没学的词快速过一遍：认识的直接标掉，不认识的先学"]]);
          if (k) root.querySelector(`.acts [data-act="${k}"]`)?.click();
        } }, "更多…"),
        h("button", { class: "btn ghost sm", onclick: () => dictationModal({ q: S.q, filter: filterParam(), source: S.q && S.scope === "all" ? null : S.source,
          sort: S.sort, total: S.total, title: S.q ? `搜索：${S.q}` : titleEl.textContent }), "data-act": "dict" }, "听写纸"),
        h("button", { class: "btn ghost sm", onclick: () => practiceFrom({ lib: true, q: S.q, filter: filterParam(), source: S.q && S.scope === "all" ? null : S.source },
          S.total, S.q ? `搜索“${S.q}”` : titleEl.textContent), "data-act": "spell" }, "练拼写"),
        h("button", { class: "btn ghost sm", "data-act": "check", title: "把还没学的词快速过一遍：认识的直接标掉，不认识的排到前面先学", onclick: () => {
          app.quickReq = { source: S.source, title: S.source ? titleEl.textContent : "全部单词" };
          location.hash = "#/check";
        } }, "快速过词")),
      pickEl, booksEl),
    h("div", { class: "lib-main" },
      h("div", { class: "lib-head rise", style: { "--i": 1 } }, h("div", {}, countEl, titleEl), multiBtn),
      h("div", { class: "lib-tools rise", style: { "--i": 2 } }, searchBox, chips, sortSeg, fWrap),
      headEl,
      wordsEl, bulkbar)));
  mainEl = root.querySelector(".lib-main");
  syncScope();
  // 手机上搜索框放到最上面（标题下面、添加单词按钮上面）
  if (phone()) {
    root.querySelector(".lib-side > .rise").after(h("div", { class: "lib-search rise", style: { "--i": 1 } }, searchBox));
    // 当前词书卡片、添加/导入按钮固定在最下面（单词列表在中间单独滚动）
    const acts = root.querySelector(".lib-side .acts");
    acts.classList.remove("rise"); pickEl.classList.remove("rise");
    root.querySelector(".library").append(h("div", { class: "lib-dock rise", style: { "--i": 3 } }, pickEl, h("div", { class: "acts-wrap" }, acts, bulkbar)));  // 多选栏正好盖在两个按钮的位置上，大小一样
  }
  app.keyHandler = (e, typing) => {
    if (!S.selecting) return false;
    if (e.key === "Escape") { setSelecting(false); return true; }
    if (!typing && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") { selectAll(); return true; }
    return false;
  };

  async function loadBooks() {
    const d = await api("books");
    const row = (b, src, isBook) => {
      const p = b.in_plan ? b.learned / b.in_plan : 0;
      const el = h("div", { class: "book" + (S.source === src ? " sel" : ""), onclick: () => select(src, b.title) },
        h("div", { class: "t" }, h("span", { text: b.title, title: b.title }), isBook && b.subtitle !== b.title ? h("small", { text: b.subtitle }) : null),
        h("div", { class: "m", text: b.enabled === false ? `${b.count.toLocaleString("en-US")} 词` : `已学 ${b.learned} / ${b.in_plan.toLocaleString("en-US")}` }),
        isBook ? h("button", { class: "plan" + (b.enabled !== false ? " on" : ""), text: b.enabled !== false ? "计划中" : "加入计划",
          title: b.enabled !== false ? "点击移出学习计划（学过的词会保留）" : "加入学习计划",
          onclick: (e) => { e.stopPropagation(); toggle(b, src, isBook, e.target); } })
          : h("button", { class: "plan" + (b.paused ? "" : " on"), text: b.paused ? "已暂停" : "管理", title: "重命名、暂停、合并、复制、删除这个词表",
            onclick: (e) => { e.stopPropagation(); manageList(b); } }),
        h("div", { class: "bar" }, h("i")));
      requestAnimationFrame(() => el.style.setProperty("--p", p));
      return el;
    };
    const en = d.books.filter((b) => b.lang === "en"), ja = d.books.filter((b) => b.lang === "ja");
    const cur = S.source === null ? null : [...d.lists.map((b) => [b.id, b]), ...d.books.map((b) => ["book:" + b.id, b])].find(([k]) => k === S.source)?.[1];
    const inPlan = d.lists.length + d.books.filter((b) => b.enabled !== false).length;
    pickTitle.textContent = cur ? cur.title : "全部单词";
    pickMeta.textContent = !cur ? (inPlan ? `${inPlan} 本在学习计划中 · 共 ${d.lists.length + d.books.length} 本可选` : `还没有词书在计划中 · 共 ${d.books.length} 本可选`)
      : cur.enabled === false ? `${cur.count.toLocaleString("en-US")} 词 · 未加入计划` : `已学 ${cur.learned} / ${cur.in_plan.toLocaleString("en-US")}`;
    fill(booksEl, 
      h("div", { class: "book" + (S.source === null ? " sel" : ""), onclick: () => select(null, "全部单词") }, h("div", { class: "t", text: "全部单词" }), h("div", { class: "m", text: "词库里的所有词" })),
      h("h4", { class: "label lists-h" }, h("span", { text: "我的词表" }),
        h("button", { class: "link new-list", text: "＋ 新建", title: "新建一个空词表，之后可以往里面加词", onclick: async (e) => {
          e.stopPropagation();
          const name = await promptName("新建词表", "", "给词表起个名字，比如「阅读里的生词」。之后添加单词时可以选放进这个词表，也可以在词库里多选一些词加进来。");
          if (!name) return;
          try { const r = await api("list_create", { name }); toast(`已新建「${r.title}」`); await loadBooks(); select(r.id, r.title); } catch (er) { fail(er); }
        } })),
      d.lists.map((b) => row(b, b.id, false)),
      h("h4", { class: "label", text: "英语词书" }), en.map((b) => row(b, "book:" + b.id, true)),
      h("h4", { class: "label", text: "日语词书 · JLPT" }), ja.map((b) => row(b, "book:" + b.id, true)));
    // 第一次进入词库时，侧栏的词书和右边的单词行一样依次浮现；之后刷新（加入/移出计划）不再重播
    if (!booksShown) {
      booksShown = true;
      [...booksEl.children].forEach((el, i) => {
        el.classList.add("rise");
        el.style.setProperty("--i", Math.min(i + 2, 14));
        el.style.animationDuration = ".6s";
        const done = (e) => {
          if (e.target !== el) return;
          el.removeEventListener("animationend", done);
          el.classList.remove("rise"); el.style.removeProperty("--i"); el.style.animationDuration = "";
        };
        el.addEventListener("animationend", done);
      });
    }
  }

  async function toggle(b, src, isBook, btn) {
    btn.disabled = true;
    try {
      if (b.enabled === false) {
        const r = await api("book_enable", { id: b.id });
        toast(`《${b.title}》已加入计划，新增 ${r.added} 词`);
      } else {
        const r = await api("source_remove", { id: src });
        toast(`已移出《${b.title}》：删除 ${r.removed} 个没学过的词${r.kept ? `，保留 ${r.kept} 个学过的` : ""}`);
        if (S.source === src) { S.source = null; titleEl.textContent = "全部单词"; }
      }
      await reload();
    } catch (e) { fail(e); btn.disabled = false; }
  }

  // 我的词表：暂停 / 继续、重命名、复制、合并、删除
  async function manageList(b) {
    const d = await api("books");
    const others = d.lists.filter((x) => x.id !== b.id);
    const k = await choose(`「${b.title}」`, `${b.in_plan.toLocaleString("en-US")} 个词，已学 ${b.learned}${b.paused ? " · 已暂停" : ""}`, [
      b.paused ? ["resume", "继续学习", "这个词表里的词重新出现在新词和复习里"] : ["pause", "暂停学习", "先不学这个词表：词和学习记录都留着，随时可以继续"],
      ["rename", "重命名", null],
      ["copy", "复制一份", "复制成一个新词表，之后两边可以分别增删"],
      others.length ? ["merge", "合并到别的词表…", "把这里的词都放进另一个词表，然后删掉这个"] : null,
      ["delete", "删除词表…", "可以选只删词表、词留着，或者连同没学过的词一起删"],
    ].filter(Boolean));
    try {
      if (k === "pause" || k === "resume") {
        await api("list_pause", { id: b.id, paused: k === "pause" });
        toast(k === "pause" ? `「${b.title}」已暂停，想学的时候点「已暂停」→ 继续学习` : `「${b.title}」继续学习`);
      } else if (k === "rename") {
        const name = await promptName("重命名词表", b.id === "manual" ? "" : b.title, b.id === "manual" ? "「自己添加的词」改名后会变成一个普通词表；之后再添加的词还是先放进「自己添加的词」。" : null);
        if (!name || name === b.title) return;
        const r = await api("list_rename", { id: b.id, name });
        toast(`已改名为「${r.title}」`);
        if (S.source === b.id) { S.source = r.id; titleEl.textContent = r.title; }
      } else if (k === "copy") {
        const name = await promptName("复制词表", `${b.title}（副本）`);
        if (!name) return;
        const r = await api("list_copy", { id: b.id, name });
        toast(`已复制成「${r.title}」，${r.count} 个词`);
      } else if (k === "merge") {
        const into = await choose(`把「${b.title}」合并到…`, "合并后这个词表会删掉，里面的词和学习记录都留着。", others.map((x) => [x.id, x.title, `${x.in_plan} 个词`]));
        if (!into) return;
        const r = await api("list_merge", { id: b.id, into });
        toast(`已合并到「${r.title}」`);
        if (S.source === b.id) { S.source = into; titleEl.textContent = r.title; }
      } else if (k === "delete") {
        const how = await choose(`删除「${b.title}」？`, "学过的词无论选哪种都会留着。", [
          ["keep", "只删词表，词都留着", b.id === "manual" ? "词还在词库里（在「全部单词」里能看到）" : "词放进「自己添加的词」，以后还能学"],
          ["delete", "连同没学过的词一起删", "没学过、也不在别的词书里的词会被删掉，不能恢复", true],
        ]);
        if (!how) return;
        if (how === "delete" && !(await ask(`确定删除「${b.title}」和里面没学过的词？`, "删掉的词不能恢复。", { ok: "删除", danger: true }))) return;
        const r = await api("list_delete", { id: b.id, words: how });
        toast(how === "delete" ? `已删除「${b.title}」：删掉 ${r.removed} 个没学过的词${r.kept ? `，保留 ${r.kept} 个学过的` : ""}` : `已删除「${b.title}」，词都留着`);
        if (S.source === b.id) { S.source = null; titleEl.textContent = "全部单词"; }
      } else return;
      await reload();
    } catch (e) { fail(e); }
  }

  function select(src, title) {
    sheet?.close();
    S.source = src;
    syncScope();
    titleEl.textContent = title;
    [...booksEl.querySelectorAll(".book")].forEach((el) => el.classList.remove("sel"));
    loadBooks();
    loadWords(true);
  }

  async function loadWords(reset) {
    if (reset) { S.offset = 0; wordsEl.scrollTop = 0; }
    const d = await api("items", { q: S.q, filter: filterParam(), source: S.q && S.scope === "all" ? null : S.source, sort: S.sort, offset: S.offset, limit: PAGE });
    S.total = d.total; S.now = Date.now() / 1000;
    countEl.textContent = `${d.total.toLocaleString("en-US")} WORDS`;
    const rows = d.items.map((it, i) => h("button", { class: "word-row rise" + (S.sel.has(it.id) ? " picked" : ""), "data-id": it.id,
      style: { "--i": Math.min(i, 14), "--d": "0ms", "animation-duration": ".5s" }, onclick: (e) => { if (S.held) { S.held = false; return; } S.selecting ? pick(e.currentTarget, e) : detail(it.id); } },
      h("i", { class: "ck" }), h("span", { class: "w", lang: it.lang, text: it.term }), h("span", { class: "r", text: it.reading }), h("span", { class: "d", text: it.definition }),
      h("span", { class: "s" }, h("i", { class: "dot " + it.status }), STATUS[it.status]),
      h("span", { class: "due", text: it.status === "new" || it.status === "suspended" ? "—" : fmtDue(it.due, S.now) })));
    if (reset) fill(wordsEl, rows); else { $(".more", wordsEl)?.remove(); wordsEl.append(...rows); }
    S.offset += d.items.length;
    if (S.selecting) paintSel();
    if (!d.total) {
      fill(wordsEl, h("div", { class: "empty" }, h("p", { class: "h3", text: S.q || S.filters.size ? "没有符合条件的词" : "这里还没有词" }),
        h("p", { text: S.q || S.filters.size ? "换个搜索词或筛选条件试试。" : phone() ? "选一本词书加入学习计划，或者添加、导入自己的词。" : "在左边把一本词书加入计划，或者添加、导入自己的词。" }),
        !S.q && !S.filters.size && phone() ? h("button", { class: "btn sm", style: { "margin-top": "18px" }, onclick: () => openPicker() }, "选择词书") : null));
    } else if (S.offset < d.total) {
      wordsEl.append(h("button", { class: "btn ghost sm more", onclick: () => loadWords(false) }, `再显示 ${Math.min(PAGE, d.total - S.offset)} 个`));
    }
  }

  async function reload() { await Promise.all([loadBooks(), loadWords(true)]); refreshNav(); }
  const detail = (id) => itemDrawer(id, () => { loadBooks(); loadWords(true); refreshNav(); });
  await reload();
  alignHead();
  return () => ro.disconnect();
}

// ------------------------------------------------------------------ 单词详情
export async function itemDrawer(id, onChange) {
  let it;
  try { it = await api("item", { id }); } catch (e) { return fail(e); }
  let dirty = false;
  const save = async (patch, msg) => { try { it = await api("item_update", { id, ...patch }); dirty = true; if (msg) toast(msg); render(); } catch (e) { fail(e); } };
  const body = h("div", { class: "drawer-body scroll" });
  const foot = h("div", { class: "drawer-foot" });
  const layer = openLayer("drawer", (close) => [
    h("div", { class: "drawer-head" }, h("span", { class: "label", text: "WORD · 单词详情" }), h("button", { class: "icon-btn", "aria-label": "关闭", html: icons.close, onclick: close })),
    body, foot], { onClose: () => dirty && onChange?.() });
  bindTips(layer.box);

  function render() {
    const c = it.card, now = Date.now() / 1000;
    const def = h("textarea", { class: "field", rows: 3, placeholder: "留空则使用内置词典的释义" });
    def.value = it.custom_definition ? it.definition : "";
    // 没改过释义时，把现在用的词典释义放进框里当提示：一眼看出可以在这里改
    if (!it.custom_definition && it.definition) def.placeholder = `现在用的是内置释义：${it.definition.split("\n").join("；")}\n觉得不对，可以在这里写自己的释义`;
    const note = h("textarea", { class: "field", rows: 2, placeholder: "写一句帮自己记住它的话…" });
    note.value = it.note;
    autoGrow(def); autoGrow(note);
    const exEn = h("input", { class: "field", placeholder: "例句（原文）" }), exZh = h("input", { class: "field", placeholder: "译文（可不填）", style: { "margin-top": "8px" } });
    const kv = (k, v) => h("div", {}, h("span", { class: "label", text: k }), h("span", { class: "num", text: v }));
    fill(body, 
      h("span", { class: "label", style: { display: "flex", gap: "8px", "align-items": "center", "margin-top": "14px" } }, h("i", { class: "dot " + it.status }), STATUS[it.status], it.sources.length ? " · " + it.sources.join(" / ") : ""),
      h("h2", { class: "term", lang: it.lang, text: it.term }),
      h("div", { class: "reading" }, it.reading ? (it.lang === "ja" ? it.reading : `/${it.reading}/`) : "",
        h("button", { class: "icon-btn", "aria-label": "朗读", html: icons.speaker, onclick: () => speak(it.term, it.lang) })),
      h("section", {}, h("span", { class: "label", text: "DEFINITION · 释义" }), defBlock(it.definition, 12, { style: { "max-height": "none" } }),
        it.auto_def ? h("p", { class: "auto-def", text: "这条中文释义是程序自动匹配的，仅供参考。" }) : null),
      wordExtras(it) ? h("section", {}, h("span", { class: "label", text: "WORD FAMILY · 词根与近反义" }), wordExtras(it)) : null,
      c ? h("section", {}, h("span", { class: "label", text: "MEMORY · 记忆状态" }),
        h("div", { class: "kv" }, kv("现在还记得", pct(c.recall)), kv("稳定度", c.stability < 10 ? c.stability.toFixed(1) + " 天" : Math.round(c.stability) + " 天"),
          kv("下次复习", fmtDue(c.due, now)), kv("复习 / 遗忘", `${c.reps} / ${c.lapses}`)),
        h("div", { class: "chart", style: { padding: "18px 0 0" } }, curveChart(c.curve, { retention: c.retention, height: 200, width: 490,
          marks: [{ t: c.elapsed_days, label: "现在", accent: true }, ...(c.due_days > c.elapsed_days + c.span * 0.06 ? [{ t: c.due_days, label: "下次复习" }] : [])] })),
        it.logs.length ? h("div", { style: { "margin-top": "14px" } }, h("span", { class: "label", style: { display: "block", "margin-bottom": "10px" }, text: "最近的评分（新 → 旧）" }),
          h("div", { class: "hist" }, it.logs.map((l) => h("i", { class: "r" + l.rating, "data-tip": `${new Date(l.ts * 1000).toLocaleDateString("zh-CN")}<br>${["", "忘记", "模糊", "认识", "太简单"][l.rating]}${l.mode === "spell" ? " · 拼写" : ""}` })))) : null) : null,
      h("section", {}, h("span", { class: "label", text: "EXAMPLES · 例句" }),
        it.examples.length ? it.examples.map((ex, i) => {
          const el = exampleEl(ex, it.term, it.lang);
          if (i < it.my_examples.length) el.append(h("button", { class: "link", style: { "margin-top": "4px" }, text: "删除这条", onclick: () => save({ examples: it.my_examples.filter((_, j) => j !== i) }, "例句已删除") }));
          return el;
        }) : h("p", { class: "mute small", text: "暂时没有例句。" }),
        h("div", { style: { "margin-top": "12px" } }, exEn, exZh,
          h("button", { class: "btn ghost sm", style: { "margin-top": "10px" }, onclick: () => exEn.value.trim() ? save({ examples: [...it.my_examples, { en: exEn.value, zh: exZh.value }] }, "例句已添加") : exEn.focus() }, "添加例句"))),
      h("section", {}, h("span", { class: "label", text: "TEST · 考察方式" }),
        h("div", { class: "seg dir-seg" }, DIRS.map(([k, t]) => h("button", { class: it.dir === k ? "on" : "", type: "button", text: t,
          onclick: () => it.dir !== k && save({ dir: k }, k ? `复习「${it.term}」时会${k === 1 ? "看释义拼写" : "两种方式轮流考"}` : "改回看单词想意思") }))),
        h("p", { class: "mute small", style: { "margin-top": "8px" }, text: "「看释义拼写」：复习时给出中文释义，要把单词拼出来，同样按记忆曲线安排。适合要会写的词。" })),
      h("section", {}, h("span", { class: "label", text: "MEMO · 助记" }), note),
      h("section", {}, h("span", { class: "label", text: "CUSTOM · 自定义释义" }), def,
        h("button", { class: "btn sm", style: { "margin-top": "12px" }, onclick: () => save({ note: note.value, definition: def.value }, "已保存") }, "保存助记和释义")));
    fill(foot, 
      h("button", { class: "btn ghost sm", onclick: () => save({ suspended: !it.suspended }, it.suspended ? "已恢复，会重新出现在复习里" : "已搁置，不会再出现在复习里") }, it.suspended ? "恢复学习" : "搁置（已经很熟）"),
      c ? h("button", { class: "btn ghost sm", onclick: async () => (await ask("重新学这个词？", "它的学习记录会清零，当作新词重新出现。", { ok: "重新学" })) && save({ reset: true }, "已重置为新词") }, "重新学") : null,
      h("button", { class: "btn danger sm", style: { "margin-left": "auto" }, onclick: async () => {
        if (!(await ask(`删除「${it.term}」？`, "这个词和它的学习记录会从词库里删掉，不能恢复。", { ok: "删除", danger: true }))) return;
        try { await api("item_delete", { ids: [id] }); dirty = true; toast("已删除"); layer.close(); } catch (e) { fail(e); } } }, "删除"));
  }
  render();
}

// ------------------------------------------------------------------ 小对话框：几个选项选一个 / 输入名字 / 选词表
// options: [key, 标题, 说明?, 危险?]；返回选中的 key，关掉返回 null
export function choose(title, text, options) {
  return new Promise((resolve) => {
    let answer = null;
    openLayer("modal", (close) => [
      h("div", { class: "modal-head" }, h("div", {}, h("h3", { class: "h3", style: { "font-size": "22px" }, text: title }), text ? h("p", { class: "mute small", style: { "margin-top": "8px" }, text }) : null),
        h("button", { class: "icon-btn", "aria-label": "关闭", html: icons.close, onclick: close })),
      h("div", { class: "modal-body choose" }, options.map(([k, t, d, danger]) => h("button", { class: "choice" + (danger ? " danger" : ""), type: "button",
        onclick: () => { answer = k; close(); } }, h("b", { text: t }), d ? h("span", { text: d }) : null))),
    ], { width: "460px", onClose: () => resolve(answer) });
  });
}

export function promptName(title, value = "", tip = null) {
  return new Promise((resolve) => {
    let answer = null;
    const input = h("input", { class: "field", value, maxlength: 40, placeholder: "词表名称", autocomplete: "off" });
    openLayer("modal", (close) => {
      const ok = () => { const v = input.value.trim(); if (!v) return input.focus(); answer = v; close(); };
      input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); ok(); } });
      setTimeout(() => { input.focus(); input.select(); }, 60);
      return [
        h("div", { class: "modal-head" }, h("h3", { class: "h3", style: { "font-size": "22px" }, text: title })),
        h("div", { class: "modal-body" }, tip ? h("p", { class: "mute small", style: { "margin-bottom": "12px" }, text: tip }) : null, input),
        h("div", { class: "modal-foot" }, h("button", { class: "btn ghost sm", type: "button", onclick: close }, "取消"), h("button", { class: "btn sm", type: "button", onclick: ok }, "确定")),
      ];
    }, { width: "440px", onClose: () => resolve(answer) });
  });
}

// 选一个自己的词表（或者新建一个）；onPick({id} 或 {new_name})
async function listPicker(title, onPick) {
  let d;
  try { d = await api("books"); } catch (e) { return fail(e); }
  const k = await choose(title, null, [...d.lists.map((x) => [x.id, x.title, `${x.in_plan.toLocaleString("en-US")} 个词`]), ["__new", "＋ 新建一个词表", null]]);
  if (!k) return;
  let target = { id: k };
  if (k === "__new") {
    const name = await promptName("新建词表");
    if (!name) return;
    target = { new_name: name };
  }
  try { await onPick(target); } catch (e) { fail(e); }
}

// ------------------------------------------------------------------ 添加单词
function addWordModal(onDone, listId = null) {
  let lang = "auto", added = 0;
  // 放进哪个词表：默认「自己添加的词」；在词库里正看着某个自己的词表时，默认放进那个词表
  const listSel = h("select", { class: "field", "aria-label": "放进哪个词表" }, h("option", { value: "manual", text: "自己添加的词" }));
  api("books").then((d) => {
    for (const x of d.lists) if (x.id !== "manual") listSel.append(h("option", { value: x.id, text: x.title }));
    listSel.append(h("option", { value: "__new", text: "＋ 新建词表…" }));
    if (listId) listSel.value = listId;
  }).catch(() => {});
  let lastList = listSel.value;
  listSel.addEventListener("change", async () => {
    if (listSel.value !== "__new") { lastList = listSel.value; return; }
    const name = await promptName("新建词表");
    if (!name) { listSel.value = lastList; return; }
    try {
      const r = await api("list_create", { name });
      listSel.insertBefore(h("option", { value: r.id, text: r.title }), listSel.lastChild);
      listSel.value = lastList = r.id;
      added++;  // 关掉时刷新词库左栏
    } catch (e) { fail(e); listSel.value = lastList; }
  });
  const term = h("input", { class: "big-input", placeholder: "输入单词", autofocus: true, autocomplete: "off", spellcheck: "false" });
  const reading = h("input", { class: "field", placeholder: "音标或假名（可不填）" });
  const def = h("textarea", { class: "field", rows: 3, placeholder: "释义。词典里有的词会自动填上，可以改。" });
  const note = h("input", { class: "field", placeholder: "助记（可不填）" });
  const sugg = h("div", { class: "sugg" });
  const status = h("span", { class: "label grow" });
  let auto = { def: "", reading: "" };
  const lookup = debounce(async () => {
    const t = term.value.trim();
    if (!t) { fill(sugg, ); status.textContent = ""; return; }
    try {
      const r = await api("lookup", { term: t, lang });
      if (term.value.trim() !== t) return;
      const e = r.entry && r.entry.word.toLowerCase() === t.toLowerCase() ? r.entry : null;
      if (def.value === auto.def) { def.value = auto.def = e?.translation || ""; }
      if (reading.value === auto.reading) { reading.value = auto.reading = e?.phonetic || ""; }
      status.textContent = r.exists ? "已经在词库里了" : e ? "词典里有这个词" : (r.entry ? `词典里有它的原形 ${r.entry.word}` : "词典里没有，请自己填释义");
      // type="button"：不然在输入框里按回车时，浏览器会把第一个候选词当成“提交按钮”点下去（attend 被换成 attendance）
      fill(sugg, ...r.suggest.filter((s) => s.word.toLowerCase() !== t.toLowerCase()).map((s) => h("button", { class: "chip", type: "button", text: s.word, onclick: () => { term.value = s.word; lookup(); term.focus(); } })));
    } catch (e) { fail(e); }
  }, 180);
  term.addEventListener("input", lookup);
  const submit = async () => {
    try {
      const given = def.value;
      const r = await api("add_word", { term: term.value, lang, reading: reading.value, definition: given, note: note.value, list: listSel.value === "__new" ? "manual" : listSel.value });
      added++;
      if (r.conflict) {
        // 词库里已经有这个词，填的释义又和原来的不一样：问一下用哪个
        const c = r.conflict;
        const k = await choose(`「${r.term}」已经在词库里了`, "这次填的释义和它现在的释义不一样，要用哪个？", [
          ["old", "保留原来的", c.current.split("\n").slice(0, 2).join("；").slice(0, 60)],
          ["new", "换成这次填的", c.given.split("\n").slice(0, 2).join("；").slice(0, 60)],
          ["both", "两个合在一起", "原来的释义后面接上这次填的"],
        ]);
        if (k === "new" || k === "both") {
          await api("item_update", { id: c.id, definition: k === "new" ? c.given : `${c.current.trim()}\n${c.given.trim()}` });
          toast(k === "new" ? `已把「${r.term}」的释义换成新的` : `已把新释义合并进「${r.term}」`);
        } else toast(`「${r.term}」已在词库里，释义没改，已提到前面优先学`);
      } else toast(r.added ? `已添加「${r.term}」${r.list !== "自己添加的词" ? `到「${r.list}」` : ""}` : `「${r.term}」已在词库里${r.list !== "自己添加的词" ? `，已加入「${r.list}」` : ""}，已提到前面优先学`);
      term.value = def.value = reading.value = note.value = ""; auto = { def: "", reading: "" };
      fill(sugg, ); status.textContent = ""; term.focus();
    } catch (e) { fail(e); }
  };
  const seg = h("div", { class: "seg" }, [["auto", "自动"], ["en", "英语"], ["ja", "日语"]].map(([k, t]) =>
    h("button", { class: k === "auto" ? "on" : "", type: "button", text: t, onclick: (e) => { lang = k; [...seg.children].forEach((b) => b.classList.toggle("on", b === e.target)); lookup(); } })));
  openLayer("modal", (close) => {
    const form = h("form", { onsubmit: (e) => { e.preventDefault(); submit(); } },
      h("div", { class: "modal-head" }, h("div", {}, h("span", { class: "label", text: "ADD · 添加单词" }), h("h3", { class: "h2", style: { "margin-top": "10px" }, text: "加一个生词" })),
        h("button", { class: "icon-btn", type: "button", "aria-label": "关闭", html: icons.close, onclick: close })),
      h("div", { class: "modal-body" },
        h("div", { class: "form-row" }, term, sugg),
        h("div", { class: "form-row" }, h("span", { class: "label", text: "语言" }), seg),
        h("div", { class: "form-row" }, h("span", { class: "label", text: "读音" }), reading),
        h("div", { class: "form-row" }, h("span", { class: "label", text: "释义" }), def),
        h("div", { class: "form-row" }, h("span", { class: "label", text: "助记" }), note),
        h("div", { class: "form-row" }, h("span", { class: "label", text: "放进" }), listSel)),
      h("div", { class: "modal-foot" }, status, h("button", { class: "btn ghost sm", type: "button", onclick: close }, "完成"), h("button", { class: "btn sm", type: "submit" }, "添加", h("kbd", { text: "ENTER" }))));
    def.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); } });
    return form;
  }, { onClose: () => added && onDone() });
}

// ------------------------------------------------------------------ 练拼写：把词库当前列表 / 选中的词交给自由拼写
function practiceFrom(params, total, title) {
  if (!total) return toast("现在的列表里没有词，换个词书或筛选条件再试");
  app.practiceReq = { params, total, title };
  location.hash = "#/review?mode=practice&lib=1";
}

// ------------------------------------------------------------------ 听写纸
// 把词库当前列出的词（或多选选中的词）排成 A4 听写纸：电脑版直接存成 PDF，安卓版交给系统打印（可以选“另存为 PDF”）
function dictationModal(ctx) {
  if (!ctx.total) return toast("现在的列表里没有词，换个词书或筛选条件再试");
  const opt = { mode: "zh", count: Math.min(40, ctx.total) || 40, shuffle: true, answers: true };
  const seg = (key, opts) => {
    const el = h("div", { class: "seg" }, opts.map(([k, t]) => h("button", { "data-k": String(k), text: t, onclick: () => { opt[key] = k; sync(); } })));
    const sync = () => [...el.children].forEach((b) => b.classList.toggle("on", b.dataset.k === String(opt[key])));
    sync();
    return el;
  };
  const tog = (key, label) => {
    const el = h("button", { class: "toggle", role: "switch", "aria-label": label, "aria-checked": String(opt[key]),
      onclick: () => { opt[key] = !opt[key]; el.setAttribute("aria-checked", String(opt[key])); } });
    return el;
  };
  const counts = [20, 40, 60, 100].filter((n) => n < ctx.total).map((n) => [n, String(n)]).concat([[0, ctx.total > 2000 ? "2000" : `全部 ${ctx.total}`]]);
  if (!counts.some(([n]) => n === opt.count)) opt.count = counts[0][0];
  const name = h("input", { class: "field", value: ctx.title || "单词听写", maxlength: 40, "aria-label": "标题" });
  const row = (t, d, ctl) => h("div", { class: "set-row dict-row" }, h("div", { class: "txt" }, h("b", { text: t }), d ? h("span", { text: d }) : null), h("div", { class: "ctl" }, ctl));
  openLayer("modal", (close) => {
    const go = h("button", { class: "btn sm", onclick: async () => {
      go.disabled = true;
      try { await makeDictation({ ...(ctx.ids ? { ids: ctx.ids } : { q: ctx.q, filter: ctx.filter, source: ctx.source, sort: ctx.sort }),
        mode: opt.mode, count: opt.count, shuffle: opt.shuffle, answers: opt.answers, title: name.value.trim() }); close(); }
      catch (e) { fail(e); } finally { go.disabled = false; }
    } }, app.info.android ? "打印 / 存成 PDF" : "生成 PDF");
    return [
      h("div", { class: "modal-head" }, h("div", {}, h("span", { class: "label", text: "DICTATION · 听写纸" }),
        h("h3", { class: "h2", style: { "margin-top": "10px" }, text: "打印听写纸" })),
        h("button", { class: "icon-btn", "aria-label": "关闭", html: icons.close, onclick: close })),
      h("div", { class: "modal-body dict-body" },
        h("p", { class: "note", text: `从${ctx.ids ? "选中的" : "当前列表里的"} ${ctx.total.toLocaleString("en-US")} 个词里出题，排成 A4 纸，一页 40 题，最后附答案。` }),
        row("标题", null, name),
        row("题型", null, seg("mode", [["zh", "看释义写单词"], ["word", "看单词写释义"]])),
        row("题数", ctx.total > 2000 ? "最多 2000 个" : null, seg("count", counts)),
        row("打乱顺序", null, tog("shuffle", "打乱顺序")),
        row("附答案页", null, tog("answers", "附答案页"))),
      h("div", { class: "modal-foot" }, h("button", { class: "btn ghost sm", onclick: close }, "取消"), go),
    ];
  }, { width: "600px" });
}

async function makeDictation(p) {
  if (window.ShiciAndroid?.printHtml) {
    const r = await api("dictation", p);
    window.ShiciAndroid.printHtml(r.html, location.origin + "/", r.filename.replace(/\.pdf$/, ""));
    return toast("在打印页面里选「另存为 PDF」就能存到手机，也可以直接连打印机", 5000);
  }
  if (app.info.pdf) {
    const r = await api("dictation_pdf", p);
    saveDownload(r, "application/pdf");
    return toast(`听写纸已生成（${r.count} 题），选一个地方保存就行`, 4500);
  }
  // 浏览器里：新开一页直接打印
  const r = await api("dictation", p);
  const w = window.open("", "_blank");
  if (!w) return toast("浏览器拦截了新窗口，请允许弹出窗口后再试");
  w.document.write(r.html.replace("<head>", `<head><base href="${location.origin}/">`));
  w.document.close();
  setTimeout(() => w.print(), 600);
}

// ------------------------------------------------------------------ 导入词表
function importModal(onDone) {
  let imported = false, preview = null, withMissing = false;
  const body = h("div", { class: "modal-body" });
  const foot = h("div", { class: "modal-foot" });
  const file = h("input", { type: "file", accept: ".txt,.csv,.tsv,.xlsx", style: { display: "none" } });
  const name = h("input", { class: "field", placeholder: "给这个词表起个名字" });

  const read = (f) => new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(r.result.split(",")[1] || ""); r.onerror = rej; r.readAsDataURL(f); });
  async function take(f) {
    if (!f) return;
    if (f.size > 8e6) return toast("文件太大了（上限 8 MB）");
    try {
      preview = await api("import_preview", { filename: f.name, data: await read(f) });
      if (!preview.total) return toast("没有在文件里找到单词");
      name.value = f.name.replace(/\.[^.]+$/, "");
      step2();
    } catch (e) { fail(e); }
  }
  file.addEventListener("change", () => take(file.files[0]));

  function step1() {
    const drop = h("div", { class: "drop", tabindex: 0, onclick: () => file.click(), onkeydown: (e) => e.key === "Enter" && file.click() },
      h("span", { html: icons.upload }), h("b", { text: app.info.android ? "点击选择文件" : "点击选择文件，或把文件拖到这里" }), h("span", { class: "small mute", text: "支持 .txt  .csv  .tsv  .xlsx" }));
    drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
    drop.addEventListener("dragleave", () => drop.classList.remove("over"));
    drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); take(e.dataTransfer.files[0]); });
    fill(body, drop, file,
      h("p", { class: "small mute", style: { "margin-top": "16px" }, html: "每行一个单词就可以，释义会从内置词典自动补上。<br>也可以写成“单词 + 释义”两列（用制表符、逗号或两个以上空格隔开），带表头的表格会自动识别列。" }));
    fill(foot, );
  }

  function step2() {
    const usable = () => preview.rows.filter((r) => r.ok || withMissing);  // 已在词库的词也算：会归到这个词表并提前学
    const btn = h("button", { class: "btn sm" });
    const refresh = () => { const n = usable().length; btn.textContent = `导入 ${n} 个词`; btn.disabled = !n; };
    const sum = (n, t) => h("span", {}, h("b", { class: "num", text: n }), t);
    const chk = h("button", { class: "toggle", role: "switch", "aria-checked": "false", "aria-label": "也导入缺释义的词",
      onclick: () => { withMissing = !withMissing; chk.setAttribute("aria-checked", withMissing); refresh(); } });
    fill(body, 
      h("div", { class: "sumline small mute" }, sum(preview.total, "个词"), sum(preview.found, "个有释义"), sum(preview.missing, "个缺释义"), sum(preview.existing, "个已在词库")),
      h("div", { class: "pv scroll" }, preview.rows.slice(0, 300).map((r) => h("div", { class: "pv-row" },
        h("b", { lang: r.lang, text: r.term }), h("span", { text: r.definition || r.dict || "—" }),
        h("span", { class: "tag" + (r.exists ? " dup" : r.ok ? "" : " miss"), text: r.exists ? "已在词库" : r.ok ? (r.definition ? "自带释义" : "词典") : "缺释义" }))),
        preview.total > 300 ? h("div", { class: "pv-row" }, h("span", { class: "mute", text: `…还有 ${preview.total - 300} 个` })) : null),
      preview.missing ? h("div", { class: "set-row", style: { padding: "6px 0 14px", border: 0 } },
        h("div", { class: "txt" }, h("b", { text: "也导入缺释义的词" }), h("span", { text: "导入后可以在词库里给它们补上释义。" })), chk) : null,
      h("div", { class: "form-row" }, h("span", { class: "label", text: "词表名称" }), name));
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        const r = await api("import_commit", { name: name.value, rows: usable() });
        imported = true;
        toast(`「${r.name}」：新增 ${r.added} 个词${r.existed ? `，另有 ${r.existed} 个原来就在词库` : ""}，都会优先学`);
        layer.close();
      } catch (e) { fail(e); btn.disabled = false; }
    };
    fill(foot, h("button", { class: "link grow", type: "button", text: "换一个文件", onclick: step1 }), btn);
    refresh();
  }

  const layer = openLayer("modal", (close) => [
    h("div", { class: "modal-head" }, h("div", {}, h("span", { class: "label", text: "IMPORT · 导入词表" }), h("h3", { class: "h2", style: { "margin-top": "10px" }, text: "导入自己的词表" })),
      h("button", { class: "icon-btn", "aria-label": "关闭", html: icons.close, onclick: close })),
    body, foot], { width: "680px", onClose: () => imported && onDone() });
  step1();
}
