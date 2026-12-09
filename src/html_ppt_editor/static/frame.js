// Runs inside the preview frame, at the end of the served copy (preview.py). The frame is an origin of its own:
// it talks to the editor page only with postMessage, and the page decides what to do with what it hears.
// What it does:
//  - hand-editing mode (turned on by the page): a click picks the element under the pointer (blue proof mark) and
//    tells the page which one (its marker number and fingerprint); a double click on a piece of text opens it for
//    typing, showing the text as written in the source (scripts may have changed what is on screen), with bold,
//    italic and underline; Enter or leaving the text saves it, Shift+Enter is a line break, Esc cancels.
//  - reports what the browser saw: script errors and files that failed to load (for Claude's html_check).
//  - reports where the person is (window scroll, scrolled boxes, the page's saved settings), and puts them back
//    when the next version is drawn.
(function () {
  "use strict";
  var S = window.__HPE__ || {};
  var FR = S.frags || [];
  var EL = S.elems || [];
  var root = document.documentElement;
  var editMode = false;
  var selected = null;
  var editing = null; // {el, n, shown}
  var boxes = {}; // scrolled elements: k -> {k, key, l, t}

  function say(kind, data) {
    data = data || {};
    data.hpe = 1;
    data.kind = kind;
    data.v = S.v;
    parent.postMessage(data, "*");
  }

  // ── marks ──────────────────────────────────────────────────────────
  var style = document.createElement("style");
  style.setAttribute("data-hpe", "");
  style.textContent =
    "html.hpe-edit [data-hpe-e]{cursor:pointer}" +
    "html.hpe-edit [data-hpe-e]:hover{outline:1px dashed #7cc4ea!important;outline-offset:1px}" +
    ".hpe-sel{outline:2px solid #2F9BD6!important;outline-offset:2px}" +
    ".hpe-editing{outline:2px solid #2F9BD6!important;outline-offset:3px;background:rgba(223,241,250,.55)!important;cursor:text!important}" +
    "#hpe-bar{position:fixed;z-index:2147483647;display:flex;gap:2px;padding:3px;background:#fff;border:1px solid #2F9BD6;" +
    "border-radius:6px;box-shadow:0 2px 10px rgba(31,35,40,.18);font:13px/1.2 system-ui,'Apple SD Gothic Neo','Noto Sans KR',sans-serif}" +
    "#hpe-bar button{all:unset;padding:5px 8px;border-radius:4px;color:#1F2328;cursor:pointer}" +
    "#hpe-bar button:hover,#hpe-bar button:focus-visible{background:#DFF1FA}" +
    "#hpe-bar .hpe-save{background:#2F9BD6;color:#fff}#hpe-bar .hpe-save:hover{background:#2484ba}" +
    "#hpe-bar .hpe-sep{width:1px;background:#d6dbe0;margin:2px 3px}" +
    "#hpe-bar .hpe-hint{display:none;align-self:center;padding:0 8px;color:#5a626c;max-width:260px}";
  (document.head || root).appendChild(style);

  function stampOf(node, attr) {
    while (node && node.nodeType !== 1) node = node.parentNode;
    return node && node.closest ? node.closest("[" + attr + "]") : null;
  }

  function describe(el) {
    var k = +el.getAttribute("data-hpe-e");
    var info = EL[k] || {};
    var text = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
    if (!text && el.tagName === "IMG") text = el.getAttribute("alt") || "그림";
    // the way up to <body>, for the path bar under the preview: each step that can be picked has its marker number
    var path = [];
    for (var a = el; a && a.nodeType === 1 && a !== document.documentElement; a = a.parentElement) {
      var cls = (a.getAttribute("class") || "").split(/\s+/).filter(function (c) { return c && c.indexOf("hpe-") !== 0; })[0] || "";
      var mark = a.getAttribute("data-hpe-e");
      path.unshift({ k: mark == null ? null : +mark, tag: a.tagName.toLowerCase(), cls: cls });
      if (a.tagName === "BODY") break;
    }
    return { k: k, key: info.key, tag: (info.tag || el.tagName).toLowerCase(), text: text.slice(0, 80), img: el.tagName === "IMG", path: path.slice(-8) };
  }

  function select(el, quiet) {
    if (selected) selected.classList.remove("hpe-sel");
    selected = el;
    if (el) el.classList.add("hpe-sel");
    if (!quiet) say("select", { el: el ? describe(el) : null });
  }

  // ── typing into a piece of text ────────────────────────────────────
  var bar = null;
  function button(label, title, cls, fn) {
    var b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.title = title;
    if (cls) b.className = cls;
    b.addEventListener("mousedown", function (ev) {
      ev.preventDefault(); // keep the caret in the text
    });
    b.addEventListener("click", function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      fn();
    });
    return b;
  }
  function showBar() {
    if (!bar) {
      bar = document.createElement("div");
      bar.id = "hpe-bar";
      bar.setAttribute("data-hpe", "");
      bar.appendChild(button("굵게", "굵게 (Ctrl+B)", "", bold));
      bar.appendChild(button("기울임", "기울임 (Ctrl+I)", "", function () { document.execCommand("italic"); }));
      bar.appendChild(button("밑줄", "밑줄 (Ctrl+U)", "", function () { document.execCommand("underline"); }));
      var sep = document.createElement("span");
      sep.className = "hpe-sep";
      bar.appendChild(sep);
      bar.appendChild(button("취소", "고친 것을 버림 (Esc)", "", function () { finish(false); }));
      bar.appendChild(button("저장", "저장 (Enter)", "hpe-save", function () { finish(true); }));
      hintBox = document.createElement("span");
      hintBox.className = "hpe-hint";
      bar.appendChild(hintBox);
      root.appendChild(bar);
    }
    hint("");
    placeBar();
  }
  var hintBox = null;
  var hintTimer = null;
  function hint(text) {
    if (!hintBox) return;
    hintBox.textContent = text;
    hintBox.style.display = text ? "inline-block" : "none";
    clearTimeout(hintTimer);
    if (text) hintTimer = setTimeout(function () { hint(""); }, 4000);
    placeBar();
  }
  function bold() {
    // text that is bold by its own style (a heading) would be un-bolded by the browser's bold command, which this
    // editor does not keep: say so instead of silently doing nothing
    var sel = getSelection();
    var node = sel.anchorNode;
    var host = node && (node.nodeType === 1 ? node : node.parentNode);
    var tag = host && host.closest ? host.closest("b,strong") : null;
    var ownTag = tag && editing && editing.el.contains(tag);
    if (document.queryCommandState("bold") && !ownTag) {
      hint("이미 굵게 보이는 글입니다(제목 같은 서식) — 더 굵게 할 수 없습니다.");
      return;
    }
    document.execCommand("bold");
  }
  function placeBar() {
    if (!bar || !editing) return;
    var r = editing.el.getBoundingClientRect();
    var top = r.top - bar.offsetHeight - 8;
    if (top < 4) top = r.bottom + 8;
    bar.style.top = Math.max(4, Math.min(top, innerHeight - bar.offsetHeight - 4)) + "px";
    bar.style.left = Math.max(4, Math.min(r.left, innerWidth - bar.offsetWidth - 4)) + "px";
  }
  function caretAt(x, y) {
    var range = null;
    if (document.caretRangeFromPoint) range = document.caretRangeFromPoint(x, y);
    else if (document.caretPositionFromPoint) {
      var p = document.caretPositionFromPoint(x, y);
      if (p) {
        range = document.createRange();
        range.setStart(p.offsetNode, p.offset);
      }
    }
    var sel = getSelection();
    sel.removeAllRanges();
    if (range && editing && editing.el.contains(range.startContainer)) {
      range.collapse(true);
      sel.addRange(range);
    } else if (editing) {
      range = document.createRange();
      range.selectNodeContents(editing.el);
      range.collapse(false);
      sel.addRange(range);
    }
  }
  function start(el, x, y) {
    if (editing) finish(true);
    var n = +el.getAttribute("data-hpe-t");
    if (!(n in FR)) return;
    editing = { el: el, n: n, shown: el.innerHTML };
    el.innerHTML = FR[n]; // the source as written, not what scripts made of it
    el.classList.add("hpe-editing");
    el.contentEditable = "true";
    el.focus();
    caretAt(x, y);
    showBar();
    say("editing", { on: true }); // the page waits with a redraw until this text is saved or cancelled
  }
  function finish(save) {
    if (!editing) return;
    var e = editing;
    editing = null;
    e.el.contentEditable = "false";
    e.el.removeAttribute("contenteditable");
    e.el.classList.remove("hpe-editing");
    if (bar) bar.style.top = "-1000px";
    var now = e.el.innerHTML;
    if (save && now !== FR[e.n]) {
      say("patch", { n: e.n, old: FR[e.n], new: now }); // (a patch also ends the typing)
      e.el.style.opacity = "0.55"; // saving: the next version will be drawn in its place
    } else {
      e.el.innerHTML = e.shown;
      say("editing", { on: false });
    }
  }

  // ── pointer and keys, in hand-editing mode only ────────────────────
  function inBar(t) {
    return bar && bar.contains(t);
  }
  document.addEventListener(
    "click",
    function (ev) {
      if (!editMode || inBar(ev.target)) return;
      if (editing && editing.el.contains(ev.target)) return; // moving the caret
      ev.preventDefault();
      ev.stopPropagation();
      if (editing) finish(true);
      select(stampOf(ev.target, "data-hpe-e"));
    },
    true
  );
  document.addEventListener(
    "dblclick",
    function (ev) {
      if (!editMode || inBar(ev.target)) return;
      var t = stampOf(ev.target, "data-hpe-t");
      if (!t || (editing && editing.el === t)) return;
      ev.preventDefault();
      ev.stopPropagation();
      select(stampOf(t, "data-hpe-e") || t);
      start(t, ev.clientX, ev.clientY);
    },
    true
  );
  ["mousedown", "mouseup", "pointerdown", "pointerup", "touchstart", "submit"].forEach(function (type) {
    document.addEventListener(
      type,
      function (ev) {
        if (!editMode || inBar(ev.target)) return;
        if (editing && editing.el.contains(ev.target)) return;
        ev.stopPropagation(); // the page's own handlers (slide changes on click...) stay quiet while editing by hand
        if (type === "submit") ev.preventDefault();
      },
      true
    );
  });
  document.addEventListener(
    "keydown",
    function (ev) {
      if (editing) {
        ev.stopPropagation(); // typing must not drive the page (arrow keys changing slides...)
        if (ev.key === "Escape") {
          ev.preventDefault();
          finish(false);
        } else if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
          ev.preventDefault();
          finish(true);
        } else if (ev.key === "Enter" && ev.shiftKey) {
          ev.preventDefault();
          document.execCommand("insertLineBreak") || document.execCommand("insertHTML", false, "<br>");
        }
        return;
      }
      if (editMode && ev.key === "Escape" && selected) select(null);
    },
    true
  );
  document.addEventListener(
    "paste",
    function (ev) {
      if (!editing) return;
      ev.preventDefault(); // plain text only: what a browser pastes as HTML is not the source's markup
      var text = (ev.clipboardData || window.clipboardData).getData("text/plain");
      document.execCommand("insertText", false, text);
    },
    true
  );
  document.addEventListener(
    "focusout",
    function (ev) {
      if (!editing || ev.target !== editing.el || inBar(ev.relatedTarget)) return;
      // focus that leaves the preview for the page around it (its toolbar, the chat) keeps the text open: the page
      // asks for a save before it does anything with the document. Focus moving elsewhere in the preview saves.
      setTimeout(function () {
        if (editing && document.hasFocus() && !editing.el.contains(document.activeElement)) finish(true);
      }, 0);
    },
    true
  );
  addEventListener("scroll", placeBar, true);
  addEventListener("resize", placeBar);

  // ── where the person is ────────────────────────────────────────────
  var told = null;
  function where() {
    return {
      scroll: { x: scrollX, y: scrollY, boxes: Object.keys(boxes).map(function (k) { return boxes[k]; }) },
      storage: window.__HPE_STORE__ ? window.__HPE_STORE__() : null,
    };
  }
  var lastWhere = "";
  function tellWhere() {
    clearTimeout(told);
    told = setTimeout(function () {
      var w = where();
      var text = JSON.stringify(w);
      if (text === lastWhere) return; // nothing new to keep
      lastWhere = text;
      say("where", w);
    }, 250);
  }
  addEventListener(
    "scroll",
    function (ev) {
      var t = ev.target;
      if (t && t.nodeType === 1 && t.hasAttribute("data-hpe-e")) {
        var k = +t.getAttribute("data-hpe-e");
        // kept by id, or by marker number and tag: a box's own fingerprint changes whenever something inside it is edited
        boxes[k] = { k: k, tag: t.tagName.toLowerCase(), id: t.id || null, l: t.scrollLeft, t: t.scrollTop };
      }
      tellWhere();
    },
    true
  );
  // Put the person back where they were. A deck may lay itself out again after load (fonts arriving, a zoom re-fit)
  // and may scroll smoothly, which cancels a scroll started too early: so the place is set without animation, and
  // set again a few times while the page settles, until the person moves on their own.
  var moved = false;
  ["wheel", "touchstart", "pointerdown", "keydown"].forEach(function (type) {
    addEventListener(type, function () { moved = true; }, { capture: true, passive: true });
  });
  function place(el, left, top) {
    if (Math.abs(el.scrollLeft - left) < 2 && Math.abs(el.scrollTop - top) < 2) return;
    try {
      el.scrollTo({ left: left, top: top, behavior: "instant" });
    } catch (e) {
      el.scrollLeft = left;
      el.scrollTop = top;
    }
  }
  function restore() {
    if (moved) return;
    var s = S.scroll || {};
    (s.boxes || []).forEach(function (b) {
      var el = b.id ? document.getElementById(b.id) : document.querySelector('[data-hpe-e="' + b.k + '"]');
      if (el && el.tagName.toLowerCase() === b.tag) {
        place(el, b.l || 0, b.t || 0);
        boxes[b.k] = b;
      }
    });
    if (s.x || s.y) {
      try {
        window.scrollTo({ left: s.x || 0, top: s.y || 0, behavior: "instant" });
      } catch (e) {
        window.scrollTo(s.x || 0, s.y || 0);
      }
    }
  }

  // ── what the browser saw ───────────────────────────────────────────
  var reported = null;
  var lastReport = "";
  function report() {
    // at most one measurement per 400 ms (a page that changes all the time cannot keep postponing it), and the page
    // is told only when the result differs from what it was told last
    if (reported) return;
    reported = setTimeout(function () {
      reported = null;
      var found = { errors: window.__HPE_ERRORS__ || [], failed: window.__HPE_FAILED__ || [], overflow: overflow(), unmeasured: unmeasured() };
      var text = JSON.stringify(found);
      if (text !== lastReport) {
        lastReport = text;
        say("report", found);
      }
      tellWhere(); // the page's saved settings (localStorage stand-in) may have changed too
    }, 400);
  }
  window.__HPE_TELL__ = report;
  // Overflow of a slide or card = text or pictures that do not fit in it. Measured on what a person actually sees:
  //  - text is taken where it is visible: what a box inside the slide clips on purpose (a scrolling code box, a
  //    one-line title with an ellipsis, a scrolling table) is hidden by design and does not count;
  //  - text in the normal flow must stay inside the slide's content box (its padding is meant to stay clear);
  //    text placed absolutely (captions, labels) must stay inside the slide's clipping edge;
  //  - pictures count when they are in the flow; placed pictures and shapes are decoration;
  //  - a slide that is not shown has no layout: it is measured when it comes into view, and until then reported as
  //    not measured.
  var measured = {}; // unit number -> {y, x}
  var styles = null;
  function css(el) {
    var s = styles.get(el);
    if (!s) {
      s = getComputedStyle(el);
      styles.set(el, s);
    }
    return s;
  }
  function visible(rect, from, unit) {
    var l = rect.left, t = rect.top, r = rect.right, b = rect.bottom;
    for (var a = from; a && a !== unit; a = a.parentElement) {
      var s = css(a);
      if (s.overflowX === "visible" && s.overflowY === "visible") continue;
      var c = a.getBoundingClientRect();
      if (s.overflowX !== "visible") { l = Math.max(l, c.left); r = Math.min(r, c.right); }
      if (s.overflowY !== "visible") { t = Math.max(t, c.top); b = Math.min(b, c.bottom); }
      if (r <= l || b <= t) return null;
    }
    return { r: r, b: b };
  }
  function grow(into, v) {
    into.b = Math.max(into.b, v.b);
    into.r = Math.max(into.r, v.r);
  }
  function extent(node, unit, placed, acc) {
    for (var c = node.firstChild; c; c = c.nextSibling) {
      if (c.nodeType === 3) {
        if (!c.data.trim()) continue;
        var range = document.createRange();
        range.selectNodeContents(c);
        var rects = range.getClientRects();
        for (var i = 0; i < rects.length; i++) {
          if (!rects[i].width) continue;
          var v = visible(rects[i], node, unit);
          if (v) grow(placed ? acc.placed : acc.flow, v);
        }
      } else if (c.nodeType === 1 && !c.hasAttribute("data-hpe")) {
        var s = css(c);
        if (s.display === "none" || s.visibility === "hidden" || parseFloat(s.opacity) === 0) continue;
        var isPlaced = placed || s.position === "absolute" || s.position === "fixed";
        if (/^(img|svg|canvas|video|picture|iframe|object)$/i.test(c.tagName)) {
          if (isPlaced) continue;
          var v2 = visible(c.getBoundingClientRect(), node, unit);
          if (v2) grow(acc.flow, v2);
          continue;
        }
        extent(c, unit, isPlaced, acc);
      }
    }
  }
  function measure() {
    styles = new Map();
    (S.units || []).forEach(function (k, i) {
      var el = document.querySelector('[data-hpe-e="' + k + '"]');
      if (!el) return;
      var box = el.getBoundingClientRect();
      if (!box.width || !box.height || css(el).visibility === "hidden") return; // not shown now
      var acc = { flow: { b: -Infinity, r: -Infinity }, placed: { b: -Infinity, r: -Infinity } };
      extent(el, el, false, acc);
      // edges in the same (possibly zoomed) pixels as the rectangles; results in the page's own CSS pixels
      var scale = el.offsetHeight ? box.height / el.offsetHeight : 1;
      var cs = css(el);
      var px = function (v) { return (parseFloat(v) || 0) * scale; };
      var clipB = box.bottom - px(cs.borderBottomWidth), clipR = box.right - px(cs.borderRightWidth);
      var contentB = clipB - px(cs.paddingBottom), contentR = clipR - px(cs.paddingRight);
      var y = Math.max(acc.flow.b - contentB, acc.placed.b - clipB) / scale;
      var x = Math.max(acc.flow.r - contentR, acc.placed.r - clipR) / scale;
      measured[i + 1] = { y: y > 2 ? Math.round(y) : 0, x: x > 4 ? Math.round(x) : 0 };
    });
    styles = null;
  }
  function overflow() {
    measure();
    var found = [];
    Object.keys(measured).forEach(function (n) {
      var m = measured[n];
      if (m.y || m.x) found.push({ n: +n, y: m.y, x: m.x });
    });
    return found;
  }
  function unmeasured() {
    var out = [];
    (S.units || []).forEach(function (k, i) { if (!measured[i + 1]) out.push(i + 1); });
    return out;
  }
  // measure again when the page may show something new (a click, a key, an animation ending, a class or style change)
  ["click", "keyup", "hashchange", "transitionend", "animationend"].forEach(function (type) { addEventListener(type, report, true); });
  if (window.MutationObserver && (S.units || []).length) {
    new MutationObserver(report).observe(document.body || root, { attributes: true, subtree: true, attributeFilter: ["class", "style", "hidden"] });
  }

  // ── the page talks to us ───────────────────────────────────────────
  addEventListener("message", function (ev) {
    if (ev.source !== parent || !ev.data || ev.data.hpe !== 1) return;
    var m = ev.data;
    if (m.kind === "mode") {
      editMode = !!m.on;
      root.classList.toggle("hpe-edit", editMode);
      if (!editMode) {
        if (editing) finish(true);
        select(null, true);
      }
    } else if (m.kind === "flush") {
      // the page is about to download, send, switch tab... : save what is being typed first, then say so
      if (editing) finish(true);
      say("flushed", {});
    } else if (m.kind === "select") {
      var el = m.k == null ? null : document.querySelector('[data-hpe-e="' + m.k + '"]');
      select(el, !el); // tell the page what is picked now (its number and fingerprint in this version)
      if (el && m.reveal) el.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  });

  function ready() {
    restore();
    requestAnimationFrame(restore);
    [150, 400, 800, 1300, 2000].forEach(function (ms) { setTimeout(restore, ms); });
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(function () { requestAnimationFrame(restore); });
    say("ready", {});
    setTimeout(report, 900);
    setTimeout(report, 2500);
  }
  if (document.readyState === "complete") ready();
  else addEventListener("load", ready);
})();
