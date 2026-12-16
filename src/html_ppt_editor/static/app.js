// The editor page: preview on the left, the conversation with Claude on the right.
// It listens to the server (server-sent events) for what happens to the document, and to the preview frame
// (postMessage) for what the person does there. Messages from the frame are only taken from that frame's window
// and only of the kinds below; none of them can send a request to Claude, download or delete.
(function () {
  "use strict";
  var S = JSON.parse(document.getElementById("boot").textContent);
  var past = JSON.parse(document.getElementById("history").textContent);
  var base = "/docs/" + S.id;
  var $ = function (sel) { return document.querySelector(sel); };
  var frame = $("[data-frame]"); // the preview on screen (a newer version loads out of sight, then takes its place)
  var frames = $("[data-frames]");
  var logBox = $("[data-log]");
  var hint = $("[data-hint]");
  var tab = "edit"; // 편집 · HTML · 미리보기
  var form = $("[data-ask]");
  var text = form.querySelector("textarea");
  var modelBox = $("[data-model]");
  var keyBox = $("[data-api-key]"); // on a server with no API key of its own: each person's Anthropic API key
  var KEY_AT = "hpe.api-key"; // kept in this browser only (the preview runs without this origin's storage)
  try { localStorage.removeItem("hpe.claude-token"); } catch (e) {} // (a login token an earlier version kept)
  var picked = null; // {k, key, tag, text, img}
  var reselect = null; // the element to pick again once the next version is drawn (its number there)
  var reselectKey = null; // ... and its fingerprint, when a version from elsewhere may have moved the numbers
  var reselectType = false; // ... and open it for typing (a new paragraph, the first cell of a new table)
  var reselectAt = null; // ... at this place in it (where the person clicked), and by number if it changed meanwhile
  var reopening = false; // the preview asked to draw the waiting version and open a text in it: the page finds it first
  var replaying = false; // the record of what happened before is being read back (at load): nothing in it is news
  var reopenSeq = 0; // the last text the person clicked wins over an earlier one still being looked for
  var redrawing = false; // a newer version is being drawn in the preview's place
  var aheadSent = null; // what the box held when the preview was asked to take the focus
  var waitingSent = false; // the preview has been told a version from elsewhere is waiting
  var lastN = 0;
  var live = null; // Claude's reply as it arrives
  var working = null;
  var running = S.status === "running";
  var frameV = S.v; // the version the preview has drawn (its ready message says which)
  var latestV = S.v; // the version the server has now, as last heard from it
  var view = null;
  var viewTimer = null;
  var frameDrawnV = S.v; // the version the preview was drawn from: its element numbers are that version's
  var dirty = false; // typed in the preview and not saved yet, or a save on its way: leaving asks first
  var hold = false; // ... or a typing session is going on in the preview: a version made elsewhere waits to be drawn
  var typeAhead = null; // keys typed on the page while the preview draws a block that will open for typing
  var frameOpen = false; // a text is open in the preview (the toolbar works on it)
  var frameLoose = false; // ... one that is no block of its own: it is not carried over to a newer version
  var mine = {}; // versions made from this page (typing, operations, the HTML tab)
  var foreign = false; // a version made elsewhere (Claude, undo, another tab) arrived since the element was picked

  // ── talking to the server ─────────────────────────────────────────
  function post(path, body, isForm) {
    return fetch(base + path, {
      method: "POST",
      headers: isForm ? {} : { "Content-Type": "application/json" },
      body: isForm ? body : JSON.stringify(body || {}),
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error(d.error || "요청이 실패했습니다(" + r.status + ").");
        return d;
      });
    });
  }
  function flash(message) {
    var p = document.createElement("p");
    p.className = "ev error";
    p.textContent = message;
    add(p);
  }

  // ── the log ───────────────────────────────────────────────────────
  function add(node) {
    if (hint) { hint.remove(); hint = null; }
    var nearEnd = logBox.scrollHeight - logBox.scrollTop - logBox.clientHeight < 80;
    logBox.insertBefore(node, working && working.parentNode ? working : null);
    if (nearEnd) logBox.scrollTop = logBox.scrollHeight;
  }
  function line(cls, body) {
    var p = document.createElement("p");
    p.className = "ev " + cls;
    p.textContent = body;
    add(p);
    return p;
  }
  function addDiff(after, hunks) {
    // 바뀐 곳 보기: the lines a Claude version changed, before (−) and after (+)
    var toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "diff-toggle";
    toggle.textContent = "바뀐 곳 보기";
    var box = document.createElement("div");
    box.className = "diff";
    box.hidden = true;
    hunks.forEach(function (h) {
      var at = document.createElement("div");
      at.className = "diff-at";
      at.textContent = h.at + "줄";
      box.appendChild(at);
      [["old", "− "], ["new", "+ "]].forEach(function (side) {
        (h[side[0]] || []).forEach(function (ln) {
          var d = document.createElement("div");
          d.className = "diff-" + side[0];
          d.textContent = side[1] + ln;
          box.appendChild(d);
        });
      });
    });
    toggle.addEventListener("click", function () {
      box.hidden = !box.hidden;
      toggle.textContent = box.hidden ? "바뀐 곳 보기" : "바뀐 곳 닫기";
    });
    after.appendChild(document.createTextNode(" "));
    after.appendChild(toggle);
    after.parentNode.insertBefore(box, after.nextSibling);
  }
  var TOOL = {
    html_outline: function () { return "문서 개요를 봄"; },
    html_read: function (i) { return "문서를 읽음" + (i ? " (" + i + ")" : ""); },
    html_search: function (i) { return "찾아봄" + (i ? " (" + i + ")" : ""); },
    html_edit: function (i) { return "고침: " + i; },
    html_check: function () { return "미리보기의 결과를 확인함"; },
  };
  function render(e) {
    if (e.n) {
      if (e.n <= lastN) return;
      lastN = e.n;
    }
    switch (e.type) {
      case "user": {
        var p = line("user", e.text);
        var meta = document.createElement("span");
        meta.className = "meta";
        meta.textContent = [e.picked ? "고른 요소 " + e.picked : "", e.model].filter(Boolean).join(", ");
        p.appendChild(meta);
        break;
      }
      case "delta":
        if (!live) live = line("reply live", "");
        live.textContent += e.text;
        logBox.scrollTop = logBox.scrollHeight;
        break;
      case "text":
        if (live) {
          live.textContent = e.text;
          live.className = "ev reply";
          live = null;
        } else line("reply", e.text);
        break;
      case "tool":
        if (live) { live.className = "ev reply"; live = null; } // the reply so far stays; the next words come after the tool
        line("step", (TOOL[e.name] || function () { return e.name; })(e.input));
        break;
      case "version":
        if (e.by === "ai") {
          var vline = line("version", "판 " + e.v); // what changed is on the step line above
          if (Array.isArray(e.diff) && e.diff.length) addDiff(vline, e.diff);
        }
        else if (e.by === "user") line("version", "판 " + e.v + " (손으로 고침)");
        else line("version", "판 " + e.v + "을(를) 보여 줌");
        showVersion(e.v, e.can);
        break;
      case "edit":
        line("hand", "손으로 고침: " + (e.what || ""));
        break;
      case "undo":
      case "redo":
        line("note", (e.type === "undo" ? "되돌림: " : "다시 함: ") + e.whose + "의 수정 — " + (e.what || ""));
        break;
      case "error":
        line("error", e.text);
        break;
      case "stopped":
      case "note":
        line("note", e.text);
        break;
      case "done":
        if (live) { live.className = "ev reply"; live = null; }
        setRunning(false, e.status);
        if (e.cost_usd != null) $("[data-cost]").textContent = "$" + Number(e.cost_usd).toFixed(2);
        if (e.can) setCan(e.can);
        if (e.v != null) showVersion(e.v);
        break;
      case "status":
        setRunning(e.status === "running");
        break;
      case "state":
        applyState(e);
        break;
    }
  }

  // ── state shown in the bar ────────────────────────────────────────
  function setCan(can) {
    $("[data-undo]").disabled = running || !can.undo;
    $("[data-redo]").disabled = running || !can.redo;
    S.can = can;
  }
  function setRunning(on, how) {
    running = on;
    var status = $("[data-status]");
    $("[data-stop]").hidden = !on;
    $("[data-send]").disabled = on || noKey();
    if (on) {
      status.hidden = false;
      status.className = "status";
      status.textContent = "Claude 가 고치는 중";
      if (!working) {
        working = document.createElement("div");
        working.className = "working";
        working.innerHTML = '<span class="dot"></span><span>Claude 가 고치는 중입니다</span>';
        logBox.appendChild(working);
        logBox.scrollTop = logBox.scrollHeight;
      }
    } else {
      if (working) { working.remove(); working = null; }
      status.hidden = how !== "failed" && how !== "stopped";
      status.className = how === "failed" ? "status bad" : "status";
      status.textContent = how === "failed" ? "마지막 요청이 실패했습니다" : how === "stopped" ? "멈췄습니다" : "";
    }
    setCan(S.can);
  }
  function applyState(st) {
    S.can = st.can;
    $("[data-cost]").textContent = "$" + Number(st.cost_usd || 0).toFixed(2);
    setRunning(st.status === "running", st.status);
    showVersion(st.v, st.can);
    showMissing(st.missing || []);
  }
  function showOverflow(list) {
    var box = $("[data-overflow]");
    var parts = list
      .filter(function (o) { return o && typeof o.n === "number"; })
      .map(function (o) { return o.n + "번째 장(" + (o.y ? "아래로 " + o.y + "px" : "") + (o.y && o.x ? ", " : "") + (o.x ? "옆으로 " + o.x + "px" : "") + ")"; });
    box.hidden = !parts.length;
    var shown = parts.slice(0, 8).join(", ") + (parts.length > 8 ? " 외 " + (parts.length - 8) + "개" : "");
    box.textContent = parts.length ? "내용이 넘친 장: " + shown + " — Claude 에게 줄여 달라고 하거나 글을 직접 줄여 보세요." : "";
  }
  function showMissing(list) {
    var box = $("[data-missing]");
    if (S.sealed) { // (bundle.py could not take the page out: what is shown is not in the source)
      box.hidden = false;
      box.textContent = "이 파일은 열릴 때 스크립트가 화면을 만드는 묶음 HTML 이라 화면에서 골라 고칠 수 없습니다. 묶기 전의 HTML 이 있으면 그것을 올려 주세요.";
      return;
    }
    if (!list.length) { box.hidden = true; return; }
    box.hidden = false;
    box.textContent =
      "문서가 부르는 파일 " + list.length + "개가 없어 미리보기에 보이지 않습니다: " + list.slice(0, 6).join(", ") + (list.length > 6 ? " 외" : "") +
      (S.kind === "zip" ? "." : ". 그림까지 보려면 HTML 과 그 파일들을 .zip 으로 묶어 올리세요. 내려받는 파일의 주소는 그대로입니다.");
  }

  // ── the preview frame ─────────────────────────────────────────────
  function showVersion(v, can) {
    if (can) setCan(can);
    if (v == null) return;
    latestV = v;
    if (tab === "html" && sourceV !== null && v !== sourceV) {
      if (!sourceDirty) loadSource();
      else sourceNote.textContent = "그 사이 문서가 바뀌었습니다(판 " + v + ") — 지금 적용하면 거절됩니다. 고친 것을 복사해 두고 다시 불러오세요.";
    }
    if (!mine[v]) {
      if (writesInFlight) unclaimed.push(v); // (most likely the save's own: decided when its answer comes)
      else foreign = true;
    }
    if (sourceDoneV != null && v !== sourceDoneV) sourceDone = sourceDoneV = null;
    // (while the person is typing, it is drawn when the text closes; the record read back at load draws nothing —
    // the page came with the current version, and each past version used to start the first preview over again)
    if (v !== frameV && !hold && !reopening && !replaying) redraw(false);
    showWaiting();
  }
  function setLabel(v, bump) {
    var label = $("[data-ver]");
    label.textContent = "판 " + v;
    if (!bump) return;
    label.classList.remove("bump");
    void label.offsetWidth;
    label.classList.add("bump");
  }
  // A newer version is drawn in a second preview, out of sight and out of reach (inert), while the one on screen stays
  // as it is: when the new one is ready (loaded, the person's place put back) it takes the old one's place at once.
  // So nothing is ever clicked or typed into a preview that is still loading, and a click in the old one meanwhile is
  // looked for in the new one (frame.js: closing).
  var incoming = null; // the preview loading the newer version
  var outgoing = null; // the preview just replaced, {win, v, until}: its last clicks are still taken, for a few seconds
  var frameShown = false; // the first preview has been shown (until then, a newer version simply loads in it instead)
  var scrolledMeanwhile = null; // where the person scrolled the old preview while the new one was loading
  var lastWhere = null; // the last place the preview told (kept after it is saved: a slide asked for starts from it)
  var readyLater = null; // the new preview is ready, but the person is typing in the old one: it waits for them
  var pickSeqAtDraw = 0; // the clicks counted when this drawing began: a press since then is not undone by a carry-over
  var swapping = null; // the new preview is ready and the old one has been asked (ping) whether a press is on its way
  var pingSeq = 0;
  function redraw(again) {
    toFrame({ kind: "closing" }); // a text clicked in the old preview now opens in the new one
    redrawing = true;
    scrolledMeanwhile = null;
    readyLater = null;
    swapping = null;
    pickSeqAtDraw = pickSeq;
    // the preview always loads the server's current version; draw it, and let the frame's ready message confirm
    frameV = latestV;
    setLabel(latestV, true);
    var v = latestV;
    saveView().finally(function () {
      var url = S.frame + "?v=" + v + (tab === "edit" ? "&mode=edit" : "") + (again ? "&r=" + Date.now() : "");
      if (!frameShown) {
        frame.src = url;
        watchReady(frame, v);
        return;
      }
      if (incoming) incoming.remove(); // (an even newer version came while it loaded)
      var next = document.createElement("iframe");
      next.className = frame.className;
      next.title = frame.title;
      next.setAttribute("sandbox", frame.getAttribute("sandbox"));
      next.style.cssText = frame.style.cssText;
      next.inert = true;
      next.setAttribute("data-frame-next", "");
      next.src = url;
      frames.appendChild(next);
      incoming = next;
      watchReady(next, v);
    });
  }
  // The new preview is ready. Before it takes the old one's place the old one is asked: its answer comes after any press
  // already on its way to it, and such a press holds the swap (hold) — so a press made just as the swap happens is
  // never lost between the two.
  function readyIncoming(m) {
    if (hold) {
      // the person is typing (or pressing) in the preview shown: it stays until they stop, so nothing typed there is lost
      readyLater = m;
      showWaiting();
      return;
    }
    var my = { el: incoming, m: m, seq: ++pingSeq };
    swapping = my;
    toFrame({ kind: "ping", seq: my.seq });
    my.timer = setTimeout(function () { finishSwap(my); }, 300); // (an old preview that cannot answer)
  }
  function finishSwap(my) {
    if (swapping !== my || incoming !== my.el) return;
    clearTimeout(my.timer);
    swapping = null;
    if (hold) {
      readyLater = my.m;
      showWaiting();
      return;
    }
    var carried = swapIn();
    onReady(my.m);
    if (carried) reopen(carried);
  }
  // A preview whose bridge never says it is ready (a document that breaks the injected script) is shown anyway after a
  // while — without hand editing, which needs the bridge; conversation and download still work.
  var bridgeWarned = false;
  function watchReady(el, v) {
    var done = false;
    function giveUp() {
      if (done) return;
      var waiting = el === incoming ? !swapping && !readyLater : el === frame && !frameShown;
      if (!waiting) {
        done = true;
        return;
      }
      if (el === incoming && hold) {
        setTimeout(giveUp, 1000); // (not while the person types in the preview shown)
        return;
      }
      done = true;
      if (el === incoming) swapIn();
      frameShown = true;
      frame.inert = false;
      var wait = $("[data-frames-wait]");
      if (wait) wait.remove();
      redrawing = false;
      frameDrawnV = v;
      frameOpen = false;
      dirty = hold = false;
      showToolbar();
      drawn();
      if (!bridgeWarned) {
        bridgeWarned = true;
        flash("이 문서에서는 미리보기의 편집 도구가 돌지 않습니다(문서가 넣은 스크립트를 막는 듯합니다) — 미리보기 위에서 손으로 고칠 수는 없지만, 대화로 고치고 내려받을 수는 있습니다.");
      }
    }
    el.addEventListener("load", function () { setTimeout(giveUp, 3000); }); // loaded, and no word from it 3 s later
    setTimeout(giveUp, 12000 + S.chars / 4000); // (a big document takes a while to come: 15 s more for 60 MB)
  }
  function swapIn() {
    // a text open with the keyboard in it (clicked, nothing typed yet) is not closed under the person's hands: it opens
    // again in the new version, where it went, with the caret where it was — what they type meanwhile is kept
    var old = frame;
    var carry =
      tab === "edit" && frameOpen && !frameLoose && !hold && pickSeq === pickSeqAtDraw && document.activeElement === old && picked && picked.k != null && typeof picked.v === "number"
        ? { k: picked.k, key: picked.key, ofV: picked.v, at: lastChars != null ? { chars: lastChars } : null }
        : null;
    frame = incoming;
    incoming = null;
    frame.removeAttribute("data-frame-next");
    frame.setAttribute("data-frame", "");
    frame.inert = false;
    outgoing = { win: old.contentWindow, v: frameDrawnV, until: Date.now() + 5000 };
    var hadKeys = document.activeElement === old;
    old.remove();
    if (carry) startTypeAhead();
    else if (hadKeys) frame.focus(); // (the keyboard stays with the preview: arrow keys move a picked element on)
    if (scrolledMeanwhile) toFrame({ kind: "place", scroll: scrolledMeanwhile.scroll, unit: scrolledMeanwhile.unit, shown: scrolledMeanwhile.shown });
    scrolledMeanwhile = null;
    return carry;
  }
  function saveView() {
    clearTimeout(viewTimer);
    if (!view) return Promise.resolve();
    var body = { view: view };
    view = null;
    return post("/report", body).catch(function () {});
  }
  function toFrame(message) {
    message.hpe = 1;
    if (frame.contentWindow) frame.contentWindow.postMessage(message, "*");
  }
  function onReady(m) {
    if (!frameShown) {
      frameShown = true;
      frame.inert = false;
      var wait = $("[data-frames-wait]");
      if (wait) wait.remove();
    }
    frameDrawnV = m.v;
    redrawing = false;
    if (notFoundAhead) {
      // the clicked text was not found: the new version is drawn now; what was typed meanwhile is shown, not put anywhere
      notFoundAhead = false;
      var typedNF = takeTypeAhead();
      stopTypeAhead();
      flash("누른 글을 새 판에서 확실히 찾지 못했습니다(지워졌거나, 똑같은 글이 여럿 있어 어느 것인지 모릅니다) — 새 판에서 쓸 곳을 다시 눌러 주세요." + (typedNF.trim() ? " 그동안 친 글(넣지 않았습니다): «" + typedNF.trim() + "»" : ""));
    }
    frame.setAttribute("data-ready", String(m.v)); // (the preview's bridge is listening: for the browser checks)
    if (typeof m.v === "number" && m.v !== frameV) {
      frameV = m.v; // what is really on screen
      setLabel(m.v, false);
    }
    fillFonts(Array.isArray(m.fonts) ? m.fonts : []);
    frameOpen = !!m.open;
    dirty = !!m.dirty;
    hold = !!m.hold || dirty;
    showToolbar();
    toFrame({ kind: "mode", on: tab === "edit" });
    waitingSent = false; // (a new preview: it starts not waiting)
    if (reselect != null) {
      // typing starts in it unless the person has gone on elsewhere on the page meanwhile (the chat box…)
      var away = document.activeElement && document.activeElement !== document.body && document.activeElement !== frame && document.activeElement !== aheadBox;
      var typing = reselectType && tab === "edit" && !away;
      toFrame({ kind: "select", k: reselect, key: reselectKey, reveal: true, type: typing, at: reselectAt, restore: true });
      if (away) stopTypeAhead();
      reselect = null;
      reselectKey = null;
      reselectType = false;
      reselectAt = null;
    } else if (picked && picked.k != null) {
      // the same element in the new version: by its number when only this page changed the document, else by its fingerprint
      toFrame({ kind: "select", k: picked.k, key: foreign ? picked.key : null, restore: true });
    } else drawn();
    foreign = false;
    toFrame({ kind: "shown" }); // (what it measured out of sight — overflow, errors — is told now)
    if (latestV !== frameV && !hold && !reopening) redraw(false); // (a newer one came while it was being drawn)
  }
  window.addEventListener("message", function (ev) {
    var m = ev.data;
    if (!m || m.hpe !== 1) return;
    if (incoming && ev.source === incoming.contentWindow) {
      if (m.kind === "ready" && !swapping && !readyLater) readyIncoming(m); // (nothing else is taken from it yet)
      return;
    } else if (ev.source !== frame.contentWindow) {
      // only our frame — except a click in the preview just replaced, sent as it went (it is looked for in the new one):
      // only these kinds, for a few seconds, from that window or (a removed frame's messages may come without one)
      // that version
      var late = outgoing && Date.now() < outgoing.until && (ev.source === outgoing.win || m.v === outgoing.v);
      if (!late || !/^(clicked|reopen-start|reopen|ahead)$/.test(m.kind)) return;
    }
    if (m.kind === "ready") {
      onReady(m);
    } else if (m.kind === "select") {
      setPicked(m.el && m.el.k != null ? m.el : null);
      setOpsBusy(false);
      drawn();
    } else if (m.kind === "pong") {
      if (swapping && m.seq === swapping.seq) finishSwap(swapping);
    } else if (m.kind === "clicked") {
      pickSeq++; // the person clicked in the preview (an action pressed before this stops instead of hitting it)
    } else if (m.kind === "editing") {
      frameOpen = !!m.on;
      frameLoose = frameOpen && !!m.loose;
      showToolbar();
      if (m.on && m.focused && typeAhead && !notFoundAhead && !aheadSent) {
        // the person opened a text themselves while keys were being kept for one: they go in here, in front of what
        // is typed there next
        var held = takeTypeAhead();
        stopTypeAhead();
        if (held) toFrame({ kind: "type", text: held });
      }
    } else if (m.kind === "dirty") {
      dirty = !!m.on;
      hold = !!m.hold || dirty;
      if (!hold && readyLater && incoming) {
        // they have stopped: the waiting preview takes its place — or, when what they typed made a newer version
        // meanwhile, that one is drawn instead
        var later = readyLater;
        readyLater = null;
        if (later.v !== latestV) redraw(false);
        else readyIncoming(later);
      } else if (!hold && !reopening && latestV !== frameV) redraw(false);
      showWaiting();
    } else if (m.kind === "flushed") {
      flushed();
    } else if (m.kind === "write") {
      relay(m);
    } else if (m.kind === "made") {
      findMade(m);
    } else if (m.kind === "opened") {
      // a text opened for typing (after 삽입, or moving to another text while a version waited): it gets the focus and
      // what was typed meanwhile — unless the person has gone on to something else on the page
      // the box keeps the focus until the preview takes it (no moment where keys go nowhere); what reached the box
      // after this is sent once the preview says it has the focus
      var at = document.activeElement;
      if (!at || at === document.body || at === frame || at === aheadBox) {
        if (aheadComposing) handOverLater = true; // a Hangul syllable is being made: hand over when it is done
        else handOver();
      } else stopTypeAhead();
    } else if (m.kind === "focused") {
      var rest = aheadSent != null ? aheadBox.value.slice(aheadSent.length) : "";
      if (rest) toFrame({ kind: "type", text: rest });
      aheadSent = null;
      stopTypeAhead();
    } else if (m.kind === "reopen-start") {
      reopening = true; // the waiting version is drawn once the text is found in it
      if (m.pick) {
        // a picture or a box: picked in the new version, nothing to type into
      } else if (!typeAhead) startTypeAhead(); // what the person types from now on is kept until the text opens
      else aheadBox.focus({ preventScroll: true }); // (a second click: what was typed after the first goes on too)
    } else if (m.kind === "ahead") {
      // keys that reached the preview right after the press, before the box had the focus: they came first
      if (typeAhead && aheadSent == null && typeof m.text === "string" && m.text.length === 1) {
        aheadBox.value = aheadBox.value.slice(0, aheadFirst) + m.text + aheadBox.value.slice(aheadFirst);
        aheadFirst += 1;
      }
    } else if (m.kind === "reopen") {
      // the person moved to another text while a version from elsewhere waited: find that text in the newest version
      // (by where it went, not by its old number), then draw it and open the text there
      reopen(m);
    } else if (m.kind === "broken") {
      var lost = typeof m.lost === "string" && m.lost.trim() ? " 저장되지 않은 글(복사해 다시 넣으세요): «" + m.lost.trim() + "»" : "";
      flash(String(m.error || "저장하지 못했습니다.") + lost);
      dirty = false;
      hold = false;
      frameOpen = false;
      showToolbar();
      flushed();
      redraw(true);
    } else if (m.kind === "redraw") {
      if (!hold) redraw(true);
    } else if (m.kind === "caret") {
      showCaret(m);
    } else if (m.kind === "hint") {
      toolbarNote(String(m.text || ""));
    } else if (m.kind === "menu") {
      showMenu(+m.x || 0, +m.y || 0);
    } else if (m.kind === "props") {
      openProps();
    } else if (m.kind === "unit") {
      showUnit(+m.n || 0, +m.of || 0);
    } else if (m.kind === "goto") {
      // a deck that cannot be turned back: the preview is drawn again and walked on to the slide asked for
      if (hold || typeAhead || !(+m.n > 0)) return;
      view = Object.assign({ scroll: {}, storage: null }, lastWhere || {}, { unit: +m.n, shown: 0 });
      redraw(true);
    } else if (m.kind === "box") {
      saveBox(m);
    } else if (m.kind === "key") {
      if (m.name === "undo") $("[data-undo]").click();
      else if (m.name === "redo") $("[data-redo]").click();
    } else if (m.kind === "report") {
      var over = Array.isArray(m.overflow) ? m.overflow.slice(0, 60) : [];
      showOverflow(over);
      var unseen = Array.isArray(m.unmeasured) ? m.unmeasured.slice(0, 200) : [];
      post("/report", { v: m.v, errors: (m.errors || []).slice(0, 20), failed: (m.failed || []).slice(0, 20), overflow: over, unmeasured: unseen }).catch(function () {});
    } else if (m.kind === "where") {
      view = { scroll: m.scroll || {}, storage: m.storage || null, unit: +m.unit || 0, shown: +m.shown || 0 };
      lastWhere = view;
      if (incoming) scrolledMeanwhile = view;
      clearTimeout(viewTimer);
      viewTimer = setTimeout(saveView, 1500);
    }
  });
  // ── saving what is being typed before anything else ──────────────
  // The preview keeps a text open while the person uses the toolbar or the chat; before the page does anything
  // with the document (download, send, tabs, undo, an operation) it asks the preview to save and waits for it.
  // A wait for the preview never hangs the page on one that does not answer: after 15 s it goes on — that one wait
  // only (a timer left by an earlier wait does not let a later one go).
  function waitIn(list) {
    return new Promise(function (resolve) {
      var timer = setTimeout(function () {
        var i = list.indexOf(done);
        if (i >= 0) list.splice(i, 1);
        resolve();
      }, 15000);
      function done() {
        clearTimeout(timer);
        resolve();
      }
      list.push(done);
    });
  }
  var waiters = [];
  function flushed() {
    var w = waiters;
    waiters = [];
    w.forEach(function (fn) { fn(); });
  }
  function flushTyping() {
    if (!dirty && !frameOpen) return Promise.resolve();
    var saved = waitIn(waiters);
    toFrame({ kind: "flush" });
    return saved;
  }
  // An action on an element names it by its number and fingerprint in the version the preview was drawn from. If
  // the server has a newer version (typing saved since, Claude), the preview is drawn again first and the element the
  // person picked last is picked there; the action then uses its number in that version.
  var drawWaiters = [];
  function drawn() {
    var w = drawWaiters;
    drawWaiters = [];
    w.forEach(function (fn) { fn(); });
  }
  function ensureDrawn() {
    if (frameDrawnV === latestV && !dirty) return Promise.resolve();
    var shown = waitIn(drawWaiters);
    if (picked) {
      reselect = picked.k;
      reselectKey = foreign ? picked.key : null; // moved by others: found by its fingerprint, or not at all
    }
    redraw(false);
    return shown;
  }
  function flush(forElement) {
    // before anything that touches or takes the document: save what is typed in the preview, and apply what was
    // changed in the HTML tab (as Froala and CKEditor do when their code view is left). If the HTML tab cannot be
    // applied (the document moved on, or the person declines a warning) the action does not happen.
    return flushTyping()
      .then(function () {
        if (!sourceDirty) return;
        return applySourceNow().then(function (ok) {
          if (!ok) throw new Error("HTML 탭에서 고친 것을 적용하지 못해 멈췄습니다 — HTML 탭에서 확인해 주세요.");
        });
      })
      .then(function () {
        if (!forElement) return;
        var had = !!picked;
        return ensureDrawn().then(function () {
          if (had && !picked) {
            var lost = new Error("고른 요소를 지금 판에서 찾지 못했습니다 — 다시 골라 주세요.");
            lost.lostPick = true;
            throw lost;
          }
        });
      });
  }
  // an action on the picked element (위로, 속성, 삽입, 표…) stops if the person picks something else before it goes out
  var pickSeq = 0;
  function flushFor(seq) {
    return flush(true).then(function () {
      if (pickSeq !== seq) throw new Error("누르는 사이 다른 요소를 골라 멈췄습니다 — 다시 눌러 주세요.");
    });
  }
  // the preview's saves, sent one at a time (the preview waits for each answer before the next)
  var writesInFlight = 0; // this page's own saves on their way: a version arriving now is most likely one of them
  var unclaimed = []; // ... the versions that did: once the saves are answered, any that is not one of them came from elsewhere
  function claim() {
    if (writesInFlight) return;
    if (unclaimed.some(function (u) { return !mine[u]; })) foreign = true;
    unclaimed = [];
  }
  function relay(m) {
    var path = { block: "/block", split: "/split", join: "/join", run: "/run", made: "/made" }[m.op];
    if (!path || !m.body || typeof m.body !== "object") return;
    writesInFlight++;
    post(path, m.body)
      .then(
        function (d) {
          writesInFlight--;
          if (typeof d.v === "number") {
            mine[d.v] = true;
            if (d.v > latestV) latestV = d.v; // (the server has it now, whether or not its event has come yet)
          }
          claim();
          return d;
        },
        function (err) {
          writesInFlight--;
          claim();
          throw err;
        }
      )
      .finally(function () {
        setTimeout(showWaiting, 0);
      })
      .then(function (d) {
        if (typeof d.v === "number") {
          if (typeof d.prev === "number" && d.prev !== frameV) foreign = true; // another version came in between
          // (loose text and text a script made: drawn again once the person has stopped typing)
          if (d.prev === frameV && !redrawing && m.op !== "run" && m.op !== "made") {
            frameV = d.v; // the preview already shows it: no redraw (not so for a newer one being drawn behind it)
            setLabel(d.v, d.changed !== false && d.v !== latestV);
          }
        }
        // the picked element was the block typed in: keep its number and fingerprint as they are now
        var now = d.block || d.head;
        if (m.op === "made" && picked && picked.made) pickMade(m.body.new);
        if (picked && now && m.body.key === picked.key) Object.assign(picked, { k: now.k, key: now.key, v: d.v });
        toFrame({ kind: "written", id: m.id, ok: true, d: d });
      })
      .catch(function (err) { toFrame({ kind: "written", id: m.id, ok: false, error: err.message }); });
  }

  // A text the page's scripts made was clicked: is it in the source as it is shown? Typed in if so; if not, the reason
  // is said. Either way it is what a request to Claude is about ("고른 글").
  function findMade(m) {
    var seq = pickSeq, what = m.what || {};
    post("/made/find", what)
      .then(function () { return null; }, function (err) { return err; })
      .then(function (err) {
        toFrame({ kind: "made", id: m.id, ok: !err });
        if (m.quiet || seq !== pickSeq) return; // (a text of the source's own that a script changes: it is picked)
        pickMade(String(what.text || ""));
        if (err) flash(err.message);
      });
  }
  function pickMade(text) {
    setPicked({ made: true, k: null, tag: "", text: text, path: [] });
  }
  function pickedSent() {
    // what goes to the server with a request: the picked element, or the script-made text clicked last
    return !picked ? null : picked.made ? { made: picked.text } : { k: picked.k, key: picked.key };
  }

  function reopen(m) {
    var my = ++reopenSeq; // a later click wins: an answer for an earlier one is dropped
    reselect = reselectKey = reselectAt = null;
    reselectType = false;
    reopening = true;
    var ofV = typeof m.ofV === "number" ? m.ofV : m.v;
    var ok = typeof m.k === "number" && typeof m.key === "string" && typeof ofV === "number";
    var ask = ok
      ? fetch(base + "/locate?v=" + ofV + "&k=" + m.k + "&key=" + encodeURIComponent(m.key)).then(function (r) { return r.json(); })
      : Promise.resolve({ found: false });
    ask
      .catch(function () { return { found: false }; })
      .then(function (d) {
        if (my !== reopenSeq) return;
        reopening = false;
        if (!d.found) {
          // gone, or not sure (an identical twin, or changed beyond recognition): nothing is opened for it. What the
          // person types is kept and goes into the next text they open in the new version.
          notFoundAhead = true; // said when the new version is drawn (with what was typed until then)
          if (frameDrawnV !== latestV && !redrawing) redraw(false);
          else if (!redrawing) {
            toFrame({ kind: "closing", on: false });
            sayNotFound();
          }
          return;
        }
        if (frameDrawnV !== latestV || redrawing) {
          // drawn first (or being drawn now): the ready message opens it
          reselect = d.k;
          reselectKey = d.key;
          reselectAt = m.at && typeof m.at === "object" ? m.at : null;
          reselectType = !m.pick;
          if (!redrawing) redraw(false);
          return;
        }
        toFrame({ kind: "closing", on: false });
        toFrame({ kind: "select", k: d.k, key: d.key, reveal: true, type: !m.pick, at: m.at && typeof m.at === "object" ? m.at : null, restore: true });
      });
  }
  var notFoundAhead = false;
  function sayNotFound() {
    notFoundAhead = false;
    var typed = takeTypeAhead();
    stopTypeAhead();
    flash("누른 글을 새 판에서 확실히 찾지 못했습니다(지워졌거나, 똑같은 글이 여럿 있어 어느 것인지 모릅니다) — 다시 눌러 주세요." + (typed.trim() ? " 그동안 친 글(넣지 않았습니다): «" + typed.trim() + "»" : ""));
  }
  // a version made elsewhere waits while the person types: say so above the preview
  function showWaiting() {
    var waiting = ((hold || reopening) && latestV !== frameV || !!readyLater) && !writesInFlight;
    if (waiting) tbNote.textContent = "새 판(판 " + latestV + ") 기다림 — 저장하거나 다른 곳을 누르면 보입니다";
    else if (/^새 판/.test(tbNote.textContent)) tbNote.textContent = frameOpen ? "" : tbNoteText;
    if (waiting !== waitingSent) {
      waitingSent = waiting;
      toFrame({ kind: "waiting", on: waiting }); // moving to another text then draws it first (frame.js reopenLater)
    }
  }
  // what is typed right after 삽입, while the preview draws the new block: an off-screen box on the page takes it
  // (Hangul composition included), and it is typed into the block when the block opens
  var aheadBox = $("[data-type-ahead]");
  var aheadTimer = null;
  var aheadFirst = 0; // how many letters at the start of the box came from the preview (keys before the box had the focus)
  function startTypeAhead() {
    aheadBox.value = "";
    aheadFirst = 0;
    aheadBox.focus({ preventScroll: true });
    typeAhead = { until: Date.now() + 10000 };
    toolbarOn();
    clearTimeout(aheadTimer);
    aheadTimer = setTimeout(function () {
      // nothing opened in time: what was kept is shown (not lost silently), and the box lets go
      var left = typeAhead ? aheadBox.value : "";
      stopTypeAhead();
      if (left.trim()) flash("열 글이 정해지지 않아 넣지 못한 글: «" + left.trim() + "»");
    }, 10000);
  }
  function stopTypeAhead() {
    clearTimeout(aheadTimer);
    typeAhead = null;
    aheadSent = null;
    aheadFirst = 0;
    aheadBox.value = "";
    if (document.activeElement === aheadBox) aheadBox.blur();
    toolbarOn();
  }
  var aheadComposing = false;
  var handOverLater = false;
  function handOver() {
    handOverLater = false;
    aheadSent = typeAhead && Date.now() <= typeAhead.until ? aheadBox.value : "";
    toFrame({ kind: "focus", text: aheadSent });
  }
  aheadBox.addEventListener("compositionstart", function () { aheadComposing = true; });
  aheadBox.addEventListener("compositionend", function () {
    aheadComposing = false;
    if (handOverLater) setTimeout(handOver, 0); // (after the browser has put the finished syllable in)
  });
  function takeTypeAhead() {
    if (!typeAhead || Date.now() > typeAhead.until) return "";
    var t = aheadBox.value;
    aheadBox.value = "";
    aheadBox.blur();
    return t;
  }

  // ── the formatting toolbar (서식 도구 모음) ─────────────────────────
  var toolbar = $("[data-toolbar]");
  var tbNote = $("[data-toolbar-note]");
  var tbNoteText = tbNote.textContent;
  var noteTimer = null;
  function toolbarOn() {
    // (while keys are kept for a text that is opening, formatting waits for it: what it would apply to is not there yet)
    toolbar.querySelectorAll("[data-cmd]").forEach(function (c) { c.disabled = !frameOpen || !!typeAhead; });
  }
  function showToolbar() {
    toolbar.hidden = tab !== "edit";
    toolbarOn();
    if (!frameOpen) {
      tbNote.textContent = tbNoteText;
      toolbar.querySelectorAll("[aria-pressed]").forEach(function (b) { b.setAttribute("aria-pressed", "false"); });
    }
  }
  function toolbarNote(t) {
    tbNote.textContent = t;
    clearTimeout(noteTimer);
    noteTimer = setTimeout(function () { tbNote.textContent = frameOpen ? "" : tbNoteText; }, 4000);
  }
  function fillFonts(list) {
    var box = toolbar.querySelector('[data-cmd="fontName"]');
    while (box.options.length > 1) box.remove(1);
    list.forEach(function (name) {
      var o = document.createElement("option");
      o.value = name;
      o.textContent = name;
      box.appendChild(o);
    });
    box.title = list.length ? "글꼴 — 이 문서가 가진 서체" : "글꼴 — 이 문서는 따로 가진 서체가 없습니다";
  }
  var lastChars = null; // where the caret is in the open text (letters from its start)
  function showCaret(m) {
    lastChars = typeof m.chars === "number" ? m.chars : null;
    if (frameOpen && tbNote.textContent === tbNoteText) tbNote.textContent = "";
    var block = toolbar.querySelector('[data-cmd="block"]');
    var known = Array.prototype.some.call(block.options, function (o) { return o.value === m.tag; });
    block.value = known ? m.tag : "";
    block.disabled = !frameOpen || !!typeAhead || !m.retag;
    ["bold", "italic", "underline", "strike"].forEach(function (name) {
      var b = toolbar.querySelector('[data-state="' + name + '"]');
      if (b) b.setAttribute("aria-pressed", String(!!m[name]));
    });
    toolbar.querySelectorAll('[data-cmd="align"]').forEach(function (b) {
      b.setAttribute("aria-pressed", String(b.getAttribute("data-value") === m.align));
    });
    toolbar.querySelector('[data-cmd="unlink"]').disabled = !frameOpen || !!typeAhead || !m.link;
  }
  function run(name, value) {
    toFrame({ kind: "cmd", name: name, value: value || "" });
  }
  toolbar.querySelectorAll("button[data-cmd]").forEach(function (b) {
    b.addEventListener("mousedown", function (ev) { ev.preventDefault(); }); // keep the caret in the preview
    b.addEventListener("click", function () {
      var name = b.getAttribute("data-cmd");
      if (name === "link") {
        var address = prompt("링크 주소 (https://…, mailto:…, #자리, 상대 경로)", "https://");
        if (address == null) return;
        address = address.trim();
        if (!address || /^(javascript|data|vbscript):/i.test(address) || /[\s<>"']/.test(address)) {
          toolbarNote("쓸 수 없는 링크 주소입니다.");
          return;
        }
        return run("link", address);
      }
      run(name, b.getAttribute("data-value"));
    });
  });
  toolbar.querySelectorAll("select[data-cmd]").forEach(function (box) {
    box.addEventListener("change", function () {
      run(box.getAttribute("data-cmd"), box.value);
      if (box.getAttribute("data-cmd") === "fontSize") box.selectedIndex = 0;
    });
  });
  toolbar.querySelectorAll('input[type="color"][data-cmd]').forEach(function (input) {
    input.addEventListener("change", function () { run(input.getAttribute("data-cmd"), input.value); });
  });
  // Ctrl+Z / Ctrl+Y on the page (outside the request box and the HTML tab): the document's undo and redo
  document.addEventListener("keydown", function (ev) {
    if (!(ev.ctrlKey || ev.metaKey) || ev.altKey) return;
    var t = ev.target;
    if (t && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable)) return;
    var k = (ev.key || "").toLowerCase();
    if (k === "z" && !ev.shiftKey) { ev.preventDefault(); $("[data-undo]").click(); }
    else if (k === "y" || (k === "z" && ev.shiftKey)) { ev.preventDefault(); $("[data-redo]").click(); }
  });

  // ── tabs: 편집 · HTML · 미리보기 ────────────────────────────────────
  var sourceBox = $("[data-source]");
  var sourceText = $("[data-source-text]");
  var sourceLines = $("[data-source-lines]");
  var sourceNote = $("[data-source-note]");
  var sourceV = null;
  var sourceDirty = false;
  var NOTE = sourceNote.textContent;
  var sourceDone = null; // "적용했습니다 — 판 N": kept over the reloads that follow, until the person edits again
  var sourceDoneV = null; // ... or a later version arrives
  function showTab(name) {
    if (name === tab) return;
    flush().then(function () {
      tab = name;
      document.querySelectorAll("[data-tab]").forEach(function (b) {
        b.setAttribute("aria-selected", String(b.getAttribute("data-tab") === name));
      });
      var html = name === "html";
      frames.hidden = html;
      slidesBar.hidden = html || unitsOf < 2;
      sourceBox.hidden = !html;
      $(".stage").classList.toggle("editing", name === "edit");
      toFrame({ kind: "mode", on: name === "edit" });
      showToolbar();
      if (html) loadSource();
    }).catch(function (err) { flash(err.message); });
  }
  document.querySelectorAll("[data-tab]").forEach(function (b) {
    b.addEventListener("click", function () { showTab(b.getAttribute("data-tab")); });
  });
  // ── slides: 이전 장 · n / N · 다음 장 (a deck's slides, the outline's units) ──
  var slidesBar = $("[data-slides]");
  var unitsOf = 0;
  function showUnit(n, of) {
    unitsOf = of;
    slidesBar.hidden = of < 2 || tab === "html";
    $("[data-slide-at]").textContent = n ? n + " / " + of : "– / " + of;
    slidesBar.querySelector('[data-slide="-1"]').disabled = !n || n <= 1;
    slidesBar.querySelector('[data-slide="1"]').disabled = !n || n >= of;
    document.querySelectorAll("[data-turn]").forEach(function (b) {
      b.hidden = of < 2;
      b.disabled = +b.getAttribute("data-turn") < 0 ? !n || n <= 1 : !n || n >= of;
    });
  }
  // the arrows over the preview: the way a deck is turned here (a click on the slide itself does not turn it)
  document.querySelectorAll("[data-turn]").forEach(function (b) {
    b.addEventListener("click", function () {
      hideMenu();
      toFrame({ kind: "slide", dir: +b.getAttribute("data-turn") });
    });
  });
  slidesBar.querySelectorAll("[data-slide]").forEach(function (b) {
    b.addEventListener("click", function () {
      hideMenu();
      toFrame({ kind: "slide", dir: +b.getAttribute("data-slide") });
    });
  });
  // a move or a new size made by dragging in the preview (or the arrow keys): the element's own declarations
  function saveBox(m) {
    var el = m.el;
    if (!el || el.k == null || !m.style || typeof m.style !== "object") return;
    var style = {};
    Object.keys(m.style).forEach(function (k) {
      if (/^(translate|width|height|min-height)$/.test(k) && typeof m.style[k] === "string") style[k] = m.style[k];
    });
    if (!Object.keys(style).length) return;
    setOpsBusy(true);
    flushFor(pickSeq)
      .then(function () { return post("/props", { k: el.k, key: el.key, style: style }); })
      .then(function (d) {
        if (typeof d.v === "number") mine[d.v] = true;
        if (d.changed) reselect = d.select;
        else setOpsBusy(false);
      })
      .catch(function (err) {
        setOpsBusy(false);
        toFrame({ kind: "unbox" });
        flash(err.message);
      });
  }
  // device width: the whole stage, a tablet (768) or a phone (390) — kept for this document in this browser
  var WIDTH_KEY = "hpe-width-" + S.id;
  function setWidth(w) {
    [frame, incoming].forEach(function (f) {
      if (!f) return;
      f.style.width = w ? w + "px" : "";
      f.style.boxSizing = w ? "content-box" : ""; // the page inside gets exactly w pixels
      f.style.justifySelf = w ? "center" : "";
    });
    document.querySelectorAll("[data-width]").forEach(function (b) {
      b.setAttribute("aria-pressed", String((+b.getAttribute("data-width") || 0) === (w || 0)));
    });
    try { localStorage.setItem(WIDTH_KEY, String(w || 0)); } catch (e) {}
  }
  document.querySelectorAll("[data-width]").forEach(function (b) {
    b.addEventListener("click", function () {
      flush().then(function () { setWidth(+b.getAttribute("data-width") || 0); }).catch(function (err) { flash(err.message); });
    });
  });
  try { setWidth(+localStorage.getItem(WIDTH_KEY) || 0); } catch (e) { setWidth(0); }
  watchReady(frame, S.v); // (the first preview, too)
  function numberLines() {
    var n = sourceText.value.split("\n").length;
    var out = [];
    for (var i = 1; i <= n; i++) out.push(i);
    sourceLines.textContent = out.join("\n");
  }
  function loadSource() {
    var q = picked ? "?k=" + picked.k + "&key=" + encodeURIComponent(picked.key) : "";
    return fetch(base + "/source" + q).then(function (r) { return r.json(); }).then(function (d) {
      sourceV = d.v;
      sourceDirty = false;
      sourceText.value = d.text;
      sourceNote.textContent = sourceDone || NOTE;
      numberLines();
      if (d.lines) selectLines(d.lines[0], d.lines[1]);
    });
  }
  function selectLines(a, b) {
    // the picked element in the source (Namo: what is selected in 편집 is selected in HTML)
    var lines = sourceText.value.split("\n");
    var start = 0;
    for (var i = 0; i < a - 1; i++) start += lines[i].length + 1;
    var end = start;
    for (var j = a - 1; j < b; j++) end += lines[j].length + 1;
    sourceText.focus();
    sourceText.setSelectionRange(start, Math.max(start, end - 1));
    var lineHeight = parseFloat(getComputedStyle(sourceText).lineHeight) || 18;
    sourceText.scrollTop = Math.max(0, (a - 4) * lineHeight);
  }
  sourceText.addEventListener("input", function () {
    sourceDirty = true;
    sourceDone = null;
    numberLines();
  });
  sourceText.addEventListener("scroll", function () { sourceLines.scrollTop = sourceText.scrollTop; });
  $("[data-source-reload]").addEventListener("click", function () {
    if (sourceDirty && !confirm("고친 소스를 버리고 지금 판을 다시 불러올까요?")) return;
    loadSource();
  });
  function applySourceNow(force) {
    // → true when applied (or nothing to apply), false when it was not
    return fetch(base + "/source", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base: sourceV, text: sourceText.value, force: !!force }),
    }).then(function (r) {
      return r.json().then(function (d) {
        if (r.status === 409 && d.warn) {
          if (confirm(d.warn + "\n그래도 적용할까요?")) return applySourceNow(true);
          return false;
        }
        if (!r.ok) {
          sourceNote.textContent = d.error || "적용하지 못했습니다.";
          flash(d.error || "HTML 탭에서 고친 것을 적용하지 못했습니다.");
          return false;
        }
        sourceDirty = false;
        if (typeof d.v === "number") mine[d.v] = true;
        var done = d.changed ? "적용했습니다 — 판 " + d.v + "." : "바뀐 곳이 없습니다.";
        sourceDone = done;
        sourceDoneV = d.v;
        sourceNote.textContent = done;
        if (d.changed && tab === "html") return loadSource().then(function () { sourceNote.textContent = done; return true; });
        return true;
      });
    });
  }
  $("[data-source-apply]").addEventListener("click", function () {
    applySourceNow(false).catch(function (err) { flash(err.message); });
  });

  // ── the picked element ────────────────────────────────────────────
  var imageMode = "image";
  function setOpsBusy(on) {
    document.querySelectorAll("[data-op],[data-ins],[data-tbl]").forEach(function (b) { b.disabled = on; });
  }
  function showPath(el) {
    // body › div.deck › section.card › h2 — each step that can be picked is a button (the parent, and its parents)
    var bar = $("[data-path]");
    bar.textContent = "";
    bar.hidden = !el || !el.path || !el.path.length;
    if (bar.hidden) return;
    el.path.forEach(function (step, i) {
      if (i) bar.appendChild(document.createTextNode(" › "));
      var label = step.tag + (step.cls ? "." + step.cls : "");
      var node;
      if (step.k != null && i < el.path.length - 1) {
        node = document.createElement("button");
        node.type = "button";
        node.className = "path-step";
        node.title = "이것을 고르기";
        node.addEventListener("click", function () {
          // what the person picks wins: the latest version is drawn first (the picked element found again there),
          // then the ancestor at this place of its path is picked
          var depth = i;
          flush(true).then(function () {
            var now = picked && picked.path && picked.path.length === el.path.length ? picked.path[depth] : null;
            toFrame({ kind: "select", k: now && now.tag === step.tag ? now.k : step.k, reveal: true });
          }).catch(function (err) { flash(err.message); });
        });
      } else {
        node = document.createElement("span");
        node.className = i === el.path.length - 1 ? "path-here" : "path-step off";
      }
      node.textContent = label;
      bar.appendChild(node);
    });
  }
  function setPicked(el) {
    var same = el && picked && el.k === picked.k && el.tag === picked.tag;
    picked = el;
    showPath(el);
    var box = $("[data-picked]");
    box.hidden = !el;
    if (!el || !same) propsBox.hidden = true;
    $("[data-table-ops]").hidden = !(el && el.cell);
    if (!el) return;
    box.classList.toggle("made", !!el.made);
    box.querySelector(".picked-label").textContent = el.made ? "고른 글" : "고른 요소";
    $("[data-picked-tag]").textContent = el.made ? "" : "<" + el.tag + ">";
    $("[data-picked-text]").textContent = el.text || "";
    box.querySelector('[data-op="image"]').hidden = !el.img;
    box.querySelector("[data-insert]").hidden = !!el.svg; // (nothing is put inside a drawing: pick the svg itself)
  }
  document.querySelectorAll("[data-op]").forEach(function (b) {
    b.addEventListener("click", function () {
      var op = b.getAttribute("data-op");
      if (!picked) return;
      if (op === "clear") { setPicked(null); toFrame({ kind: "select", k: null }); return; }
      if (op === "props") { if (propsBox.hidden) openProps(); else propsBox.hidden = true; return; }
      if (op === "image" || op === "insert") {
        imageMode = op; // swap the picked picture, or put a new one after the picked element
        $("[data-image-file]").click();
        return;
      }
      setOpsBusy(true); // until the next version is drawn and tells which element is picked there
      flushFor(pickSeq)
        .then(function () { return post("/element", { k: picked.k, key: picked.key, op: op }); })
        .then(function (d) {
          if (typeof d.v === "number") mine[d.v] = true;
          if (op === "del") { setPicked(null); setOpsBusy(false); }
          else reselect = d.select;
        })
        .catch(function (err) { setOpsBusy(false); flash(err.message); });
    });
  });
  $("[data-image-file]").addEventListener("change", function (ev) {
    var file = ev.target.files[0];
    ev.target.value = "";
    if (!file || !picked) return;
    var target = picked;
    shrink(file, function (blob) {
      var data = new FormData();
      data.append("k", target.k);
      data.append("key", target.key);
      data.append("file", blob, file.name);
      setOpsBusy(true);
      flushFor(pickSeq)
        .then(function () { data.set("k", picked ? picked.k : target.k); data.set("key", picked ? picked.key : target.key); })
        .then(function () { return post(imageMode === "insert" ? "/insert-image" : "/image", data, true); })
        .then(function (d) {
          if (typeof d.v === "number") mine[d.v] = true;
          reselect = imageMode === "insert" ? d.select : picked ? picked.k : target.k;
        })
        .catch(function (err) { setOpsBusy(false); flash(err.message); });
    });
  });
  // ── the insert menu (삽입): after the picked element; what can be typed into opens for typing ──
  document.querySelectorAll("[data-ins]").forEach(function (b) {
    b.addEventListener("click", function () {
      if (!picked) return;
      var what = b.getAttribute("data-ins");
      var body = { what: what };
      if (what === "table") {
        body.rows = Math.max(1, Math.min(30, parseInt($("[data-ins-rows]").value, 10) || 2));
        body.cols = Math.max(1, Math.min(12, parseInt($("[data-ins-cols]").value, 10) || 2));
      }
      $("[data-insert]").open = false;
      if (what !== "hr") startTypeAhead();
      setOpsBusy(true);
      flushFor(pickSeq)
        .then(function () { return post("/insert", Object.assign({ k: picked.k, key: picked.key }, body)); })
        .then(function (d) {
          if (typeof d.v === "number") mine[d.v] = true;
          reselect = d.select;
          reselectType = what !== "hr";
        })
        .catch(function (err) { stopTypeAhead(); setOpsBusy(false); flash(err.message); });
    });
  });
  document.querySelectorAll("[data-op]").forEach(function (b) {
    b.addEventListener("click", function () { var d = $("[data-insert]"); if (d && d.contains(b)) d.open = false; });
  });
  document.addEventListener("mousedown", function (ev) {
    var d = $("[data-insert]");
    if (d && d.open && !d.contains(ev.target)) d.open = false;
  });

  // ── table rows and columns, for the cell picked (or something in it) ──
  document.querySelectorAll("[data-tbl]").forEach(function (b) {
    b.addEventListener("click", function () {
      if (!picked) return;
      var op = b.getAttribute("data-tbl");
      setOpsBusy(true);
      flushFor(pickSeq)
        .then(function () { return post("/table", { k: picked.k, key: picked.key, op: op }); })
        .then(function (d) {
          if (typeof d.v === "number") mine[d.v] = true;
          reselect = d.select;
        })
        .catch(function (err) { setOpsBusy(false); flash(err.message); });
    });
  });

  // ── properties (속성): by kind of element, as Namo's dialogs; only what was changed is sent ──
  var propsBox = $("[data-props]");
  var propsWas = null;
  function kindOf(el) {
    if (el.svg) return "svg"; // a part of a drawing: its colours
    if (el.tag === "img") return "img";
    if (el.tag === "a") return "a";
    if (el.tag === "ul" || el.tag === "ol") return "list";
    if (el.tag === "td" || el.tag === "th") return "cell";
    return "any";
  }
  function propValues() {
    var v = { style: {}, attrs: {}, tag: null, link: null };
    propsBox.querySelectorAll("[data-p]").forEach(function (f) {
      if (f.closest(".prop").hidden) return;
      var name = f.getAttribute("data-p");
      var none = propsBox.querySelector('[data-none="' + name + '"]');
      v.style[name] = none && none.checked ? "" : f.value.trim();
    });
    propsBox.querySelectorAll("[data-a]").forEach(function (f) { if (!f.closest(".prop").hidden) v.attrs[f.getAttribute("data-a")] = f.value; });
    var tag = propsBox.querySelector("[data-tag]");
    if (!tag.closest(".prop").hidden) v.tag = tag.value;
    var link = propsBox.querySelector("[data-link]");
    if (!link.closest(".prop").hidden) v.link = link.value.trim();
    return v;
  }
  function openProps() {
    if (!picked) return;
    var kind = kindOf(picked);
    var p = picked.props || {};
    propsBox.querySelectorAll(".prop").forEach(function (row) {
      var f = row.getAttribute("data-for");
      row.hidden = !(f === kind || (f === "any" && kind !== "img" && kind !== "svg"));
    });
    propsBox.querySelectorAll("[data-p]").forEach(function (f) {
      var name = f.getAttribute("data-p");
      var value = p[name] || "";
      var none = propsBox.querySelector('[data-none="' + name + '"]');
      if (none) {
        none.checked = !value;
        if (value) f.value = value;
        else if (/^#[0-9a-f]{6}$/i.test(p[name + "-now"] || "")) f.value = p[name + "-now"]; // (the colour it has now)
      } else if (f.tagName === "SELECT") {
        if (value && !Array.prototype.some.call(f.options, function (o) { return o.value === value; })) {
          var o = document.createElement("option");
          o.value = o.textContent = value;
          f.appendChild(o);
        }
        f.value = value;
      } else f.value = value;
    });
    propsBox.querySelector('[data-a="alt"]').value = p.alt || "";
    propsBox.querySelector('[data-a="href"]').value = p.href || "";
    propsBox.querySelector("[data-link]").value = p.link || "";
    propsBox.querySelector("[data-tag]").value = picked.tag === "ol" ? "ol" : "ul";
    propsWas = propValues();
    propsBox.hidden = false;
    var first = propsBox.querySelector(".prop:not([hidden]) select, .prop:not([hidden]) input");
    if (first) first.focus();
  }
  propsBox.querySelectorAll('input[type="color"]').forEach(function (f) {
    f.addEventListener("input", function () {
      var none = propsBox.querySelector('[data-none="' + f.getAttribute("data-p") + '"]');
      if (none) none.checked = false; // a colour chosen: no longer 없음
    });
  });
  $("[data-props-close]").addEventListener("click", function () { propsBox.hidden = true; });
  propsBox.addEventListener("submit", function (ev) {
    ev.preventDefault();
    if (!picked || !propsWas) return;
    var now = propValues();
    var body = { style: {}, attrs: {} };
    Object.keys(now.style).forEach(function (k) {
      if (now.style[k] !== propsWas.style[k]) body.style[k] = now.style[k] || null;
    });
    Object.keys(now.attrs).forEach(function (k) {
      if (now.attrs[k] !== propsWas.attrs[k]) body.attrs[k] = now.attrs[k] || null;
    });
    if (now.tag && now.tag !== propsWas.tag) body.tag = now.tag;
    if (now.link !== null && now.link !== propsWas.link) body.link = now.link;
    if (!Object.keys(body.style).length && !Object.keys(body.attrs).length && !body.tag && body.link == null) {
      propsBox.hidden = true;
      return;
    }
    setOpsBusy(true);
    flushFor(pickSeq)
      .then(function () { return post("/props", Object.assign({ k: picked.k, key: picked.key }, body)); })
      .then(function (d) {
        if (typeof d.v === "number") mine[d.v] = true;
        propsBox.hidden = true;
        if (d.changed) reselect = d.select;
        else setOpsBusy(false);
      })
      .catch(function (err) { setOpsBusy(false); flash(err.message); });
  });

  // ── the right-click menu (from the preview) ──
  var menu = $("[data-menu]");
  function showMenu(x, y) {
    if (!picked) return;
    var r = frame.getBoundingClientRect();
    menu.querySelector("[data-img-only]").hidden = !picked.img;
    menu.hidden = false;
    var left = Math.min(r.left + x, innerWidth - menu.offsetWidth - 8);
    var top = Math.min(r.top + y, innerHeight - menu.offsetHeight - 8);
    menu.style.left = Math.max(4, left) + "px";
    menu.style.top = Math.max(4, top) + "px";
    menu.querySelector("button").focus();
  }
  function hideMenu() { menu.hidden = true; }
  menu.querySelectorAll("[data-menu-do]").forEach(function (b) {
    b.addEventListener("click", function () {
      var what = b.getAttribute("data-menu-do");
      hideMenu();
      if (what === "props") return openProps();
      if (what === "ask") {
        if (window.hpeEditor.ask) return window.hpeEditor.ask(); // (the terminal, where there is one)
        text.focus();
        if (!text.value) text.placeholder = "이것(<" + (picked ? picked.tag : "") + ">)을 어떻게 고칠까요?";
        return;
      }
      var op = document.querySelector('[data-op="' + what + '"]');
      if (op) op.click();
    });
  });
  document.addEventListener("mousedown", function (ev) { if (!menu.hidden && !menu.contains(ev.target)) hideMenu(); });
  document.addEventListener("keydown", function (ev) { if (ev.key === "Escape" && !menu.hidden) hideMenu(); });
  window.addEventListener("blur", hideMenu);

  function shrink(file, done) {
    // big photos are made 1600px on the long side (PNG stays PNG, JPEG stays JPEG); GIF and WebP go as they are
    if (!/^image\/(png|jpeg)$/.test(file.type)) return done(file);
    var img = new Image();
    var url = URL.createObjectURL(file);
    img.onload = function () {
      URL.revokeObjectURL(url);
      var scale = Math.min(1, 1600 / Math.max(img.naturalWidth, img.naturalHeight));
      if (scale >= 1) return done(file);
      var c = document.createElement("canvas");
      c.width = Math.round(img.naturalWidth * scale);
      c.height = Math.round(img.naturalHeight * scale);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      c.toBlob(function (b) { done(b || file); }, file.type, 0.9);
    };
    img.onerror = function () { URL.revokeObjectURL(url); done(file); };
    img.src = url;
  }

  // ── buttons and the request box ───────────────────────────────────
  function step(kind) {
    // a version made elsewhere that the person has not seen yet is shown first, not taken back unseen (judged at the
    // click: closing the open text below draws it already)
    var unseen = latestV !== frameV;
    flush()
      .then(function () {
        if (unseen || latestV !== frameV) {
          toolbarNote("다른 곳에서 만든 새 판을 먼저 보여 드렸습니다 — " + (kind === "undo" ? "되돌리려면" : "다시 하려면") + " 한 번 더 누르세요.");
          return ensureDrawn();
        }
        return post("/" + kind);
      })
      .catch(function (e) { flash(e.message); });
  }
  $("[data-undo]").addEventListener("click", function () { step("undo"); });
  $("[data-redo]").addEventListener("click", function () { step("redo"); });
  // leaving the editor: 목록 saves first; a reload or closing the tab asks the browser to warn while something is unsaved
  $(".home-link").addEventListener("click", function (ev) {
    if (!dirty && !sourceDirty) return;
    ev.preventDefault();
    var href = this.href;
    flush().then(function () { location.href = href; }).catch(function (err) { flash(err.message); });
  });
  // a zip with several HTML files: another one is opened in this one's place (each keeps its own versions)
  if ($("[data-page]")) $("[data-page]").addEventListener("change", function () {
    var box = this, path = box.value;
    box.disabled = true;
    flush()
      .then(function () { return post("/page", { path: path }); })
      .then(function () { location.reload(); })
      .catch(function (err) { box.disabled = false; box.value = S.main; flash(err.message); });
  });
  window.addEventListener("beforeunload", function (ev) {
    if (!dirty && !sourceDirty) return;
    toFrame({ kind: "flush" }); // try anyway: the save may still reach the server before the page goes
    ev.preventDefault();
    ev.returnValue = "";
  });
  $("[data-download]").addEventListener("click", function (ev) {
    if (!dirty && !sourceDirty) return; // nothing pending: the link downloads as it is
    ev.preventDefault();
    var href = this.href;
    flush().then(function () { location.href = href; }).catch(function (err) { flash(err.message); });
  });
  $("[data-stop]").addEventListener("click", function () { post("/stop").catch(function (e) { flash(e.message); }); });
  // with no API key in, the request box and its button are off (the rest of the editor works). Only an API key is
  // kept or sent: anything else put in the field (a Claude login's token, say) stays there and is said to be wrong
  function apiKey() {
    var v = keyBox ? keyBox.value.trim() : "";
    return /^sk-ant-api\d{2}-[\w-]{20,300}$/.test(v) ? v : "";
  }
  function noKey() { return !!keyBox && !apiKey(); }
  var askHint = text.placeholder;
  var keyHelp = $("[data-key-help]");
  var keyHint = keyHelp && keyHelp.innerHTML;
  function keyState() {
    var off = noKey();
    var wrong = off && !!keyBox.value.trim();
    text.disabled = off;
    text.placeholder = off ? "위 칸에 API 키를 넣으면 요청을 보낼 수 있습니다" : askHint;
    $("[data-send]").disabled = off || running;
    keyBox.parentNode.classList.toggle("no-key", off);
    keyHelp.classList.toggle("bad", wrong);
    if (wrong) keyHelp.textContent = "API 키가 아닙니다 — sk-ant-api 로 시작하는 키를 넣어 주세요. Claude 구독 로그인 토큰은 쓸 수 없습니다.";
    else keyHelp.innerHTML = keyHint;
  }
  if (keyBox) {
    try { keyBox.value = localStorage.getItem(KEY_AT) || ""; } catch (e) {}
    keyBox.addEventListener("input", function () {
      var v = apiKey();
      try { if (v) localStorage.setItem(KEY_AT, v); else localStorage.removeItem(KEY_AT); } catch (e) {}
      keyState();
    });
    keyState();
  }
  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var body = text.value.trim();
    if (!body || running) return;
    if (noKey()) { keyBox.focus(); return; }
    setRunning(true);
    flush(!!picked)
      .catch(function (err) {
        if (!err.lostPick) throw err;
        flash("고른 요소를 지금 판에서 찾지 못해 요소 없이 보냅니다."); // the request still goes, without the pick
      })
      .then(function () { return post("/send", { text: body, model: modelBox.value, picked: pickedSent(), api_key: keyBox ? apiKey() : undefined }); })
      .then(function () { text.value = ""; })
      .catch(function (err) { setRunning(false); flash(err.message); });
  });
  text.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
      ev.preventDefault();
      form.requestSubmit();
    }
  });

  window.hpeEditor = { base: base, flush: flush, flash: flash, picked: pickedSent }; // (for terminal.js)

  // ── start ─────────────────────────────────────────────────────────
  replaying = true;
  past.forEach(render);
  replaying = false;
  applyState(S);
  var source = null;
  function listen() {
    source = new EventSource(base + "/events?after=" + lastN);
    source.onmessage = function (ev) { render(JSON.parse(ev.data)); };
    source.onerror = function () {
      source.close();
      setTimeout(listen, 2000); // reconnect from the last event seen
    };
  }
  listen();
  logBox.scrollTop = logBox.scrollHeight;
})();
