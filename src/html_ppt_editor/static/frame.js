// Runs inside the preview frame, at the end of the served copy (preview.py). The frame is an origin of its own:
// it talks to the editor page only with postMessage, and the page decides what to do with what it hears.
// What it does:
//  - hand-editing mode (turned on by the page, the 편집 tab): a click in a text puts the caret there and picks its
//    block; a click elsewhere picks the element under the pointer. Typing works as in a word processor (see "typing"
//    below), with the page's toolbar for formatting; what is typed is saved block by block, one save at a time, the
//    page passing each to the server.
//  - reports what the browser saw: script errors and files that failed to load (for Claude's html_check).
//  - reports where the person is (window scroll, scrolled boxes, the page's saved settings), and puts them back
//    when the next version is drawn.
(function () {
  "use strict";
  var S = window.__HPE__ || {};
  var FR = S.frags || [];
  var EL = S.elems || [];
  var root = document.documentElement;
  // the editor page, as the hook at the start of <head> saw it (a document's own global named `parent` cannot hide it)
  var PAGE = window.__HPE_P__ || window.parent;
  // editing is on from the start when the page draws this for the 편집 tab (?mode=edit); the page shows this preview
  // only once it is ready (until then it stays out of sight and out of reach, the previous one still in its place)
  var editMode = /[?&]mode=edit(&|$)/.test(location.search);
  var userActed = false; // the person clicked here: a text the page meant to open for them does not override that
  var selected = null;
  var editing = null; // the open text: {el, base (its content when opened), shown, align, tag}
  var boxes = {}; // scrolled elements: k -> {k, key, l, t}

  // Listening in front of the page's own handlers (the hook at the start of <head> was there first): "w" in the place of
  // the window's capturing listeners, "d" of the document's, which stopPropagation() in a "w" one keeps from running.
  // What is stopped here the page never sees — not even one that catches every click or key on its window.
  var ON = window.__HPE_ON__ || function (at, type, fn) { (at === "w" ? window : document).addEventListener(type, fn, true); };

  function say(kind, data) {
    data = data || {};
    data.hpe = 1;
    data.kind = kind;
    data.v = S.v;
    PAGE.postMessage(data, "*");
  }

  // ── marks ──────────────────────────────────────────────────────────
  var style = document.createElement("style");
  style.setAttribute("data-hpe", "");
  style.textContent =
    "html.hpe-edit [data-hpe-e]{cursor:pointer}" +
    "html.hpe-edit [data-hpe-t],html.hpe-edit [data-hpe-y]{cursor:text}" +
    ".hpe-sel{outline:2px solid #2F9BD6!important;outline-offset:2px}" +
    ".hpe-editing{outline:2px solid #2F9BD6!important;outline-offset:3px;background:rgba(47,155,214,.12)!important;cursor:text!important;min-height:1em}" +
    // (a piece of it is picked: the text it is typed in is framed lightly around it, as PowerPoint draws a group)
    ".hpe-editing.hpe-around{outline:1px dashed #2F9BD6!important;background:rgba(47,155,214,.05)!important}" +
    // the open text takes the pointer and a selection even where the page turned them off (a deck's slides that are
    // pointer-events:none, user-select:none), so the caret can be put and words chosen in it
    ".hpe-editing,.hpe-editing *{pointer-events:auto!important;-webkit-user-select:text!important;user-select:text!important}" +
    // in hand-editing mode the texts and pictures take the pointer even where the page turned it off (a presenting
    // deck's slides are pointer-events:none so that a click anywhere turns the slide): they show the text cursor and
    // the outline, and a click lands on them — and so do the parts of a drawing, where they are painted. Boxes and
    // decorations keep the page's setting, so a decoration laid over a text does not catch the clicks meant for it.
    // (The preview tab leaves the page as it is.)
    "html.hpe-edit [data-hpe-t],html.hpe-edit [data-hpe-t] *,html.hpe-edit [data-hpe-y],html.hpe-edit [data-hpe-y] *," +
    "html.hpe-edit img[data-hpe-e],html.hpe-edit svg [data-hpe-e]{pointer-events:auto!important}" +
    // (a frame or a player would keep the click to itself: it is picked as a whole, see `under`)
    "html.hpe-edit iframe[data-hpe-e],html.hpe-edit video[data-hpe-e],html.hpe-edit audio[data-hpe-e],html.hpe-edit object[data-hpe-e]{pointer-events:none!important}" +
    "html.hpe-hit.hpe-hit.hpe-hit *{pointer-events:auto!important}" +
    // (while the caret is put at the pointer: only the open text is hit, not a text of a slide faded out above it)
    "html.hpe-caret.hpe-edit *{pointer-events:none!important}" +
    "html.hpe-caret.hpe-edit .hpe-editing,html.hpe-caret.hpe-edit .hpe-editing *{pointer-events:auto!important}";
  (document.head || root).appendChild(style);
  if (editMode) root.classList.add("hpe-edit");

  function stampOf(node, attr) {
    while (node && node.nodeType !== 1) node = node.parentNode;
    return node && node.closest ? node.closest("[" + attr + "]") : null;
  }
  function textBlock(node) {
    // the block of text under the pointer: one of this version's text pieces, or a block made here by Enter
    while (node && node.nodeType !== 1) node = node.parentNode;
    return node && node.closest ? node.closest("[data-hpe-t],[data-hpe-y]") : null;
  }
  // ── the smallest piece under the pointer ──
  // A block of text may hold pieces drawn as boxes of their own — a chip, a numbered circle, a card's title on its own
  // line, the cells of a row laid out as a grid. A click picks the innermost such piece, as PowerPoint picks one shape
  // and not the group it is in; the block itself is picked where no piece is (and from the path bar). Formatting inside
  // a line (bold, a coloured word, a link) is part of the text, not a piece.
  function ownBox(el) {
    var d = getComputedStyle(el).display;
    return d !== "inline" && d !== "contents" && d !== "none";
  }
  function pieceAt(node, block) {
    while (node && node.nodeType !== 1) node = node.parentNode;
    for (var a = node; a && a !== block && block.contains(a); a = a.parentElement) {
      if (a.tagName !== "IMG" && (a.hasAttribute("data-hpe-e") || known.has(a)) && ownBox(a) && seen(a)) return a;
    }
    return block;
  }
  // ── the parts of a drawing ──
  // A drawing (<svg>) is picked part by part — a text, a shape, a group — and as a whole where none of its parts is
  // (or from the path bar). Its parts are moved by dragging them; a text in it has no caret of its own, so it is typed
  // in a box laid over it (a double click, or Enter).
  function drawn(el) { return !!(el && el.ownerSVGElement); }
  function svgText(el) { return drawn(el) && /^(text|tspan|textPath)$/.test(el.tagName) && !el.children.length; }
  function pieces(el) {
    // the elements inside a block as the source numbers them (in order; a line break is not numbered)
    return Array.prototype.filter.call(el.getElementsByTagName("*"), function (d) { return d.tagName !== "BR" && d.tagName !== "WBR"; });
  }
  function inner(el) {
    // a block's content as the document has it: without the preview's marks on the elements inside (their numbers,
    // the frame of a picked piece)
    if (!el.querySelector("[data-hpe-e],[data-hpe-t],.hpe-sel")) return el.innerHTML;
    var c = el.cloneNode(true);
    Array.prototype.forEach.call(c.querySelectorAll("[data-hpe-e],[data-hpe-t],.hpe-sel"), function (d) {
      d.removeAttribute("data-hpe-e");
      d.removeAttribute("data-hpe-t");
      if (d.classList.contains("hpe-sel")) {
        d.classList.remove("hpe-sel");
        if (!d.getAttribute("class")) d.removeAttribute("class");
      }
    });
    return c.innerHTML;
  }
  function seen(el) {
    if (el.checkVisibility) return el.checkVisibility({ opacityProperty: true, visibilityProperty: true });
    for (var n = el; n && n.nodeType === 1; n = n.parentNode) {
      var cs = getComputedStyle(n);
      if (cs.display === "none" || cs.visibility === "hidden" || +cs.opacity === 0) return false;
    }
    return true;
  }
  function overText(block, x, y) {
    var r = document.createRange();
    r.selectNodeContents(block);
    var rects = r.getClientRects();
    for (var i = 0; i < rects.length; i++) {
      var q = rects[i];
      if (x >= q.left && x <= q.right && y >= q.top && y <= q.bottom) return true;
    }
    return false;
  }
  // What a press or click in hand-editing mode is on. Texts and pictures take the pointer in this mode (see the marks
  // above), but a click on a bare spot of a page that turned pointer events off lands on <body> or on a box around the
  // text, and a text the page has faded out (opacity 0, a slide not shown) may lie over the one shown. The elements
  // under the pointer are then looked up with pointer events on, among what can be seen and above what the page itself
  // hit: the text whose letters are under the pointer; on a bare spot, failing that, the topmost element there.
  // The same for a pane of glass: an empty, see-through box laid over the page (a deck's "click here to go on" zones, a
  // link stretched over its whole card) does not keep the text or the picture under it from being clicked. And a frame
  // or a player, which would not pass the click on, is found here as well.
  var EMBED = { IFRAME: 1, VIDEO: 1, AUDIO: 1, OBJECT: 1 };
  function lettersAt(el, x, y) {
    // the text written directly in el whose letters are at that place
    for (var c = el.firstChild; c; c = c.nextSibling) {
      if (c.nodeType !== 3 || !c.data.trim()) continue;
      var r = document.createRange();
      r.selectNodeContents(c);
      var rects = r.getClientRects();
      for (var i = 0; i < rects.length; i++) {
        var q = rects[i];
        if (x >= q.left - 2 && x <= q.right + 2 && y >= q.top && y <= q.bottom) return c;
      }
    }
    return null;
  }
  function glass(el, x, y) {
    if (el === document.body || el === root || EMBED[tagOf(el)] || /^(IMG|CANVAS|INPUT|SELECT|TEXTAREA)$/.test(tagOf(el)) || tagOf(el) === "SVG" || drawn(el)) return false;
    var rects = el.getClientRects();
    var inside = Array.prototype.some.call(rects, function (q) { return x >= q.left - 2 && x <= q.right + 2 && y >= q.top - 2 && y <= q.bottom + 2; });
    if (!inside) return rects.length > 0; // (hit by something of it drawn elsewhere: a stretched ::after)
    if (el.textContent.trim() || el.querySelector("img,svg,video,canvas,iframe,input")) return false;
    var cs = getComputedStyle(el);
    if (!/^(absolute|fixed|sticky)$/.test(cs.position)) return false;
    return (
      /^(transparent|rgba\(.*, 0\))$/.test(cs.backgroundColor) && cs.backgroundImage === "none" && cs.boxShadow === "none" &&
      !(parseFloat(cs.borderTopWidth) + parseFloat(cs.borderRightWidth) + parseFloat(cs.borderBottomWidth) + parseFloat(cs.borderLeftWidth)) &&
      /^(none|normal)$/.test(getComputedStyle(el, "::before").content) && /^(none|normal)$/.test(getComputedStyle(el, "::after").content)
    );
  }
  function under(ev) {
    var t = ev.target;
    if (!t || t.nodeType !== 1 || ev.clientX == null || !document.elementsFromPoint) return t;
    // a text (or a drawing's part) that cannot be seen took the click: as if nothing had
    var hidden = (!!textBlock(t) || drawn(t)) && !seen(t);
    var pane = !hidden && glass(t, ev.clientX, ev.clientY);
    if (textBlock(t) && !hidden && !pane) return t;
    if (!hidden && !pane && lettersAt(t, ev.clientX, ev.clientY) && seen(t)) return t;
    var bare = hidden || t === document.body || t === root;
    root.classList.add("hpe-hit");
    var stack = document.elementsFromPoint(ev.clientX, ev.clientY);
    root.classList.remove("hpe-hit");
    var thing = null;
    for (var i = 0; i < stack.length; i++) {
      var el = stack[i];
      if (pane && el === t) continue;
      if ((el === t && !hidden) || el === document.body || el === root) break;
      if (!seen(el)) continue;
      var b = textBlock(el);
      if ((b && overText(b, ev.clientX, ev.clientY)) || lettersAt(el, ev.clientX, ev.clientY)) return el;
      if ((EMBED[tagOf(el)] || (pane && el.tagName === "IMG")) && el.hasAttribute("data-hpe-e")) return el;
      if (bare && !thing && (b || stampOf(el, "data-hpe-e"))) thing = el;
    }
    var got = thing || t;
    return got.tagName === "svg" ? lineNear(got, ev.clientX, ev.clientY) || got : got;
  }
  function lineNear(svg, x, y) {
    // a bare spot of a drawing: a line (or a shape's thin edge) a few pixels away is what was meant, as PowerPoint
    // picks a line clicked just beside it
    root.classList.add("hpe-hit");
    try {
      for (var d = 2; d <= 5; d += 3) {
        for (var a = 0; a < 8; a++) {
          var list = document.elementsFromPoint(x + d * Math.cos(a * Math.PI / 4), y + d * Math.sin(a * Math.PI / 4));
          for (var i = 0; i < list.length && list[i] !== svg; i++) {
            if (svg.contains(list[i]) && list[i].hasAttribute("data-hpe-e") && seen(list[i])) return list[i];
          }
        }
      }
    } finally {
      root.classList.remove("hpe-hit");
    }
    return null;
  }

  // ── numbers: which element a marker means in the server's version now ──
  // Markers are numbered as in the version this frame was drawn from. Typing is saved without drawing again (the
  // screen already shows it), and a save may add elements (Enter) or remove some: every save answers where the
  // block is now and how far the numbers after it moved, so picks are told in the server's current numbering.
  var shifts = []; // {from, by}, in order
  var numV = S.v; // the server's version these numbers are told in (this preview's, or the one its last save made)
  var known = new Map(); // element -> {k, key, v}: blocks saved since this version was drawn (and what is in and around them)
  function curK(stampK) {
    var k = stampK;
    shifts.forEach(function (s) { if (k >= s.from) k += s.by; });
    return k;
  }
  function ident(el) {
    var kn = known.get(el);
    if (kn) return { k: kn.k, key: kn.key };
    var mark = el.getAttribute("data-hpe-e");
    if (mark == null) return null;
    return { k: curK(+mark), key: (EL[+mark] || {}).key };
  }
  function renumber(d) {
    if (!d || !d.shift) return;
    shifts.push({ from: d.shift_from, by: d.shift });
    known.forEach(function (v) { if (v.k >= d.shift_from) v.k += d.shift; });
  }
  function byK(k, key) {
    var found = null;
    if (!shifts.length && !known.size) found = document.querySelector('[data-hpe-e="' + k + '"]');
    else {
      known.forEach(function (v, node) { if (!found && v.k === k && node.isConnected) found = node; });
      var all = document.querySelectorAll("[data-hpe-e],[data-hpe-y]");
      for (var i = 0; i < all.length && !found; i++) {
        var id = ident(all[i]);
        if (id && id.k === k) found = all[i];
      }
    }
    if (key && (!found || (ident(found) || {}).key !== key)) {
      // the document changed in other hands (Claude, undo): the element is still found by its fingerprint if it is there once
      var same = [];
      EL.forEach(function (e, m) { if (e.key === key) same.push(m); });
      found = same.length === 1 ? document.querySelector('[data-hpe-e="' + same[0] + '"]') : null;
    }
    return found;
  }

  function describe(el) {
    var id = ident(el) || {};
    var text = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
    if (!text && el.tagName === "IMG") text = el.getAttribute("alt") || "그림";
    // the way up to <body>, for the path bar under the preview: each step that can be picked has its number
    var path = [];
    for (var a = el; a && a.nodeType === 1 && a !== root; a = a.parentElement) {
      var cls = (a.getAttribute("class") || "").split(/\s+/).filter(function (c) { return c && c.indexOf("hpe-") !== 0; })[0] || "";
      var aid = a.hasAttribute("data-hpe-e") || known.has(a) ? ident(a) : null;
      path.unshift({ k: aid ? aid.k : null, tag: a.tagName.toLowerCase(), cls: cls });
      if (a.tagName === "BODY") break;
    }
    // what the properties panel shows: the element's own inline style and attributes (as the source has them)
    var st = el.style;
    var hex = function (c) {
      var m = /^rgba?\((\d+),\s*(\d+),\s*(\d+)/.exec(c || "");
      return m ? "#" + [m[1], m[2], m[3]].map(function (n) { return ("0" + (+n).toString(16)).slice(-2); }).join("") : c || "";
    };
    var around = el.tagName === "IMG" && el.parentElement && el.parentElement.tagName === "A" ? el.parentElement : null;
    var props = {
      "text-align": st.textAlign || "", color: hex(st.color), "background-color": hex(st.backgroundColor),
      "line-height": st.lineHeight || "", "margin-top": st.marginTop || "", "margin-bottom": st.marginBottom || "",
      width: st.width || "", height: st.height || "", "vertical-align": st.verticalAlign || "",
      fill: drawn(el) ? hex(st.fill) : "", stroke: drawn(el) ? hex(st.stroke) : "",
      // (the colours it is drawn in now: shown in the colour fields where it has none of its own)
      "fill-now": drawn(el) ? hex(getComputedStyle(el).fill) : "", "stroke-now": drawn(el) ? hex(getComputedStyle(el).stroke) : "",
      alt: el.getAttribute("alt") || "", href: el.tagName === "A" ? el.getAttribute("href") || "" : "",
      link: around ? around.getAttribute("href") || "" : "",
    };
    var cell = el.closest ? el.closest("td,th") : null; // in a table cell: the table's rows and columns can be changed
    return { k: id.k, key: id.key, v: numV, tag: el.tagName.toLowerCase(), text: text.slice(0, 80), img: el.tagName === "IMG", svg: drawn(el), path: path.slice(-8), props: props, cell: !!cell };
  }

  function select(el, quiet, byPage) {
    if (nudge && nudge.el !== el) flushNudge();
    if (svgEd && svgEd.el !== el) endSvgText(true);
    if (selected) {
      selected.classList.remove("hpe-sel");
      if (selected.getAttribute("class") === "") selected.removeAttribute("class");
    }
    selected = el;
    if (el) el.classList.add("hpe-sel");
    if (el && el === hoverEl) hoverAt(null);
    around();
    uiKick();
    if (quiet) return;
    if (el && !byPage && svgText(el)) say("hint", { text: "그림 속 글: 끌어서 옮기고, 두 번 누르거나 Enter 로 고칩니다." });
    // told once the saves before it are answered, so its number is the server's (byPage: the page asked for it)
    whenIdle(function () { if (selected === el) say("select", { el: el ? describe(el) : null, byPage: !!byPage }); });
  }

  function around() {
    if (editing) editing.el.classList.toggle("hpe-around", !!(selected && selected !== editing.el && editing.el.contains(selected)));
  }
  function adoptAround(el, list, v) {
    // the elements around a saved block, innermost first: their source holds the block, so their fingerprints changed
    // with it (a drawing whose text was typed in can be moved right after). Matched by tag, as far as they agree.
    list = Array.isArray(list) ? list : [];
    var i = 0;
    for (var a = el.parentElement; a && a !== document.body && a !== root && i < list.length; a = a.parentElement) {
      if (!a.hasAttribute("data-hpe-e") && !known.has(a)) continue;
      if (!list[i] || list[i].tag !== a.tagName.toLowerCase()) break;
      known.set(a, { k: list[i].k, key: list[i].key, v: v });
      i++;
    }
  }
  function adopt(el, list, v) {
    // the elements inside a saved block, numbered as in the version the save made (the server lists them in order):
    // matched with the ones shown here, so each piece can still be picked. If they do not match (the server wrote the
    // typing otherwise), its pieces are not picked one by one until the preview is drawn again.
    var all = pieces(el);
    list = Array.isArray(list) ? list : [];
    var ok = all.length === list.length && all.every(function (d, i) { return list[i] && list[i].tag === d.tagName.toLowerCase(); });
    all.forEach(function (d, i) {
      if (ok) known.set(d, { k: list[i].k, key: list[i].key, v: v });
      else {
        known.delete(d);
        d.removeAttribute("data-hpe-e");
      }
    });
  }

  // ── saving: one at a time, in order; the page sends each to the server and gives the answer back ──
  var queue = [];
  var inflight = null;
  var seq = 0;
  var idleWaiters = [];
  var lastDirty = false;
  var lastHold = false;
  // A typing session: from the first key, Enter or Backspace in an open text until the text closes (moving to another
  // text by a click or Tab keeps it going). While it lasts the page does not redraw for a version made elsewhere —
  // the caret would close under the person's hands; it is drawn when the text closes.
  var session = false;
  var waiting = false; // the page has a version made elsewhere that is not drawn yet (it says so)
  var pendingReopen = null; // a text to open in that version once it is drawn (the person moved to it)
  // a newer version is being drawn in this one's place, or a text is being looked for in it: a text clicked now opens
  // there (a click here asks for it again — the last click wins)
  var closing = false;
  var aheadMark = null; // where text handed over by the page goes (letters from the start of the open text)
  var pressing = false; // a mouse button is down here: a version made elsewhere waits until it is up (the click lands here)
  function busy() {
    return !!(inflight || queue.length);
  }
  function whenIdle(fn) {
    if (busy()) idleWaiters.push(fn);
    else fn();
  }
  function tellDirty() {
    // unsaved = typed and not saved yet, or a save on its way: leaving the page asks first. hold = unsaved, or a
    // typing session is going on: a version made elsewhere waits. A text that is only open (clicked, nothing typed)
    // is neither: a new version is drawn at once (the caret closes), and leaving does not ask.
    var on = !!(editing && changed(editing)) || busy() || !!(svgEd && svgEd.box.value !== svgEd.was);
    var hold = on || !!(editing && session) || !!pendingReopen || pressing || !!nudge || !!dragging || !!svgEd;
    if (on !== lastDirty || hold !== lastHold) {
      lastDirty = on;
      lastHold = hold;
      say("dirty", { on: on, hold: hold });
    }
  }
  function settle() {
    tellDirty();
    if (!busy()) {
      var w = idleWaiters;
      idleWaiters = [];
      w.forEach(function (fn) { fn(); });
    }
  }
  function save(job) {
    queue.push(job);
    tellDirty();
    pump();
  }
  function pump() {
    while (!inflight && queue.length) {
      var job = queue.shift();
      var body = job.body(); // built when it goes out: the numbers and content as they are then
      if (!body) continue;
      inflight = { id: ++seq, job: job };
      say("write", { id: inflight.id, op: job.op, body: body });
      return;
    }
    if (!inflight) settle();
  }
  function answered(m) {
    if (!inflight || m.id !== inflight.id) return;
    var job = inflight.job;
    inflight = null;
    if (!m.ok) return broken(m.error, job.text ? job.text() : "");
    if (m.d && typeof m.d.v === "number") numV = m.d.v;
    try {
      job.done(m.d || {});
    } catch (e) {
      return broken("저장한 뒤 화면을 맞추지 못했습니다 — 다시 그립니다.");
    }
    pump();
  }
  function broken(error, lost) {
    // a save was refused: the screen no longer matches the server. Close the text; the page draws the server's version.
    queue = [];
    var open = editing ? editing.el.textContent.trim() : "";
    if (open && (!lost || lost.indexOf(open) < 0)) lost = lost ? lost + "\n" + open : open;
    if (editing) {
      editing.el.removeAttribute("contenteditable");
      editing.el.classList.remove("hpe-editing");
      editing = null;
      say("editing", { on: false });
    }
    lastDirty = false;
    lastHold = false;
    session = false;
    pendingReopen = null;
    say("broken", { error: error || "저장하지 못했습니다.", lost: (lost || "").slice(0, 2000) });
    var w = idleWaiters;
    idleWaiters = [];
    w.forEach(function (fn) { fn(); });
  }

  // ── typing, as in a word processor ─────────────────────────────────
  // A click in a text puts the caret there. Enter splits the block at once (the save goes out behind) and typing goes
  // on in the new block; in a table cell, a link or a span Enter is a line break. Shift+Enter a line break, Esc
  // takes back what was typed in this block, Tab / Shift+Tab the next / previous text. Ctrl+Z inside a text is the
  // browser's own undo; when it has nothing left, it undoes the last version (right after Enter: the split).
  var SPLIT = ["p", "li", "div", "blockquote", "dd", "dt", "figcaption", "h1", "h2", "h3", "h4", "h5", "h6"];
  var RETAG = ["p", "h1", "h2", "h3", "h4", "h5", "h6"];
  var lastRange = null;
  function blank(el) {
    return !el.textContent.replace(/\u200b/g, "").trim() && !el.querySelector("img,br,hr");
  }
  function caretAt(x, y, where) {
    var el = editing.el;
    var range = null;
    if (x != null) {
      root.classList.add("hpe-caret");
      if (document.caretRangeFromPoint) range = document.caretRangeFromPoint(x, y);
      else if (document.caretPositionFromPoint) {
        var p = document.caretPositionFromPoint(x, y);
        if (p) {
          range = document.createRange();
          range.setStart(p.offsetNode, p.offset);
        }
      }
      root.classList.remove("hpe-caret");
    }
    if (!range || !el.contains(range.startContainer)) {
      range = document.createRange();
      range.selectNodeContents(el);
      range.collapse(where === "start");
    } else range.collapse(true);
    var sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    lastRange = range.cloneRange();
  }
  function asSource(el) {
    // a text piece of this version shows what scripts made of it: put the source as written in its place — its
    // elements numbered as the preview copy had them (the source's elements in order), so a piece of it can still be
    // picked while it is typed in
    if (known.has(el) || el.hasAttribute("data-hpe-y")) return;
    el.innerHTML = FR[+el.getAttribute("data-hpe-t")];
    var k0 = el.getAttribute("data-hpe-e");
    var all = pieces(el);
    if (k0 == null || !all.every(function (d, i) { return (EL[+k0 + 1 + i] || {}).tag === d.tagName.toLowerCase(); })) return;
    all.forEach(function (d, i) { d.setAttribute("data-hpe-e", String(+k0 + 1 + i)); });
  }
  function refind(block, piece) {
    // (opening or closing a text puts other elements in its place: the piece picked in it is the one with its number)
    if (!piece || piece === block || piece.isConnected) return piece;
    var n = piece.getAttribute("data-hpe-e");
    return (n ? block.querySelector('[data-hpe-e="' + n + '"]') : null) || block;
  }
  function putBack(e) {
    // the block as it was shown before it was opened (what was typed taken back, or a script's text put back): its
    // pieces keep their numbers, and a piece picked in it stays picked
    var el = e.el;
    var was = selected && selected !== el && el.contains(selected) ? ident(selected) : null;
    el.innerHTML = e.shown;
    var all = pieces(el);
    if (e.ids && e.ids.length === all.length) all.forEach(function (d, i) { if (e.ids[i]) known.set(d, e.ids[i]); });
    Array.prototype.forEach.call(el.querySelectorAll(".hpe-sel"), function (d) { d.classList.remove("hpe-sel"); });
    if (!was) return;
    var again = all.filter(function (d) { var id = ident(d); return id && id.k === was.k; })[0];
    if (again) {
      selected = again;
      again.classList.add("hpe-sel");
      uiKick();
    } else select(el);
  }
  function typeIn(text) {
    // what was typed on the page's box, typed here: a new line is Enter (a new paragraph, or a line break in a cell)
    var parts = text.slice(0, 2000).split("\n");
    parts.forEach(function (part, i) {
      if (part) document.execCommand("insertText", false, part);
      if (i < parts.length - 1 && editing) splitText();
    });
  }
  function caretChars(el) {
    // the caret as a count of letters from the start of el (null when the caret is not in el)
    var sel = getSelection();
    if (!sel.rangeCount || !el.contains(sel.getRangeAt(0).startContainer)) return null;
    var r = document.createRange();
    r.selectNodeContents(el);
    r.setEnd(sel.getRangeAt(0).startContainer, sel.getRangeAt(0).startOffset);
    return r.toString().length;
  }
  function caretTo(el, chars) {
    var walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    var node, left = chars, last = null;
    while ((node = walk.nextNode())) {
      last = node;
      if (left <= node.data.length) break;
      left -= node.data.length;
    }
    var r = document.createRange();
    if (node) r.setStart(node, left);
    else if (last) r.setStart(last, last.data.length);
    else r.setStart(el, el.childNodes.length);
    r.collapse(true);
    var sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
  }
  function openText(el, x, y, where, asIs, noFocus) {
    var kn = known.get(el);
    var made = el.hasAttribute("data-hpe-y");
    var n = el.getAttribute("data-hpe-t");
    if (!kn && !made && !(n != null && +n in FR)) return false;
    var shown = el.innerHTML;
    var ids = pieces(el).map(function (d) { return known.get(d) || null; });
    if (!asIs) asSource(el);
    if (blank(el)) el.innerHTML = "<br>"; // an empty block needs a line for the caret (not written: see clean_fragment)
    editing = { el: el, base: inner(el), shown: shown, ids: ids, align: undefined, tag: null };
    el.classList.add("hpe-editing");
    around();
    el.contentEditable = "true";
    if (!noFocus) el.focus({ preventScroll: true });
    caretAt(x, y, where);
    aheadMark = caretChars(el); // (text the page still holds for the person goes here, in front of what is typed next)
    say("editing", { on: true, fonts: S.fonts || [], focused: !noFocus }); // (focused: opened by the person's own click)
    tellState();
    return true;
  }
  function changed(e) {
    return inner(e.el) !== e.base || e.align !== undefined || !!e.tag;
  }
  function saveBlock(el, align, tag) {
    save({
      op: "block",
      text: function () { return el.textContent.trim(); },
      body: function () {
        var id = ident(el);
        if (!id) return null;
        var b = { k: id.k, key: id.key, new: inner(el) };
        if (align !== undefined) b.align = align;
        if (tag) b.tag = tag;
        return b;
      },
      done: function (d) {
        renumber(d.block);
        if (d.block) {
          known.set(el, { k: d.block.k, key: d.block.key, v: d.v });
          adopt(el, d.block.inner, d.v);
          adoptAround(el, d.block.outer, d.v);
        }
      },
    });
  }
  // ── text that is no block of its own ───────────────────────────────
  // Loose text stands beside other things in its box (a title with an icon in it, an item with a list under it): what
  // stands between two of them is typed in as one run (htmldoc.runs). Made text was put on the screen by the page's
  // scripts: the server looks for where it is written in the source (scripted.py), and only its letters are typed.
  // Either is put in an element of ours while it is open, and taken out of it again when it closes.
  var RUNS = {}; // element marker (-1: the body) -> its runs, in order
  (S.runs || []).forEach(function (r, n) { (RUNS[r.h] = RUNS[r.h] || []).push({ n: n, src: r.src }); });
  var INLINE = {};
  (S.inline || []).forEach(function (t) { INLINE[t.toUpperCase()] = 1; });
  var asking = null; // the made text the server is looking for
  var askSeq = 0;
  function plain(text) { return text.replace(/[\s\u00a0\u200b]+/g, " ").trim(); }
  function textOf(source) {
    var t = document.createElement("template");
    t.innerHTML = source;
    return plain(t.content.textContent);
  }
  function inlineOnly(el) {
    return !!INLINE[tagOf(el)] && !drawn(el) && !el.hasAttribute("data-hpe") && Array.prototype.every.call(el.children, inlineOnly);
  }
  function runsIn(host) {
    // the loose text of a box as the screen has it, run by run, counted as in the source
    var out = [], cur = [];
    function end() {
      if (cur.some(function (n) { return n.nodeType === 3 && n.data.trim(); })) out.push(cur);
      cur = [];
    }
    Array.prototype.forEach.call(host.childNodes, function (n) {
      if (n.nodeType === 3 || (n.nodeType === 1 && inlineOnly(n))) cur.push(n);
      else end();
    });
    end();
    return out;
  }
  function runOf(node) {
    // the run a text on the screen belongs to: {host, nodes, run}; null when the source has none like it there
    for (var h = node.parentElement; h; h = h.parentElement) {
      var list = RUNS[h === document.body ? -1 : h.getAttribute("data-hpe-e")];
      if (list) {
        var here = runsIn(h), i = -1;
        here.forEach(function (nodes, j) { if (nodes.some(function (n) { return n.contains(node); })) i = j; });
        if (i < 0) return null;
        var shown = plain(here[i].map(function (n) { return n.textContent; }).join(""));
        var same = list.filter(function (r) { return textOf(r.src) === shown; });
        var run = here.length === list.length && same.indexOf(list[i]) >= 0 ? list[i] : same.length === 1 ? same[0] : null;
        return run ? { host: h, nodes: here[i], run: run } : null;
      }
      if (!INLINE[tagOf(h)]) return null;
    }
    return null;
  }
  function altered(block, letters) {
    // are the letters clicked in this text a script's, not the source's own (a number counted up, a title filled in)?
    if (known.has(block) || !block.hasAttribute("data-hpe-t") || (editing && editing.el === block)) return false;
    var own = textOf(FR[+block.getAttribute("data-hpe-t")] || "");
    return plain(block.textContent) !== own && own.indexOf(plain(letters.data)) < 0;
  }
  function openLoose(at, x, y) {
    var w = document.createElement("hpe-run");
    w.style.cssText = "all:unset";
    var first = at.nodes[0], last = at.nodes[at.nodes.length - 1];
    var lead = first.nodeType === 3 ? /^\s*/.exec(first.data)[0] : "", trail = last.nodeType === 3 ? /\s*$/.exec(last.data)[0] : "";
    var box = first.parentNode;
    var blanks = [document.createTextNode(lead), document.createTextNode(trail)];
    box.insertBefore(blanks[0], first);
    box.insertBefore(w, first);
    box.insertBefore(blanks[1], first);
    at.nodes.forEach(function (n) { box.removeChild(n); });
    if (at.made) w.textContent = plain(first.data);
    else w.innerHTML = at.run.src;
    at.blanks = blanks;
    editing = { el: w, base: w.innerHTML, shown: "", ids: [], align: undefined, tag: null, loose: at };
    w.classList.add("hpe-editing");
    w.contentEditable = at.made ? "plaintext-only" : "true";
    w.focus({ preventScroll: true });
    caretAt(x, y);
    aheadMark = null;
    say("editing", { on: true, fonts: S.fonts || [], focused: true, loose: true });
    if (at.made) say("hint", { text: "스크립트가 만든 글: 글자만 고칩니다. Enter 로 저장, Esc 로 취소" });
    tellState();
  }
  function closeLoose(e, keep) {
    var at = e.loose, w = e.el, html = inner(w), text = plain(w.textContent);
    if (keep && at.made && !text) {
      say("hint", { text: "빈 글은 쓰지 않았습니다 — 지우려면 Claude 에게 시키세요." });
      keep = false;
    }
    if (w.isConnected) {
      if (keep && !at.made) {
        if (blank(w)) w.parentNode.removeChild(w);
        else unwrap(w);
      } else {
        if (keep) at.nodes[0].data = at.blanks[0].data + text + at.blanks[1].data; // (until the new version is drawn)
        at.nodes.forEach(function (n) { w.parentNode.insertBefore(n, w); });
        at.blanks.concat(w).forEach(function (n) { if (n.parentNode) n.parentNode.removeChild(n); });
      }
    }
    if (!keep) return;
    if (at.made) save({
      op: "made",
      text: function () { return text; },
      body: function () { return Object.assign({ new: text }, at.made); },
      done: function () {},
    });
    else save({
      op: "run",
      text: function () { return text; },
      body: function () { return { n: at.run.n, old: at.run.src, new: html }; },
      done: function (d) {
        at.run.src = d.src;
        if (!d.src) Object.keys(RUNS).forEach(function (h) { RUNS[h] = RUNS[h].filter(function (r) { return r !== at.run; }); });
        renumber(d.block);
        if (!d.block || d.block.k < 0) return;
        known.set(at.host, { k: d.block.k, key: d.block.key, v: d.v });
        adopt(at.host, d.block.inner, d.v);
        adoptAround(at.host, d.block.outer, d.v);
      },
    });
  }
  function askMade(node, x, y, otherwise) {
    // (otherwise: what to do when it is not found)
    var near = [], host = stampOf(node, "data-hpe-e"), id = host ? ident(host) : null;
    ["previousNode", "nextNode"].forEach(function (way) {
      var walk = document.createTreeWalker(document.body || root, NodeFilter.SHOW_TEXT);
      walk.currentNode = node;
      for (var n, i = 0; i < 4 && (n = walk[way]()); ) {
        if (!n.data.trim() || /^(SCRIPT|STYLE|TEMPLATE|NOSCRIPT)$/.test(tagOf(n.parentElement))) continue;
        near.push(plain(n.data).slice(0, 200));
        i++;
      }
    });
    asking = { id: ++askSeq, node: node, x: x, y: y, otherwise: otherwise, made: { text: plain(node.data), near: near, k: id ? id.k : null, key: id ? id.key : "" } };
    say("made", { id: asking.id, what: asking.made, quiet: !!otherwise });
  }
  function madeFound(m) {
    var a = asking;
    if (!a || a.id !== m.id) return;
    asking = null;
    if (!editMode || editing || !a.node.isConnected) return;
    if (m.ok && !waiting && !closing) openLoose({ host: stampOf(a.node, "data-hpe-e"), nodes: [a.node], made: a.made }, a.x, a.y);
    else if (!m.ok && a.otherwise) a.otherwise();
  }

  function closeText(save_, keepGoing) {
    if (!editing) return;
    var e = editing;
    editing = null;
    lastRange = null;
    if (e.loose) {
      closeLoose(e, save_ && changed(e));
      if (!keepGoing) textClosed();
      return;
    }
    e.el.removeAttribute("contenteditable");
    e.el.classList.remove("hpe-editing", "hpe-around");
    if (save_ && changed(e)) saveBlock(e.el, e.align, e.tag);
    else if (!save_ && changed(e)) {
      putBack(e);
      if (e.align !== undefined || e.tag) say("redraw", {}); // what the toolbar changed on the block: drawn again
    } else if (e.el.innerHTML !== e.shown && !known.has(e.el) && !e.el.hasAttribute("data-hpe-y")) putBack(e);
    if (!keepGoing) textClosed();
  }
  function textClosed() {
    session = false;
    say("editing", { on: false });
    settle();
  }
  function lineBreak() {
    document.execCommand("insertLineBreak") || document.execCommand("insertHTML", false, "<br>");
  }
  function splitText() {
    session = true;
    var e = editing;
    var X = e.el;
    var tag = X.tagName.toLowerCase();
    if (SPLIT.indexOf(tag) < 0) return lineBreak(); // a table cell, a link, a span: a line break
    var sel = getSelection();
    if (!sel.rangeCount || !X.contains(sel.getRangeAt(0).startContainer)) return;
    // in a piece drawn as a box of its own (a chip, a card's title): a new line in that piece, not a new block
    if (pieceAt(sel.getRangeAt(0).startContainer, X) !== X) return lineBreak();
    var r = sel.getRangeAt(0);
    if (!r.collapsed) r.deleteContents();
    var rest = document.createRange();
    rest.setStart(r.startContainer, r.startOffset);
    rest.setEnd(X, X.childNodes.length);
    var tail = rest.extractContents();
    var probe = document.createElement("div");
    probe.appendChild(tail.cloneNode(true));
    var asP = /^h[1-6]$/.test(tag) && blank(probe); // at the end of a heading the new block is a paragraph
    var Y = document.createElement(asP ? "p" : tag);
    if (!asP) {
      for (var i = 0; i < X.attributes.length; i++) {
        var a = X.attributes[i];
        if (a.name === "id" || a.name === "contenteditable" || a.name.indexOf("data-hpe") === 0) continue;
        Y.setAttribute(a.name, a.value);
      }
      Y.classList.remove("hpe-editing", "hpe-sel", "hpe-around");
      if (Y.getAttribute("class") === "") Y.removeAttribute("class");
    }
    Y.setAttribute("data-hpe-y", "");
    Y.appendChild(tail);
    if (blank(Y)) Y.innerHTML = "<br>";
    if (blank(X)) X.innerHTML = "<br>";
    X.parentNode.insertBefore(Y, X.nextSibling);
    var align = e.align, retagTo = e.tag;
    editing = null;
    X.removeAttribute("contenteditable");
    X.classList.remove("hpe-editing", "hpe-around");
    if (align !== undefined || retagTo) saveBlock(X, align, retagTo); // the toolbar's changes on X go first
    save({
      op: "split",
      text: function () { return (X.textContent.trim() + "\n" + Y.textContent.trim()).trim(); },
      body: function () {
        var id = ident(X);
        if (!id) return null;
        return { k: id.k, key: id.key, head: inner(X), tail: inner(Y), as_p: asP };
      },
      done: function (d) {
        renumber(d.tail);
        if (d.head) {
          known.set(X, { k: d.head.k, key: d.head.key, v: d.v });
          adopt(X, d.head.inner, d.v);
          adoptAround(X, d.head.outer, d.v);
        }
        if (d.tail) {
          known.set(Y, { k: d.tail.k, key: d.tail.key, v: d.v });
          adopt(Y, d.tail.inner, d.v);
        }
      },
    });
    openText(Y, null, null, "start");
    if (selected === X) select(Y);
  }
  function textSibling(el, step) {
    // the text block right before / after el in the same box, with only blanks between (what Backspace / Delete join)
    var n = step < 0 ? el.previousSibling : el.nextSibling;
    while (n && n.nodeType === 3 && !n.data.trim()) n = step < 0 ? n.previousSibling : n.nextSibling;
    if (!n || n.nodeType !== 1) return null;
    if (!n.matches("[data-hpe-t],[data-hpe-y]") || SPLIT.indexOf(n.tagName.toLowerCase()) < 0) return null;
    return SPLIT.indexOf(el.tagName.toLowerCase()) >= 0 ? n : null;
  }
  function atEdge(el, start) {
    var sel = getSelection();
    if (!sel.rangeCount || !sel.isCollapsed) return false;
    var r = sel.getRangeAt(0);
    var probe = document.createRange();
    probe.selectNodeContents(el);
    if (start) probe.setEnd(r.startContainer, r.startOffset);
    else probe.setStart(r.startContainer, r.startOffset);
    var box = document.createElement("div");
    box.appendChild(probe.cloneContents());
    return !box.textContent.replace(/\u200b/g, "").trim() && !box.querySelector("img");
  }
  function joinText(X, Y) {
    // Y's content goes to the end of X and Y goes (one save); the caret stands at the seam, in X
    session = true;
    var e = editing;
    if (e.align !== undefined || e.tag) return; // toolbar changes on this block: save them first (leave the block)
    editing = null;
    e.el.removeAttribute("contenteditable");
    e.el.classList.remove("hpe-editing", "hpe-around");
    asSource(X);
    asSource(Y);
    if (blank(X)) X.innerHTML = "";
    var seam = document.createTextNode("");
    X.appendChild(seam);
    if (!blank(Y)) while (Y.firstChild) X.appendChild(Y.firstChild);
    Y.parentNode.removeChild(Y);
    if (blank(X)) X.innerHTML = "<br>";
    save({
      op: "join",
      text: function () { return X.textContent.trim(); },
      body: function () {
        var id = ident(Y);
        if (!id) return null;
        return { k: id.k, key: id.key, merged: inner(X) };
      },
      done: function (d) {
        renumber(d.block);
        known.delete(Y);
        if (d.block) {
          known.set(X, { k: d.block.k, key: d.block.key, v: d.v });
          adopt(X, d.block.inner, d.v);
          adoptAround(X, d.block.outer, d.v);
        }
      },
    });
    openText(X, null, null, "end", true);
    if (seam.parentNode) {
      var r = document.createRange();
      r.setStart(seam, 0);
      var sel = getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
      lastRange = r.cloneRange();
    }
    if (selected === Y || selected === e.el) select(X);
  }
  function reopenLater(el, at, pick) {
    // a version made elsewhere is waiting: what was typed is saved, the version is drawn, and this text opens in it
    // (where the person clicked) — so it is typed into as it is now, not as it was. The text is named by its number in
    // a version the server has (the one this preview was drawn from, or the one this page's save of it made): the
    // server finds where it went in the newest version, or says it is gone. Keys typed meanwhile are caught by the page.
    // (pick: not a text — a picture, a box — picked there, nothing opened)
    pendingReopen = el;
    closing = true; // until this preview is replaced (or the page says no new version is coming)
    userActed = true;
    if (editing) {
      closeText(true, true);
      say("editing", { on: false }); // (the page then knows no text is open here: nothing to carry over)
    }
    session = false;
    say("reopen-start", { pick: !!pick });
    tellWhereNow();
    select(el, true);
    whenIdle(function () {
      var kn = known.get(el);
      var mark = el.getAttribute("data-hpe-e");
      var id = kn
        ? { k: kn.k, key: kn.key, v: kn.v }
        : mark != null ? { k: +mark, key: (EL[+mark] || {}).key, v: S.v } : null;
      // (ofV: the version that number and fingerprint belong to — every message's own v is this preview's version)
      say("reopen", { k: id ? id.k : null, key: id ? id.key : null, ofV: id ? id.v : null, at: at, pick: !!pick });
      pendingReopen = null;
      tellDirty();
    });
  }
  function moveText(step) {
    var all = Array.prototype.filter.call(document.querySelectorAll("[data-hpe-t],[data-hpe-y]"), function (el) {
      return el.getClientRects().length > 0;
    });
    var here = editing.loose ? all.filter(function (el) { return editing.el.compareDocumentPosition(el) & (step > 0 ? 4 : 2); }) : null;
    var next = here ? here[step > 0 ? 0 : here.length - 1] : all[all.indexOf(editing.el) + step];
    if (!next) return;
    if (waiting) return reopenLater(next, { where: step > 0 ? "start" : "end" });
    closeText(true, true);
    if (openText(next, null, null, step > 0 ? "start" : "end")) select(next);
    else {
      say("editing", { on: false });
      settle();
    }
  }

  // ── the toolbar (on the page around the preview) works on the open text ──
  var MARK = "hpe-mark";
  function unwrap(node) {
    while (node.firstChild) node.parentNode.insertBefore(node.firstChild, node);
    node.parentNode.removeChild(node);
  }
  function marked(name, value) {
    // size and typeface: the browser marks the selection with <font>, which gets a relative size or one of the
    // document's own typefaces as its style ('' takes it off the selection). Nothing is moved in the page — moving
    // nodes would drop the selection, and the next button would have nothing to work on; the server writes every
    // <font> as a <span style> (clean_fragment).
    document.execCommand("styleWithCSS", false, false);
    document.execCommand(name, false, name === "fontSize" ? "7" : MARK);
    var prop = name === "fontSize" ? "fontSize" : "fontFamily";
    var sel = name === "fontSize" ? 'font[size="7"]' : 'font[face="' + MARK + '"]';
    Array.prototype.slice.call(editing.el.querySelectorAll(sel)).forEach(function (f) {
      Array.prototype.slice.call(f.querySelectorAll("span,font")).forEach(function (s) {
        s.style[prop] = ""; // (an empty style: the server leaves out a span with nothing left to say)
      });
      f.removeAttribute(name === "fontSize" ? "size" : "face");
      if (value) f.style[prop] = name === "fontName" ? '"' + value.replace(/["\\]/g, "") + '"' : value;
    });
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
      say("hint", { text: "이미 굵게 보이는 글입니다(제목 같은 서식) — 더 굵게 할 수 없습니다." });
      return;
    }
    document.execCommand("styleWithCSS", false, false);
    document.execCommand("bold");
  }
  function retag(tag) {
    var e = editing;
    var old = e.el;
    var cur = old.tagName.toLowerCase();
    if (cur === tag || RETAG.indexOf(tag) < 0) return;
    if (RETAG.indexOf(cur) < 0) {
      say("hint", { text: "이 덩어리(<" + cur + ">)는 문단 형식을 바꿀 수 없습니다 — 본문과 제목끼리만 바꿉니다." });
      return;
    }
    var nu = document.createElement(tag);
    for (var i = 0; i < old.attributes.length; i++) nu.setAttribute(old.attributes[i].name, old.attributes[i].value);
    while (old.firstChild) nu.appendChild(old.firstChild);
    old.parentNode.replaceChild(nu, old);
    if (known.has(old)) {
      known.set(nu, known.get(old));
      known.delete(old);
    }
    if (selected === old) selected = nu;
    e.el = nu;
    e.tag = tag;
    nu.focus({ preventScroll: true });
  }
  function cmd(name, value) {
    if (!editing) return;
    if (name === "save") return closeText(true);
    if (name === "cancel") return closeText(false);
    if (editing.loose && (editing.loose.made || name === "align" || name === "block")) {
      say("hint", { text: editing.loose.made ? "스크립트가 만든 글에는 글자만 쓸 수 있습니다." : "한 상자에 다른 것과 함께 든 글입니다 — 정렬은 그 상자를 골라 '속성'에서 바꿉니다." });
      return;
    }
    var el = editing.el;
    // the selection to work on: the one in the text now (kept while the toolbar had the focus), else the last one seen
    var sel = getSelection();
    var range = sel.rangeCount && el.contains(sel.getRangeAt(0).commonAncestorContainer) ? sel.getRangeAt(0).cloneRange() : lastRange;
    el.focus({ preventScroll: true });
    if (range) {
      sel.removeAllRanges();
      sel.addRange(range);
    }
    if (name === "bold") bold();
    else if (name === "italic" || name === "underline" || name === "strikeThrough") {
      document.execCommand("styleWithCSS", false, false);
      document.execCommand(name);
    } else if (name === "foreColor") {
      document.execCommand("styleWithCSS", false, false);
      document.execCommand("foreColor", false, value);
    } else if (name === "backColor") {
      document.execCommand("styleWithCSS", false, true);
      document.execCommand("hiliteColor", false, value) || document.execCommand("backColor", false, value);
      document.execCommand("styleWithCSS", false, false);
    } else if (name === "fontSize" || name === "fontName") marked(name, value);
    else if (name === "link") {
      if (sel.isCollapsed) document.execCommand("insertHTML", false, '<a href="' + value.replace(/"/g, "&quot;") + '">' + value.replace(/[<&]/g, "") + "</a>");
      else document.execCommand("createLink", false, value);
    } else if (name === "unlink") {
      var at = sel.anchorNode && (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentNode);
      var link = at && at.closest ? at.closest("a") : null;
      if (sel.isCollapsed && link && el.contains(link)) unwrap(link);
      else document.execCommand("unlink");
    } else if (name === "removeFormat") document.execCommand("removeFormat");
    else if (name === "align") {
      el.style.textAlign = value || "";
      if (!el.getAttribute("style")) el.removeAttribute("style");
      editing.align = value || "";
    } else if (name === "block") retag(value);
    if (editing && getSelection().rangeCount) lastRange = getSelection().getRangeAt(0).cloneRange();
    settle();
    tellState();
  }
  var stateTimer = null;
  function tellState() {
    // for the toolbar: what the caret is in
    if (stateTimer) return;
    stateTimer = requestAnimationFrame(function () {
      stateTimer = null;
      if (!editing) return;
      var el = editing.el;
      var q = function (c) {
        try { return document.queryCommandState(c); } catch (e) { return false; }
      };
      var sel = getSelection();
      var at = sel.anchorNode && (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentNode);
      var link = at && at.closest ? at.closest("a") : null;
      var align = el.style.textAlign || getComputedStyle(el).textAlign;
      say("caret", {
        tag: el.tagName.toLowerCase(),
        align: align === "start" ? "left" : align === "end" ? "right" : align,
        bold: q("bold"), italic: q("italic"), underline: q("underline"), strike: q("strikeThrough"),
        link: !!(link && el.contains(link)),
        retag: RETAG.indexOf(el.tagName.toLowerCase()) >= 0,
        chars: caretChars(el), // (where the caret is: a text carried over to a newer version opens there again)
      });
    });
  }
  document.addEventListener("selectionchange", function () {
    if (!editing) return;
    var sel = getSelection();
    if (sel.rangeCount && editing.el.contains(sel.getRangeAt(0).commonAncestorContainer)) lastRange = sel.getRangeAt(0).cloneRange();
    tellState();
  });
  ON("d", "input", function (ev) {
    if (editing && editing.el.contains(ev.target)) {
      session = true;
      tellDirty();
    }
  });
  // what the page does on these is not for the text being typed in (a page that forbids selecting, dragging, copying)
  ["keypress", "keyup", "beforeinput", "input", "copy", "cut", "selectstart", "dragstart"].forEach(function (type) {
    ON("d", type, function (ev) {
      if (!editing || !editing.el.contains(ev.target)) return;
      ev.stopPropagation();
      if (type === "keyup" && ev.key === " " && editing.el.closest("button,summary")) ev.preventDefault(); // (it would press it)
    });
  });

  // ── what a click would pick, framed under the pointer ──
  // One dashed frame on the piece a click picks (the text's piece, the block, a box, a picture) — not on every box the
  // pointer is in, which framed the whole group around it. Drawn outside <body>, like the handles: nothing is put on
  // the document's own elements.
  var hoverBox = null, hoverEl = null;
  function hoverAt(el) {
    if (!el || el === selected || !editMode || dragging || jumping || !el.isConnected || !seen(el)) {
      hoverEl = null;
      if (hoverBox) hoverBox.style.display = "none";
      return;
    }
    if (!hoverBox) {
      hoverBox = document.createElement("hpe-hover");
      hoverBox.setAttribute("data-hpe", "");
      hoverBox.style.cssText = "all:initial;position:fixed;display:none;box-sizing:border-box;border:1px dashed #7cc4ea;z-index:2147483646";
      hoverBox.style.setProperty("pointer-events", "none", "important");
      root.appendChild(hoverBox);
    }
    var r = el.getBoundingClientRect();
    hoverEl = el;
    hoverBox.style.display = "block";
    hoverBox.style.left = r.left - 2 + "px";
    hoverBox.style.top = r.top - 2 + "px";
    hoverBox.style.width = r.width + 4 + "px";
    hoverBox.style.height = r.height + 4 + "px";
  }
  addEventListener(
    "mouseover",
    function (ev) {
      var t = ev.target;
      if (editMode && t && t.nodeType === 1 && !uiPart(t) && glass(t, ev.clientX, ev.clientY)) t = under(ev);
      if (!t || t.nodeType !== 1 || uiPart(t) || t === document.body || t === root) return hoverAt(null);
      var block = t.tagName === "IMG" ? null : textBlock(t);
      hoverAt(block ? pieceAt(t, block) : stampOf(t, "data-hpe-e"));
    },
    true
  );
  addEventListener("mouseout", function (ev) { if (!ev.relatedTarget) hoverAt(null); }, true);
  ["scroll", "wheel"].forEach(function (type) {
    addEventListener(type, function () { if (hoverEl) hoverAt(null); }, { capture: true, passive: true });
  });
  ON("w", "keydown", function () { if (hoverEl) hoverAt(null); });

  // ── pointer and keys, in hand-editing mode only ────────────────────
  // While a version made elsewhere waits, or while this preview is being replaced, the press itself moves on, not the
  // click that ends it: the release may come on the new preview (or nowhere), and keys typed right after the press go
  // to the page, which keeps them for the text being opened. Any press holds a version made elsewhere back until the
  // button is up, so the click that ends it lands in the preview it started in.
  var pressActed = false; // this press was acted on: the click that ends it is not
  var pressTimer = null;
  function pressDone() {
    clearTimeout(pressTimer);
    if (!pressing) return;
    pressing = false;
    setTimeout(tellDirty, 0); // (after the click is handled)
  }
  ON(
    "w",
    "mousedown",
    function (ev) {
      pressActed = false;
      if (!editMode || ev.button !== 0) return;
      pressing = true;
      clearTimeout(pressTimer);
      pressTimer = setTimeout(pressDone, 1500); // (a release this preview never hears)
      tellDirty();
      if (!(waiting || closing) || uiPart(ev.target)) return;
      var t = under(ev);
      if (editing && editing.el.contains(t) && t.tagName !== "IMG") return; // moving the caret in the open text
      var block = t.tagName === "IMG" ? null : textBlock(t);
      var el = block ? pieceAt(t, block) : closing ? stampOf(t, "data-hpe-e") : null; // (a picture while a version waits: picked on click)
      if (!el) return;
      ev.preventDefault();
      ev.stopPropagation();
      pressActed = true;
      say("clicked", {}); // at once: an action pressed before this stops rather than hit what is pressed now
      var r = (block || el).getBoundingClientRect(); // (the place is in the text: a piece of it opens its text)
      reopenLater(el, { dx: ev.clientX - r.left, dy: ev.clientY - r.top }, !block);
    }
  );
  ON("w", "mouseup", pressDone);
  addEventListener("blur", pressDone);
  function onClick(ev) {
      if (!editMode || synthetic || uiPart(ev.target)) return;
      if (pressActed) {
        pressActed = false; // (acted on when pressed)
        ev.preventDefault();
        ev.stopPropagation();
        return;
      }
      var t = under(ev);
      if (editing && editing.el.contains(t) && t.tagName !== "IMG") {
        // moving the caret in the open text — and the piece of it under the pointer is picked. The browser has
        // placed the caret at the press; the click itself goes no further (a deck turning its slide on any click)
        ev.stopPropagation();
        var at = pieceAt(t, editing.el);
        if (at === editing.el && editing.loose) at = editing.loose.host; // (its box: the text itself is no element)
        if (at !== selected) select(at);
        return;
      }
      userActed = true;
      asking = null;
      say("clicked", {}); // at once: an action pressed before this click stops rather than hit what is clicked now
      ev.preventDefault();
      ev.stopPropagation();
      var block = t.tagName === "IMG" ? null : textBlock(t);
      var piece = block ? pieceAt(t, block) : null; // the smallest piece there with a box of its own, or the block
      if (block && (waiting || closing) && !(editing && editing.el === block)) {
        var r = block.getBoundingClientRect();
        reopenLater(piece, { dx: ev.clientX - r.left, dy: ev.clientY - r.top });
        return;
      }
      var x = ev.clientX, y = ev.clientY;
      var letters = lettersAt(t, x, y);
      if (block && letters && altered(block, letters)) {
        // the page's scripts write this text: looked for where they have it from, else typed in as the source has it
        if (editing) closeText(true);
        select(piece);
        askMade(letters, x, y, function () {
          if (openText(block, x, y)) say("hint", { text: "문서의 스크립트가 이 글을 바꿔 보여 줍니다 — 원본의 글을 열었습니다. 고쳐도 화면에는 다르게 보일 수 있습니다." });
        });
        return;
      }
      if (block) {
        if (editing && editing.el !== block) closeText(true, true);
        if (!editing && !openText(block, x, y)) {
          say("editing", { on: false });
          settle();
        }
        select(refind(block, piece)); // typed in its block, the piece picked
        return;
      }
      if (letters && !waiting && !closing && !drawn(t)) {
        if (editing) closeText(true, true);
        var loose = letters.isConnected ? runOf(letters) : null;
        if (loose) {
          openLoose(loose, x, y);
          select(loose.host === document.body ? null : loose.host);
          return;
        }
        textClosed();
        // (the box it is in is not what was clicked: often the whole deck, filled by a script — the page names the text)
        select(letters.isConnected ? null : stampOf(t, "data-hpe-e"));
        if (letters.isConnected) askMade(letters, x, y, null);
        return;
      }
      if (editing) closeText(true);
      select(stampOf(t, "data-hpe-e"));
      if (tagOf(t) === "IFRAME") say("hint", { text: "다른 문서를 보여 주는 틀(iframe)입니다 — zip 안의 파일이면 화면 위의 파일 고르기에서 열어 고치고, 아니면 Claude 에게 시키세요." });
      else if (tagOf(t) === "CANVAS") say("hint", { text: "스크립트가 그린 그림(canvas)입니다 — 속의 글과 모양은 Claude 에게 시켜 고칩니다." });
      else if (t.shadowRoot && t.shadowRoot.textContent.trim()) say("hint", { text: "부품(shadow DOM) 안의 글은 화면에서 고칠 수 없습니다 — Claude 에게 시키거나 HTML 탭에서 고치세요." });
  }
  ON("d", "click", onClick);
  // right-click: the menu (속성 · 위로 · 아래로 · …) for the element under the pointer — in a text, its block (or a link)
  ON(
    "d",
    "contextmenu",
    function (ev) {
      if (!editMode || uiPart(ev.target)) return;
      ev.preventDefault();
      ev.stopPropagation();
      var t = under(ev);
      var block = t.tagName === "IMG" ? null : textBlock(t);
      var link = t.closest ? t.closest("a") : null;
      var el = t.tagName === "IMG" ? t : link && block && block.contains(link) && link.hasAttribute("data-hpe-e") ? link : block ? pieceAt(t, block) : stampOf(t, "data-hpe-e");
      if (!el) return;
      if (editing) closeText(true);
      select(block ? refind(block, el) : el);
      var x = ev.clientX, y = ev.clientY;
      whenIdle(function () { say("menu", { x: x, y: y }); });
    }
  );
  ON(
    "d",
    "dblclick",
    function (ev) {
      if (uiPart(ev.target)) return;
      var pic = editMode ? under(ev) : null;
      if (pic && pic.tagName === "IMG") {
        // a picture: its properties (size, alt text, link), as in Namo
        ev.preventDefault();
        ev.stopPropagation();
        if (editing) closeText(true);
        select(pic);
        whenIdle(function () { say("props", {}); });
        return;
      }
      if (!editMode) return;
      ev.stopPropagation(); // (the page's own handlers stay quiet)
      if (editing && editing.el.contains(ev.target)) return; // in a text: the browser selects a word
      ev.preventDefault();
      var part = pic ? stampOf(pic, "data-hpe-e") : null;
      if (part && svgText(part)) {
        if (part !== selected) select(part);
        editSvgText(part); // a drawing's text: typed in a box over it
      }
    }
  );
  ["mousedown", "mouseup", "pointerdown", "pointerup", "touchstart", "submit"].forEach(function (type) {
    ON(
      "d",
      type,
      function (ev) {
        if (!editMode || uiPart(ev.target)) return;
        // the page's own handlers (slide changes on a press...) stay quiet while editing by hand — in a text that is
        // open as well: the browser still places the caret and selects (that is not a handler's doing)
        ev.stopPropagation();
        if (type === "submit") ev.preventDefault();
      }
    );
  });
  function ownField(t) {
    // a field of the document itself that has the keyboard (reached with Tab): what is typed there is the field's
    return !!t && t.nodeType === 1 && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable);
  }
  function undoKey(ev) {
    if (!(ev.ctrlKey || ev.metaKey) || ev.altKey) return null;
    var k = (ev.key || "").toLowerCase();
    if (k === "z") return ev.shiftKey ? "redo" : "undo";
    if (k === "y") return "redo";
    return null;
  }
  ON(
    "d",
    "keydown",
    function (ev) {
      if (synthetic) return; // (a key this frame sends to the page to turn a slide)
      if (svgEd) {
        if (ev.target !== svgEd.box) return;
        ev.stopPropagation(); // typing must not drive the page
        var held = ev.isComposing || ev.keyCode === 229;
        if (ev.key === "Enter" && !held) {
          ev.preventDefault();
          endSvgText(true);
        } else if (ev.key === "Escape") {
          ev.preventDefault();
          endSvgText(false);
        }
        return;
      }
      if (editing) {
        ev.stopPropagation(); // typing must not drive the page (arrow keys changing slides...)
        var composing = ev.isComposing || ev.keyCode === 229;
        var u = undoKey(ev);
        if (u) {
          if (inner(editing.el) === editing.base && editing.align === undefined && !editing.tag) {
            ev.preventDefault(); // nothing typed here to take back: the document's own undo (after Enter: the split)
            say("key", { name: u }); // (before the text closes: closing may draw a waiting version)
            closeText(false);
          }
          return;
        }
        if (ev.key === "Escape") {
          ev.preventDefault();
          closeText(false);
        } else if (ev.key === " " && !composing && editing.el.closest("button,summary")) {
          ev.preventDefault(); // (a button takes the space bar for a press)
          document.execCommand("insertText", false, " ");
        } else if (ev.key === "Enter" && !composing) {
          ev.preventDefault();
          if (editing.loose && editing.loose.made) closeText(true); // (only letters go there)
          else if (ev.shiftKey) lineBreak();
          else splitText();
        } else if (ev.key === "Tab" && !composing) {
          ev.preventDefault();
          moveText(ev.shiftKey ? -1 : 1);
        } else if ((ev.key === "Backspace" || ev.key === "Delete") && !composing && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
          var back = ev.key === "Backspace";
          var other = atEdge(editing.el, back) ? textSibling(editing.el, back ? -1 : 1) : null;
          if (other && editing.align === undefined && !editing.tag) {
            ev.preventDefault();
            if (back) joinText(other, editing.el);
            else joinText(editing.el, other);
          }
        }
        return;
      }
      if (!editMode) return;
      if ((pendingReopen || closing) && ev.key && ev.key.length === 1 && !ev.ctrlKey && !ev.metaKey && !ev.altKey && !ev.isComposing) {
        // a key that reached this preview just after a press here, before the page took the keyboard: the page keeps
        // it, in front of what it gets itself, for the text being opened
        ev.preventDefault();
        ev.stopPropagation();
        say("ahead", { text: ev.key });
        return;
      }
      if ((ev.key === "Enter" || ev.key === "F2") && selected && svgText(selected) && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
        ev.preventDefault();
        ev.stopPropagation();
        editSvgText(selected);
        return;
      }
      var arrow = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[ev.key];
      if (arrow && selected && movable(selected) && seen(selected) && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
        // a picked element moves (Shift: by 10) — as in PowerPoint; with nothing picked the page's keys turn slides
        ev.preventDefault();
        ev.stopPropagation();
        var by = ev.shiftKey ? 10 : 1;
        nudgeBy(arrow[0] * by, arrow[1] * by);
        return;
      }
      if (selected && (ev.key === "Backspace" || ev.key === "Enter" || ev.key === " ") && !ownField(ev.target)) {
        // with an element picked nothing is being typed: the other keys a deck turns on (Backspace back, Enter and
        // Space on) stay here, so reaching for one does not take the slide away from under what is picked
        ev.preventDefault();
        ev.stopPropagation();
        return;
      }
      var u2 = undoKey(ev);
      if (u2) {
        ev.preventDefault();
        ev.stopPropagation();
        say("key", { name: u2 });
      } else if (ev.key === "Escape") {
        ev.stopPropagation(); // (many decks open an overview of all slides on it, over what is being edited)
        if (selected) select(null);
      } else if (ev.key && ev.key.length === 1 && ev.key !== " " && !ev.ctrlKey && !ev.metaKey && !ev.altKey && !ownField(ev.target)) {
        ev.stopPropagation(); // letters typed with no text open: not a deck's shortcuts (b: black screen, f: full screen …)
      }
    }
  );
  ON(
    "d",
    "paste",
    function (ev) {
      if (!editing) return;
      ev.stopPropagation();
      ev.preventDefault(); // plain text only: what a browser pastes as HTML is not the source's markup
      var text = (ev.clipboardData || window.clipboardData).getData("text/plain");
      document.execCommand("insertText", false, text);
    }
  );
  document.addEventListener(
    "focusout",
    function (ev) {
      if (!editing || ev.target !== editing.el) return;
      // focus that leaves the preview for the page around it (its toolbar, the chat) keeps the text open: the page
      // asks for a save before it does anything with the document. Focus moving elsewhere in the preview saves.
      setTimeout(function () {
        if (editing && document.hasFocus() && !editing.el.contains(document.activeElement)) closeText(true);
      }, 0);
    },
    true
  );

  // ── where the person is ────────────────────────────────────────────
  var told = null;
  function where() {
    var n = (S.units || []).length ? currentUnit() : 0;
    return {
      scroll: { x: scrollX, y: scrollY, boxes: Object.keys(boxes).map(function (k) { return boxes[k]; }) },
      storage: window.__HPE_STORE__ ? window.__HPE_STORE__() : null,
      unit: n,
      shown: n ? shownIn(n) : 0,
    };
  }
  var lastWhere = "";
  function tellWhereNow() {
    clearTimeout(told);
    var w = where();
    var text = JSON.stringify(w);
    if (text === lastWhere) return;
    lastWhere = text;
    say("where", w);
  }
  function tellWhere() {
    if (jumping) return;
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
      watchUnit();
    },
    true
  );
  // Put the person back where they were. A deck may lay itself out again after load (fonts arriving, a zoom re-fit)
  // and may scroll smoothly, which cancels a scroll started too early: so the place is set without animation, and
  // set again a few times while the page settles, until the person moves on their own.
  var moved = false;
  addEventListener("wheel", function () { moved = true; }, { capture: true, passive: true });
  ["touchstart", "pointerdown", "keydown"].forEach(function (type) {
    ON("w", type, function () { if (!synthetic) moved = true; });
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

  // ── slides: which one is shown, turning them, and the same one again after a redraw ──
  // The slides are the outline's units. A deck that lays them out one after another is scrolled; a deck that shows
  // one at a time (its own script toggles a class) is turned the way a person turns it, with the key it answers to:
  // the first of → PageDown ↓ Space (← PageUp ↑ back) that changes what is shown. "What is shown" is the slide
  // most in view and how many of its parts can be seen (a slide that reveals its parts one press at a time).
  var synthetic = false; // a key this frame sends to the page itself (not the person's)
  var jumping = false; // going back to the slide shown before a redraw (out of sight)
  var NAV = { next: ["ArrowRight", "PageDown", "ArrowDown", " "], prev: ["ArrowLeft", "PageUp", "ArrowUp"] };
  var CODE = {
    ArrowRight: ["ArrowRight", 39], ArrowLeft: ["ArrowLeft", 37], ArrowDown: ["ArrowDown", 40], ArrowUp: ["ArrowUp", 38],
    PageDown: ["PageDown", 34], PageUp: ["PageUp", 33], " ": ["Space", 32],
  };
  var navKey = { next: null, prev: null }; // the key this page turns with, once found
  // In 편집 (and while going back to a slide out of sight) a page's view transitions — a zoom from one slide to the
  // next — are skipped: the slide changes at once, as in PowerPoint's editing view. While one runs, the whole page
  // takes the clicks and nothing on it can be picked (a deck's zoom may last two seconds).
  // In 미리보기 a transition started by a key this frame sent is watched: whether its update itself changed what is
  // shown is measured around the update, so a step drawn inside a transition counts and what the page animates
  // meanwhile does not (see press).
  var transitionStep = null; // {done, changed} of a transition started by this frame's own key
  if (document.startViewTransition) {
    var viewTransition = document.startViewTransition;
    document.startViewTransition = function (update) {
      if (!editMode && !jumping && synthetic) {
        var mark = (transitionStep = { done: false, changed: false });
        var run = typeof update === "function" ? update : update && update.update;
        var measured = function () {
          var a = JSON.stringify(state());
          return Promise.resolve(run && run.apply(this, arguments)).then(
            function (r) {
              mark.changed = JSON.stringify(state()) !== a;
              mark.done = true;
              return r;
            },
            function (e) {
              mark.done = true;
              throw e;
            }
          );
        };
        return viewTransition.call(document, typeof update === "function" ? measured : Object.assign({}, update, { update: measured }));
      }
      if (!editMode && !jumping) return viewTransition.apply(document, arguments);
      var done = Promise.resolve().then(function () {
        if (typeof update === "function") return update();
        if (update && typeof update.update === "function") return update.update();
      });
      return { finished: done, ready: done, updateCallbackDone: done, skipTransition: function () {} };
    };
  }
  function unitEl(n) {
    var k = (S.units || [])[n - 1];
    return k == null ? null : document.querySelector('[data-hpe-e="' + k + '"]');
  }
  function opacityOf(el) {
    var o = 1;
    for (var n = el; n && n.nodeType === 1 && o > 0; n = n.parentNode) o *= +getComputedStyle(n).opacity;
    return o;
  }
  function currentUnit() {
    var best = 0, score = 0;
    for (var i = 1; i <= (S.units || []).length; i++) {
      var el = unitEl(i);
      if (!el || (el.checkVisibility && !el.checkVisibility({ visibilityProperty: true }))) continue;
      var r = el.getBoundingClientRect();
      var w = Math.min(r.right, innerWidth) - Math.max(r.left, 0), h = Math.min(r.bottom, innerHeight) - Math.max(r.top, 0);
      if (w <= 0 || h <= 0) continue;
      var s = w * h * opacityOf(el);
      if (s > score + 1) { score = s; best = i; }
    }
    return best;
  }
  function shownIn(n) {
    var el = unitEl(n);
    if (!el) return 0;
    var all = el.querySelectorAll("*"), c = 0;
    for (var i = 0; i < all.length; i++) if (seen(all[i])) c++;
    return c;
  }
  function state() {
    // (a step of a slide may only change classes, a highlight: that is a change too)
    var n = currentUnit();
    var el = n ? unitEl(n) : null, h = 0;
    if (el) {
      // (the slide's own class and style too: a step may only change those — a zoom into one of its parts)
      var all = [el].concat(Array.prototype.slice.call(el.querySelectorAll("[class]")));
      for (var i = 0; i < all.length; i++) {
        var c = (all[i].getAttribute("class") || "") + (i ? "" : "|" + (all[i].getAttribute("style") || ""));
        for (var j = 0; j < c.length; j++) h = (h * 31 + c.charCodeAt(j)) | 0;
      }
    }
    return { n: n, shown: n ? shownIn(n) : 0, look: h };
  }
  function finishTransitions() {
    // (a slide fading in is taken as shown: what is shown is known at once)
    if (!document.getAnimations || !window.CSSTransition) return;
    document.getAnimations().forEach(function (a) {
      if (a instanceof CSSTransition) try { a.finish(); } catch (e) { /* (not finishable) */ }
    });
  }
  function sendKey(key) {
    var c = CODE[key];
    var t = document.activeElement && document.activeElement !== root ? document.activeElement : document.body || root;
    synthetic = true;
    try {
      ["keydown", "keyup"].forEach(function (type) {
        var ev = new KeyboardEvent(type, { key: key, code: c[0], bubbles: true, cancelable: true });
        try {
          Object.defineProperty(ev, "keyCode", { get: function () { return c[1]; } });
          Object.defineProperty(ev, "which", { get: function () { return c[1]; } });
        } catch (e) { /* (an older page reads keyCode) */ }
        t.dispatchEvent(ev);
      });
    } finally {
      synthetic = false;
    }
  }
  function afterPaint(fn) {
    var done = false;
    var go = function () {
      if (done) return;
      done = true;
      finishTransitions();
      fn();
    };
    requestAnimationFrame(function () { requestAnimationFrame(go); });
    setTimeout(go, 150);
  }
  // one press of the key the page turns with; then(changed)
  function sendClick(dir) {
    // (a deck that turns only on a click: one of this frame's own, where a person would click — the right side to go
    // on, the left edge to go back — and never on a link, a button or a control)
    var x = dir === "next" ? innerWidth * 0.75 : innerWidth * 0.04, y = innerHeight / 2;
    var shown = ui && ui.style.display !== "none";
    if (shown) ui.style.display = "none"; // (the page's element there, not the frame of handles over a picked one)
    var t = document.elementFromPoint(x, y);
    if (shown) ui.style.display = "block";
    if (!t || t === root || meant(t)) t = document.body || root;
    synthetic = true;
    try {
      t.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, view: window, clientX: x, clientY: y, button: 0 }));
    } finally {
      synthetic = false;
    }
  }
  // did the deck move the way asked? (a key or a click that turned it the other way does not count)
  function wentWay(dir, a, b) {
    if (b.n !== a.n) return dir === "next" ? b.n > a.n : b.n < a.n;
    // a step inside the slide counts whichever way what is shown changes: a deck's step on may hide parts (a zoom
    // into one of them) as well as reveal them
    return b.shown !== a.shown || b.look !== a.look;
  }
  // One press that turns the deck the way asked. Keys first; to go on, a deck that answers no key gets a click of
  // this frame's own (such a deck turns forward on any click, so a click is never used to go back). then(changed)
  function press(dir, then) {
    var keys = navKey[dir] ? [navKey[dir]] : dir === "next" ? NAV.next.concat(["click"]) : NAV.prev;
    var i = 0;
    (function tryKey() {
      if (i >= keys.length) return then(false);
      var key = keys[i++];
      var before = state();
      transitionStep = null;
      if (key === "click") sendClick(dir);
      else sendKey(key);
      finishTransitions();
      if (wentWay(dir, before, state())) {
        navKey[dir] = key;
        return then(true);
      }
      var watched = transitionStep;
      // Again once the microtasks the key queued have run (a page that draws its step in a promise, a framework's
      // update, the editor's own stand-in for a view transition): nothing the page animates by itself (a timer, a
      // frame callback) can run before that, so a change then is still the key's
      var hop = Promise.resolve();
      for (var h = 0; h < 4; h++) hop = hop.then(function () {});
      hop.then(function () {
        finishTransitions();
        if (wentWay(dir, before, state())) {
          navKey[dir] = key;
          return then(true);
        }
        later(0);
      });
      // A moment later (a page that turns after a frame or a timer): another slide counts; a step inside the slide only
      // when a transition the key started changed what is shown in its own update — what the page animates by itself
      // changes meanwhile and must not pass for a step
      function later(waited) {
        afterPaint(function () {
          var now = state();
          if (now.n !== before.n ? wentWay(dir, before, now) : !!(watched && watched.done && watched.changed)) {
            navKey[dir] = key;
            return then(true);
          }
          if (watched && !watched.done && waited < 8) return later(waited + 1); // (the transition is still on its way)
          tryKey();
        });
      }
    })();
  }
  var lastUnit = -1;
  function tellUnit() {
    var n = currentUnit();
    if (n !== lastUnit) {
      var first = lastUnit === -1; // (the first word after a redraw: the pick there is the one asked for)
      lastUnit = n;
      say("unit", { n: n, of: (S.units || []).length });
      // a picked element that went out of sight with its slide is let go (as PowerPoint does on another slide)
      if (!first && selected && !jumping && !seen(selected)) {
        flushNudge();
        select(null);
      }
    }
  }
  var watchQueued = false;
  function watchUnit() {
    if (watchQueued || jumping || !(S.units || []).length) return;
    watchQueued = true;
    requestAnimationFrame(function () {
      watchQueued = false;
      if (jumping) return;
      tellUnit();
      tellWhere();
    });
  }
  function turnSlide(dir) {
    var total = (S.units || []).length;
    var from = currentUnit();
    var to = from + (dir > 0 ? 1 : -1);
    if (!total || !from || to < 1 || to > total) return tellUnit();
    if (editing) closeText(true);
    flushNudge();
    var el = unitEl(to);
    if (el && seen(el)) {
      // the slides lie one after another: the next one is scrolled to
      el.scrollIntoView({ block: "start", inline: "start", behavior: "instant" });
      return afterPaint(watchUnit);
    }
    var tries = 0;
    (function again() {
      press(dir > 0 ? "next" : "prev", function (changed) {
        // (a press inside a slide that shows its parts one at a time: again, until the slide is another)
        if (changed && currentUnit() === from && tries++ < 60) return again();
        if (!changed && dir < 0) {
          // a deck that cannot be turned back (it only goes on, by a click): drawn again and walked on to the slide
          // before, out of sight. What is picked is let go first: it is on the slide being left (as when a slide
          // goes out of sight), and the new preview would pick it again
          flushNudge();
          if (selected) select(null);
          say("goto", { n: to });
          return;
        }
        if (!changed && el) el.scrollIntoView({ block: "start", inline: "start", behavior: "instant" });
        afterPaint(watchUnit);
      });
    })();
  }
  // after a redraw (out of sight, before it is shown): the slide shown before, with as many of its parts shown
  function jumpBack(then) {
    var want = +S.unit || 0, total = (S.units || []).length;
    var target = want ? unitEl(want) : null;
    if (!want || want > total || !target || seen(target)) return then(); // (laid out: its scroll is put back)
    jumping = true;
    var until = Date.now() + 2200, guard = 0;
    var done = function () {
      jumping = false;
      then();
    };
    (function step() {
      if (Date.now() > until || guard++ > 400) return done();
      var cur = currentUnit();
      if (!cur) return done();
      if (cur !== want) return press(cur < want ? "next" : "prev", function (ch) { if (ch) step(); else done(); });
      if (S.shown && shownIn(want) < S.shown) {
        return press("next", function (ch) {
          if (!ch) return done();
          if (currentUnit() !== want) return press("prev", function () { done(); }); // (one too far: its last step)
          step();
        });
      }
      done();
    })();
  }

  // In 미리보기 a deck (a document with slides) is turned with the editor's arrows, not by a click anywhere. A click
  // (or a right-click) that is not on something meant to be clicked is stopped on its way in, at the window, so no
  // handler of the page sees it, wherever it listens (the window, the document, the body's onclick). Meant to be
  // clicked: a link, a button, a form control, an element with an onclick or a role of its own, or one that sets a
  // pointer cursor itself (not inherited). The slides and the body/html around them do not count: a deck often puts
  // a handler or a pointer on them to turn on any click. In 편집 the page's handlers never see a click (above).
  var ACTIVE = "a[href],button,input,select,textarea,label,summary,details,video,audio,[onclick],[role=button],[role=link],[contenteditable]";
  function unitOf(el) {
    var k = el.getAttribute("data-hpe-e");
    return k != null && (S.units || []).indexOf(+k) >= 0;
  }
  function meant(t) {
    for (var a = t; a && a.nodeType === 1 && a !== document.body && a !== root; a = a.parentElement) {
      if (unitOf(a)) return false; // (up to the slide: what is set on it or above is the deck's own)
      if (a.matches(ACTIVE)) return true;
      var cur = getComputedStyle(a).cursor;
      if (cur === "pointer" && (!a.parentElement || getComputedStyle(a.parentElement).cursor !== "pointer")) return true;
    }
    return false;
  }
  ["click", "contextmenu", "auxclick"].forEach(function (type) {
    ON(
      "w",
      type,
      function (ev) {
        if (editMode || synthetic || (S.units || []).length < 2 || uiPart(ev.target)) return;
        var t = ev.target;
        if (t && t.nodeType === 1 && meant(t)) return;
        ev.stopPropagation(); // (on the way in: no handler of the page's own hears it)
      }
    );
  });

  // ── moving and sizing the picked element, as in PowerPoint ─────────
  // A frame of handles around the picked element, in this preview only (not part of the document). Its edges move
  // the element, its eight handles size it; a picture, or a box with nothing in it, moves by its body as well. The
  // arrow keys move it by 1 px (Shift: 10). What is done is written as the element's own declarations, in the
  // document's CSS pixels (a zoomed deck's scale is measured): translate, an offset from where the element lies (so
  // nothing around it moves); width; height (min-height for a box with text in it: it keeps room for more words).
  var MEDIA = { IMG: 1, VIDEO: 1, SVG: 1, CANVAS: 1, IFRAME: 1, PICTURE: 1, OBJECT: 1, EMBED: 1 };
  var HANDLES = ["nw", "n", "ne", "e", "se", "s", "sw", "w"];
  var CURSOR = {
    nw: "nwse-resize", se: "nwse-resize", ne: "nesw-resize", sw: "nesw-resize",
    n: "ns-resize", s: "ns-resize", e: "ew-resize", w: "ew-resize",
  };
  var ui = null, parts = {}, dragging = null, nudge = null, sent = null, uiRaf = 0, dragMoved = false;
  function tagOf(el) { return (el.tagName || "").toUpperCase(); }
  function uiPart(node) {
    if (!node || node.nodeType !== 1) return false;
    return !!((ui && (node === ui || ui.contains(node))) || (svgEd && node === svgEd.box));
  }
  function movable(el) {
    if (!el || el === document.body || el === root || !el.isConnected) return false;
    return !unitOf(el); // a slide itself stays where it is
  }
  function hasText(el) { return !!textBlock(el) || !!el.querySelector("[data-hpe-t],[data-hpe-y]"); }
  function uiMake() {
    ui = document.createElement("hpe-ui");
    ui.setAttribute("data-hpe", "");
    ui.style.cssText = "all:initial;position:fixed;left:0;top:0;width:0;height:0;display:none;z-index:2147483647;pointer-events:none";
    var part = function (name, css) {
      var p = document.createElement("hpe-part");
      p.setAttribute("data-part", name);
      p.style.cssText = "all:initial;position:fixed;display:block;box-sizing:border-box;pointer-events:auto;" + css;
      ui.appendChild(p);
      parts[name] = p;
    };
    part("body", "cursor:move");
    ["top", "right", "bottom", "left"].forEach(function (n) { part(n, "cursor:move"); });
    HANDLES.forEach(function (h) {
      part(h, "width:9px;height:9px;background:#fff;border:1.5px solid #2F9BD6;border-radius:2px;cursor:" + CURSOR[h]);
    });
    ["pointerdown", "pointermove", "pointerup", "pointercancel", "mousedown", "mouseup", "click", "dblclick", "contextmenu"].forEach(
      function (type) { ui.addEventListener(type, uiEvent); }
    );
    root.appendChild(ui);
  }
  function pos(p, x, y, w, h) {
    p.style.display = "block";
    p.style.left = x + "px";
    p.style.top = y + "px";
    if (w != null) p.style.width = Math.max(0, w) + "px";
    if (h != null) p.style.height = Math.max(0, h) + "px";
  }
  function uiKick() {
    if (!uiRaf) uiRaf = requestAnimationFrame(uiDraw);
  }
  function uiDraw() {
    uiRaf = 0;
    var el = dragging ? dragging.el : selected;
    var show = editMode && !jumping && movable(el) && seen(el);
    if (!show) {
      if (ui) ui.style.display = "none";
      return;
    }
    if (!ui) uiMake();
    ui.style.display = "block";
    var r = el.getBoundingClientRect();
    var B = 9; // the edges that move it, just outside the element
    pos(parts.top, r.left - B, r.top - B, r.width + 2 * B, B);
    pos(parts.bottom, r.left - B, r.bottom, r.width + 2 * B, B);
    pos(parts.left, r.left - B, r.top, B, r.height);
    pos(parts.right, r.right, r.top, B, r.height);
    // (moved by its body too: a picture, or an empty box — never a text: a click in it puts the caret there)
    // (a drawing's parts too: a text in it is typed in a box over it, not at a caret)
    if (MEDIA[tagOf(el)] || drawn(el) || (!el.children.length && !hasText(el) && !el.textContent.trim())) pos(parts.body, r.left, r.top, r.width, r.height);
    else parts.body.style.display = "none";
    // the handles lie just outside the element, so a click inside it (a caret before the first letter) is its own
    var small = r.width < 30 || r.height < 30;
    var H = 9, cx = r.left + r.width / 2 - H / 2, cy = r.top + r.height / 2 - H / 2;
    var at = {
      nw: [r.left - H, r.top - H], n: [cx, r.top - H], ne: [r.right, r.top - H], e: [r.right, cy],
      se: [r.right, r.bottom], s: [cx, r.bottom], sw: [r.left - H, r.bottom], w: [r.left - H, cy],
    };
    // (of a drawing's parts only its boxes take a size: a text, a line, a shape drawn by a path or a group do not)
    var sized = !drawn(el) || /^(rect|image|foreignObject|svg)$/.test(el.tagName);
    HANDLES.forEach(function (h) {
      if (!sized || (small && h.length === 1)) parts[h].style.display = "none";
      else pos(parts[h], at[h][0], at[h][1]);
    });
    uiRaf = requestAnimationFrame(uiDraw); // (it follows the element while it is picked: scrolling, a re-fit)
  }
  // the element's offset now: its own translate, else what the document's CSS gives it
  function shiftOf(el) {
    var v = el.style.getPropertyValue("translate") || getComputedStyle(el).translate || "none";
    if (v === "none") return { x: "0px", y: "0px" };
    var p = v.trim().split(/\s+(?![^(]*\))/);
    return { x: p[0] || "0px", y: p[1] || "0px" };
  }
  function round1(n) { return Math.round(n * 10) / 10; }
  function add(v, d) {
    d = round1(d);
    var m = /^(-?\d+(?:\.\d+)?)px$/.exec(v);
    if (m) return round1(+m[1] + d) + "px";
    var c = /^calc\((.+) ([+-]) (\d+(?:\.\d+)?)px\)$/.exec(v); // (an offset this editor wrote: calc(50% + 12px))
    var head = c ? c[1] : v, n = (c ? (c[2] === "-" ? -1 : 1) * +c[3] : 0) + d;
    if (!n) return head;
    return "calc(" + head + (n < 0 ? " - " : " + ") + round1(Math.abs(n)) + "px)";
  }
  // how many screen pixels one CSS pixel of the element's offset moves it (a deck zoomed to fit; 0: it cannot move)
  function scaleOf(el, base) {
    var was = el.style.getPropertyValue("translate");
    el.style.setProperty("translate", add(base.x, 0) + " " + add(base.y, 0));
    var a = el.getBoundingClientRect();
    el.style.setProperty("translate", add(base.x, 100) + " " + add(base.y, 100));
    var b = el.getBoundingClientRect();
    if (was) el.style.setProperty("translate", was);
    else el.style.removeProperty("translate");
    return { x: (b.left - a.left) / 100, y: (b.top - a.top) / 100 };
  }
  function apply(el, out) {
    Object.keys(out).forEach(function (p) { el.style.setProperty(p, out[p]); });
  }
  function startDrag(ev, name) {
    if (!movable(selected)) return;
    endSvgText(true);
    flushNudge();
    if (editing) closeText(true); // grabbing a text box's frame ends the typing in it (saved first)
    var el = selected; // (closing the text may have put its pieces back: the same piece, picked)
    if (!movable(el)) return;
    var base = shiftOf(el);
    var k = scaleOf(el, base);
    if (!k.x || !k.y) {
      say("hint", { text: "이 요소는 옮기거나 크기를 바꿀 수 없습니다 — 경로 막대에서 그것을 담은 요소를 고르세요." });
      return;
    }
    var cs = getComputedStyle(el), r = el.getBoundingClientRect();
    dragging = {
      el: el, name: name, x0: ev.clientX, y0: ev.clientY, base: base, k: k, r0: r, moved: false, out: null,
      style: el.getAttribute("style"),
      shifted: !!el.style.getPropertyValue("translate"), // (an offset of its own already: kept as it is written)
      w0: parseFloat(cs.width) || r.width / k.x,
      h0: parseFloat(cs.height) || r.height / k.y,
      media: !!MEDIA[tagOf(el)], text: hasText(el),
    };
    try { ev.target.setPointerCapture(ev.pointerId); } catch (e) { /* (captured by the browser anyway) */ }
    pressing = true; // a version made elsewhere waits until it is let go
    tellDirty();
  }
  function moveDrag(ev) {
    var d = dragging;
    if (!d.moved && Math.abs(ev.clientX - d.x0) < 3 && Math.abs(ev.clientY - d.y0) < 3) return;
    d.moved = true;
    var dx = (ev.clientX - d.x0) / d.k.x, dy = (ev.clientY - d.y0) / d.k.y;
    var n = d.name, out = {};
    if (n.length > 2) {
      // an edge or the body: moved
      out.translate = add(d.base.x, dx) + " " + add(d.base.y, dy);
      apply(d.el, out);
      d.out = out;
      return;
    }
    var has = function (c) { return n.indexOf(c) >= 0; };
    var w = d.w0, h = d.h0;
    if (has("e")) w = d.w0 + dx;
    if (has("w")) w = d.w0 - dx;
    if (has("s")) h = d.h0 + dy;
    if (has("n")) h = d.h0 - dy;
    if (d.media && n.length === 2 && !ev.shiftKey) {
      var f = Math.max(w / d.w0, h / d.h0); // a picture's corner keeps its shape (Shift: free)
      w = d.w0 * f;
      h = d.h0 * f;
    }
    w = Math.max(8, w);
    h = Math.max(8, h);
    if (has("e") || has("w") || d.media) out.width = round1(w) + "px";
    if (has("n") || has("s") || d.media) out[d.text && !d.media ? "min-height" : "height"] = round1(h) + "px";
    // the edges not dragged stay where they were (whatever centres or aligns the element): measured, then offset
    out.translate = add(d.base.x, 0) + " " + add(d.base.y, 0);
    apply(d.el, out);
    var r = d.el.getBoundingClientRect();
    var fx = has("w") ? d.r0.right - r.right : d.r0.left - r.left;
    var fy = has("n") ? d.r0.bottom - r.bottom : d.r0.top - r.top;
    out.translate = add(d.base.x, fx / d.k.x) + " " + add(d.base.y, fy / d.k.y);
    if (out.translate === add(d.base.x, 0) + " " + add(d.base.y, 0) && !d.shifted) {
      delete out.translate;
      d.el.style.removeProperty("translate");
    }
    apply(d.el, out);
    d.out = out;
  }
  function endDrag(ev) {
    var d = dragging;
    dragging = null;
    dragMoved = d.moved;
    try { ev.target.releasePointerCapture(ev.pointerId); } catch (e) { /* (already let go) */ }
    pressDone();
    var r = d.el.getBoundingClientRect();
    var same = ["left", "top", "width", "height"].every(function (e) { return Math.abs(r[e] - d.r0[e]) < 0.5; });
    if (d.moved && d.out && !same) sendBox(d.el, d.out, d.style);
    else if (d.moved) {
      // nothing changed on screen (a text box made lower than its words): nothing is written
      if (d.style == null) d.el.removeAttribute("style");
      else d.el.setAttribute("style", d.style);
    }
    uiKick();
  }
  function sendBox(el, out, style) {
    sent = { el: el, style: style };
    whenIdle(function () { say("box", { el: describe(el), style: out }); });
  }
  function flushNudge() {
    if (!nudge) return;
    clearTimeout(nudge.timer);
    var n = nudge;
    nudge = null;
    sendBox(n.el, { translate: n.el.style.getPropertyValue("translate") }, n.style);
    tellDirty();
  }
  function nudgeBy(dx, dy) {
    var el = selected;
    if (!nudge || nudge.el !== el) {
      flushNudge();
      nudge = { el: el, base: shiftOf(el), dx: 0, dy: 0, style: el.getAttribute("style") };
    }
    nudge.dx += dx;
    nudge.dy += dy;
    el.style.setProperty("translate", add(nudge.base.x, nudge.dx) + " " + add(nudge.base.y, nudge.dy));
    clearTimeout(nudge.timer);
    nudge.timer = setTimeout(flushNudge, 700); // (one version for a run of presses)
    tellDirty();
    uiKick();
  }
  function uiEvent(ev) {
    ev.stopPropagation(); // the page's own handlers never see it (a deck turning the slide on a click)
    var name = ev.target && ev.target.getAttribute ? ev.target.getAttribute("data-part") : null;
    if (ev.type === "contextmenu") {
      ev.preventDefault();
      var x = ev.clientX, y = ev.clientY;
      if (selected) whenIdle(function () { say("menu", { x: x, y: y }); });
    } else if (ev.type === "dblclick") {
      ev.preventDefault();
      if (selected && tagOf(selected) === "IMG") whenIdle(function () { say("props", {}); });
      else if (selected && svgText(selected)) editSvgText(selected);
    } else if (ev.type === "click") {
      if (name === "body" && !dragMoved) pickBelow(ev);
      dragMoved = false;
    } else if (ev.type === "pointerdown") {
      ev.preventDefault();
      if (ev.button === 0 && name && !dragging) startDrag(ev, name);
    } else if (ev.type === "pointermove") {
      if (dragging) moveDrag(ev);
    } else if (ev.type === "pointerup" || ev.type === "pointercancel") {
      if (dragging) endDrag(ev);
    } else if (ev.type === "mousedown") ev.preventDefault();
  }

  function pickBelow(ev) {
    // a click (no drag) on what is picked: what lies there under the frame is picked — a part of a picked drawing (as
    // PowerPoint's second click goes into a group), or a text drawn over a picked shape
    ui.style.display = "none";
    var t = document.elementFromPoint(ev.clientX, ev.clientY);
    t = t ? under({ target: t, clientX: ev.clientX, clientY: ev.clientY }) : null;
    ui.style.display = "block";
    // (not a text — a click on a text opens it, done from outside the frame — nor what holds the picked one: an empty
    // spot inside a picked group keeps the group)
    var el = t && t.tagName !== "IMG" && textBlock(t) ? null : t ? stampOf(t, "data-hpe-e") : null;
    if (el && el !== selected && !el.contains(selected)) select(el);
  }

  // ── typing in a drawing's text: a box laid over it ─────────────────
  var svgEd = null; // {el, box, was}
  function editSvgText(el) {
    if (!svgText(el) || !ident(el)) {
      say("hint", { text: "이 글은 여러 조각으로 되어 있습니다 — 조각 하나를 골라 고치세요." });
      return;
    }
    if (svgEd && svgEd.el === el) return;
    if (editing) closeText(true);
    flushNudge();
    endSvgText(true);
    var r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    var box = document.createElement("input");
    box.type = "text";
    box.setAttribute("data-hpe", "");
    box.setAttribute("aria-label", "그림 속 글");
    box.value = el.textContent;
    var size = Math.max(12, Math.min(64, r.height * 0.8)), h = Math.round(size * 1.25 + 10);
    var w = Math.min(innerWidth - 8, Math.max(r.width + 48, 160));
    box.style.cssText =
      "all:initial;position:fixed;z-index:2147483647;box-sizing:border-box;margin:0;padding:0 6px;" +
      "border:2px solid #2F9BD6;border-radius:3px;background:#fff;color:#1f2328;cursor:text;" +
      "box-shadow:0 2px 10px rgba(0,0,0,.25)";
    box.style.fontFamily = cs.fontFamily;
    box.style.fontWeight = cs.fontWeight;
    box.style.fontSize = size + "px";
    box.style.width = w + "px";
    box.style.height = h + "px";
    box.style.left = Math.max(4, Math.min(r.left - 8, innerWidth - w - 4)) + "px";
    box.style.top = Math.max(4, r.top + r.height / 2 - h / 2) + "px";
    // the page's own handlers never see what is done in it (a deck turning the slide on a click or a key)
    ["pointerdown", "pointerup", "mousedown", "mouseup", "click", "dblclick", "contextmenu", "keydown", "keyup", "keypress", "wheel"].forEach(
      function (type) { box.addEventListener(type, function (ev) { ev.stopPropagation(); }); }
    );
    box.addEventListener("input", tellDirty);
    box.addEventListener("blur", function () {
      // (the focus went elsewhere — another element, the page around the preview: what was typed is written)
      setTimeout(function () { if (svgEd && svgEd.box === box) endSvgText(true); }, 0);
    });
    svgEd = { el: el, box: box, was: el.textContent };
    root.appendChild(box);
    box.focus({ preventScroll: true });
    box.select();
    say("hint", { text: "그림 속 글: Enter 로 저장, Esc 로 취소" });
    tellDirty();
  }
  function endSvgText(keep) {
    var e = svgEd;
    if (!e) return;
    svgEd = null;
    var text = e.box.value.replace(/[\r\n]+/g, " ");
    if (e.box.isConnected) e.box.remove();
    if (keep && text !== e.was) {
      if (!text.trim()) say("hint", { text: "빈 글은 쓰지 않았습니다 — 지우려면 오른쪽 클릭 → 삭제." });
      else if (e.el.isConnected) {
        e.el.textContent = text;
        saveBlock(e.el); // (as a block of text: the server writes only the letters between its tags)
      }
    }
    tellDirty();
    uiKick();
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
  ["click", "keyup"].forEach(function (type) { ON("w", type, report); });
  ["hashchange", "transitionend", "animationend"].forEach(function (type) { addEventListener(type, report, true); });
  if (window.MutationObserver && (S.units || []).length) {
    new MutationObserver(report).observe(document.body || root, { attributes: true, subtree: true, attributeFilter: ["class", "style", "hidden"] });
    new MutationObserver(watchUnit).observe(document.body || root, { attributes: true, subtree: true, attributeFilter: ["class", "style", "hidden"] });
    ["keyup", "click"].forEach(function (type) { ON("w", type, watchUnit); });
    ["transitionend", "animationend"].forEach(function (type) { addEventListener(type, watchUnit, true); });
  }

  // ── the page talks to us ───────────────────────────────────────────
  addEventListener("message", function (ev) {
    if (ev.source !== PAGE || !ev.data || ev.data.hpe !== 1) return;
    var m = ev.data;
    if (m.kind === "mode") {
      editMode = !!m.on;
      root.classList.toggle("hpe-edit", editMode);
      if (!editMode) {
        if (editing) closeText(true);
        endSvgText(true);
        flushNudge();
        select(null, true);
        hoverAt(null);
      }
      uiKick();
    } else if (m.kind === "flush") {
      // the page is about to download, send, switch tab, act on an element...: save what is typed, then say so
      if (editing) closeText(true);
      endSvgText(true);
      flushNudge();
      whenIdle(function () { say("flushed", {}); });
    } else if (m.kind === "focus") {
      // the page hands over the typing: take the focus, and type what was typed on the page meanwhile
      if (editing) {
        var keep = lastRange;
        editing.el.focus({ preventScroll: true });
        if (keep) {
          var sl = getSelection();
          sl.removeAllRanges();
          sl.addRange(keep);
        }
        if (typeof m.text === "string" && m.text) {
          typeIn(m.text);
          session = true;
          tellDirty();
        }
        if (editing) aheadMark = caretChars(editing.el); // (a count of letters: keys typed after it only add letters behind it)
      }
      say("focused", {});
    } else if (m.kind === "type") {
      // keys that reached the page's box while the focus was being handed over: put where the handed-over text ended,
      // in front of anything typed here since, and the caret goes back where the person has it
      if (editing && typeof m.text === "string" && m.text) {
        var late = m.text.slice(0, 2000);
        var cur = caretChars(editing.el);
        var at = editing.el;
        if (aheadMark != null && cur != null) caretTo(at, aheadMark);
        typeIn(late);
        if (aheadMark != null && cur != null && late.indexOf("\n") < 0 && editing && editing.el === at) {
          caretTo(at, cur >= aheadMark ? cur + late.length : cur);
        }
        session = true;
        tellDirty();
      }
      aheadMark = null;
    } else if (m.kind === "place") {
      // the person scrolled the preview this one replaced while this one was loading: the place they went to
      if (m.scroll && typeof m.scroll === "object") {
        S.scroll = m.scroll;
        moved = false;
        restore();
        [150, 400].forEach(function (ms) { setTimeout(restore, ms); });
      }
      if (m.unit && m.unit !== currentUnit()) {
        // (or turned the slide there): the same one here
        S.unit = m.unit;
        S.shown = m.shown || 0;
        jumpBack(watchUnit);
      }
    } else if (m.kind === "slide") {
      // the page's 이전 장 / 다음 장. The person has moved on: the place kept from before the last redraw is not put
      // back any more (a laid-out deck turned within two seconds of a redraw was scrolled back to the slide before)
      moved = true;
      turnSlide(m.dir > 0 ? 1 : -1);
    } else if (m.kind === "unbox") {
      // a move or a new size the server refused: the element as it was
      if (sent && sent.el.isConnected) {
        if (sent.style == null) sent.el.removeAttribute("style");
        else sent.el.setAttribute("style", sent.style);
      }
      sent = null;
      uiKick();
    } else if (m.kind === "ping") {
      // the page is about to put a newer preview in this one's place: answered after any press already on its way here
      say("pong", { seq: m.seq });
    } else if (m.kind === "shown") {
      // this preview has just been put in place: what it measured while waiting out of sight is told (again)
      lastReport = "";
      report();
    } else if (m.kind === "closing") {
      closing = m.on !== false;
    } else if (m.kind === "waiting") {
      waiting = !!m.on;
    } else if (m.kind === "written") {
      answered(m);
    } else if (m.kind === "made") {
      madeFound(m);
    } else if (m.kind === "cmd") {
      cmd(String(m.name || ""), typeof m.value === "string" ? m.value : "");
    } else if (m.kind === "select") {
      var el = m.k == null ? null : byK(m.k, m.key || null);
      if (m.restore && userActed) {
        // the page restores its pick (or opens a text) after drawing, but the person has already clicked here: their
        // pick wins — it is told back as the answer
        if (!m.type) select(selected, false, true);
        return;
      }
      if (m.type && el && editMode) {
        // just put in (a new paragraph, a list, a table): typing starts in it, in its first text — with the keys the
        // person typed on the page while this was being drawn
        // (a piece of a text: its text is opened, the piece stays picked)
        var first = el.matches("[data-hpe-t]") ? el : el.closest("[data-hpe-t]") || el.querySelector("[data-hpe-t]");
        var px = null, py = null;
        if (first && m.at) first.scrollIntoView({ block: "nearest", inline: "nearest" }); // (the place must be on screen)
        if (first && m.at && m.at.dx != null) {
          var box = first.getBoundingClientRect();
          px = box.left + m.at.dx;
          py = box.top + m.at.dy;
        }
        // opened without taking the focus: the page gives it (with what was typed meanwhile) only if the person has
        // not gone on to something else on the page (the chat box…) — it decides when it hears this
        // (where a click place cannot be used, the caret goes to the end: words are added, not put in front)
        var where = (m.at && m.at.where) || (m.at ? "end" : "start");
        // a text the page opened here before (for an earlier press) gives way: the last press wins
        if (first && editing && editing.byPage && editing.el !== first) closeText(true, true);
        if (first && !editing && openText(first, px, py, where, false, true)) {
          editing.byPage = true;
          if (m.at && typeof m.at.chars === "number") {
            caretTo(first, Math.max(0, Math.min(m.at.chars, first.textContent.length)));
            aheadMark = caretChars(first);
          }
          el = first.contains(el) && el !== first ? refind(first, el) : first;
          say("opened", {});
        }
      }
      select(el, false, true); // tell the page what is picked now (its number and fingerprint in this version)
      if (el && m.reveal) el.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  });

  var isReady = false;
  function ready() {
    if (isReady) {
      restore(); // (loading finished after the preview was shown: pictures may have moved things)
      return;
    }
    isReady = true;
    // the slide shown before the redraw first (out of sight: this preview is shown when it is ready)
    jumpBack(function () {
      restore();
      requestAnimationFrame(restore);
      [150, 400, 800, 1300, 2000].forEach(function (ms) { setTimeout(restore, ms); });
      if (document.fonts && document.fonts.ready) document.fonts.ready.then(function () { requestAnimationFrame(restore); });
      say("ready", { fonts: S.fonts || [], dirty: lastDirty, hold: lastHold, open: !!editing });
      lastUnit = -1;
      watchUnit();
      setTimeout(report, 900);
      setTimeout(report, 2500);
    });
  }
  if (document.readyState === "complete") ready();
  else {
    addEventListener("load", ready);
    // shown when loaded, or after 2.5 s: a picture or a font that takes long (or never comes) does not keep the
    // preview out of sight
    setTimeout(ready, 2500);
  }
})();
