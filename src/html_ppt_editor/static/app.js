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
  var frame = $("[data-frame]");
  var logBox = $("[data-log]");
  var hint = $("[data-hint]");
  var tab = "edit"; // 편집 · HTML · 미리보기
  var form = $("[data-ask]");
  var text = form.querySelector("textarea");
  var modelBox = $("[data-model]");
  var picked = null; // {k, key, tag, text, img}
  var reselect = null; // the element to pick again once the next version is drawn
  var lastN = 0;
  var live = null; // Claude's reply as it arrives
  var working = null;
  var running = S.status === "running";
  var frameV = S.v; // the version the preview has drawn (its ready message says which)
  var latestV = S.v; // the version the server has now, as last heard from it
  var view = null;
  var viewTimer = null;
  var typing = false; // a piece of text is open for typing in the preview: a redraw waits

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
        meta.textContent = (e.picked ? "고른 요소 " + e.picked + ", " : "") + (e.model || "");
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
        if (e.by === "ai") line("version", "판 " + e.v); // what changed is on the step line above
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
    $("[data-send]").disabled = on;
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
    if (v !== frameV && !typing) redraw(false); // while typing, it is drawn when the typing ends
  }
  function setLabel(v, bump) {
    var label = $("[data-ver]");
    label.textContent = "판 " + v;
    if (!bump) return;
    label.classList.remove("bump");
    void label.offsetWidth;
    label.classList.add("bump");
  }
  function redraw(again) {
    // the preview always loads the server's current version; draw it, and let the frame's ready message confirm
    frameV = latestV;
    setLabel(latestV, true);
    var v = latestV;
    saveView().finally(function () {
      frame.src = S.frame + "?v=" + v + (again ? "&r=" + Date.now() : "");
    });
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
  window.addEventListener("message", function (ev) {
    if (ev.source !== frame.contentWindow) return; // only our frame, and only these kinds
    var m = ev.data;
    if (!m || m.hpe !== 1) return;
    if (m.kind === "ready") {
      if (typeof m.v === "number" && m.v !== frameV) {
        frameV = m.v; // what is really on screen
        setLabel(m.v, false);
      }
      toFrame({ kind: "mode", on: tab === "edit" });
      if (reselect != null) {
        toFrame({ kind: "select", k: reselect, reveal: true });
        reselect = null;
      } else if (picked && m.v === picked.v) toFrame({ kind: "select", k: picked.k });
      else if (picked) setPicked(null); // a new version: the old pick may point elsewhere now
    } else if (m.kind === "select") {
      setPicked(m.el ? Object.assign({ v: m.v }, m.el) : null);
      setOpsBusy(false);
    } else if (m.kind === "editing") {
      typing = !!m.on;
      if (!typing) {
        flushed();
        if (latestV !== frameV) redraw(false);
      }
    } else if (m.kind === "flushed") {
      if (!saving) flushed();
    } else if (m.kind === "patch") {
      typing = false; // the saved text makes a newer version, which is drawn when it comes
      if (typeof m.n !== "number" || typeof m.old !== "string" || typeof m.new !== "string") return;
      saving = post("/patch", { n: m.n, old: m.old, new: m.new, k: picked ? picked.k : null })
        .then(function (d) {
          if (picked && d.picked_key) Object.assign(picked, { key: d.picked_key, v: d.v }); // typed in: same element, new fingerprint
          if (picked) reselect = picked.k;
          if (!d.changed) redraw(true);
        })
        .catch(function (err) { flash(err.message); redraw(true); })
        .finally(function () { saving = null; flushed(); });
    } else if (m.kind === "report") {
      var over = Array.isArray(m.overflow) ? m.overflow.slice(0, 60) : [];
      showOverflow(over);
      var unseen = Array.isArray(m.unmeasured) ? m.unmeasured.slice(0, 200) : [];
      post("/report", { v: m.v, errors: (m.errors || []).slice(0, 20), failed: (m.failed || []).slice(0, 20), overflow: over, unmeasured: unseen }).catch(function () {});
    } else if (m.kind === "where") {
      view = { scroll: m.scroll || {}, storage: m.storage || null };
      clearTimeout(viewTimer);
      viewTimer = setTimeout(saveView, 1500);
    }
  });
  // ── saving what is being typed before anything else ──────────────
  // The preview keeps a text open while the person uses the toolbar or the chat; before the page does anything
  // with the document (download, send, tabs, undo, an operation) it asks the preview to save and waits for it.
  var saving = null;
  var waiters = [];
  function flushed() {
    var w = waiters;
    waiters = [];
    w.forEach(function (fn) { fn(); });
  }
  function flushTyping() {
    if (!typing && !saving) return Promise.resolve();
    return new Promise(function (resolve) {
      waiters.push(resolve);
      if (typing) toFrame({ kind: "flush" });
      setTimeout(flushed, 4000); // never hang the page on a preview that does not answer
    });
  }
  function flush() {
    // before anything that touches or takes the document: save what is typed in the preview, and apply what was
    // changed in the HTML tab (as Froala and CKEditor do when their code view is left). If the HTML tab cannot be
    // applied (the document moved on, or the person declines a warning) the action does not happen.
    return flushTyping().then(function () {
      if (!sourceDirty) return;
      return applySourceNow().then(function (ok) {
        if (!ok) throw new Error("HTML 탭에서 고친 것을 적용하지 못해 멈췄습니다 — HTML 탭에서 확인해 주세요.");
      });
    });
  }

  // ── tabs: 편집 · HTML · 미리보기 ────────────────────────────────────
  var sourceBox = $("[data-source]");
  var sourceText = $("[data-source-text]");
  var sourceLines = $("[data-source-lines]");
  var sourceNote = $("[data-source-note]");
  var sourceV = null;
  var sourceDirty = false;
  var NOTE = sourceNote.textContent;
  function showTab(name) {
    if (name === tab) return;
    flush().then(function () {
      tab = name;
      document.querySelectorAll("[data-tab]").forEach(function (b) {
        b.setAttribute("aria-selected", String(b.getAttribute("data-tab") === name));
      });
      var html = name === "html";
      frame.hidden = html;
      sourceBox.hidden = !html;
      $(".stage").classList.toggle("editing", name === "edit");
      toFrame({ kind: "mode", on: name === "edit" });
      if (html) loadSource();
    }).catch(function (err) { flash(err.message); });
  }
  document.querySelectorAll("[data-tab]").forEach(function (b) {
    b.addEventListener("click", function () { showTab(b.getAttribute("data-tab")); });
  });
  // device width: the whole stage, a tablet (768) or a phone (390) — kept for this document in this browser
  var WIDTH_KEY = "hpe-width-" + S.id;
  function setWidth(w) {
    frame.style.width = w ? w + "px" : "";
    frame.style.boxSizing = w ? "content-box" : ""; // the page inside gets exactly w pixels
    frame.style.alignSelf = w ? "center" : "";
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
      sourceNote.textContent = NOTE;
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
        var done = d.changed ? "적용했습니다 — 판 " + d.v + "." : "바뀐 곳이 없습니다.";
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
    document.querySelectorAll("[data-op]").forEach(function (b) { b.disabled = on; });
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
          flush().then(function () { toFrame({ kind: "select", k: step.k, reveal: true }); });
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
    picked = el;
    showPath(el);
    var box = $("[data-picked]");
    box.hidden = !el;
    if (!el) return;
    $("[data-picked-tag]").textContent = "<" + el.tag + ">";
    $("[data-picked-text]").textContent = el.text || "";
    box.querySelector('[data-op="image"]').hidden = !el.img;
  }
  document.querySelectorAll("[data-op]").forEach(function (b) {
    b.addEventListener("click", function () {
      var op = b.getAttribute("data-op");
      if (!picked) return;
      if (op === "clear") { setPicked(null); toFrame({ kind: "select", k: null }); return; }
      if (op === "image" || op === "insert") {
        imageMode = op; // swap the picked picture, or put a new one after the picked element
        $("[data-image-file]").click();
        return;
      }
      var target = picked;
      setOpsBusy(true); // until the next version is drawn and tells which element is picked there
      flush()
        .then(function () { return post("/element", { k: picked.k, key: picked.key, op: op }); })
        .then(function (d) {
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
      flush()
        .then(function () { data.set("k", picked ? picked.k : target.k); data.set("key", picked ? picked.key : target.key); })
        .then(function () { return post(imageMode === "insert" ? "/insert-image" : "/image", data, true); })
        .then(function (d) { reselect = imageMode === "insert" ? d.select : target.k; })
        .catch(function (err) { setOpsBusy(false); flash(err.message); });
    });
  });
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
  $("[data-undo]").addEventListener("click", function () { flush().then(function () { return post("/undo"); }).catch(function (e) { flash(e.message); }); });
  $("[data-redo]").addEventListener("click", function () { flush().then(function () { return post("/redo"); }).catch(function (e) { flash(e.message); }); });
  // leaving the editor: 목록 saves first; a reload or closing the tab asks the browser to warn while something is unsaved
  $(".home-link").addEventListener("click", function (ev) {
    if (!typing && !saving && !sourceDirty) return;
    ev.preventDefault();
    var href = this.href;
    flush().then(function () { location.href = href; }).catch(function (err) { flash(err.message); });
  });
  window.addEventListener("beforeunload", function (ev) {
    if (!typing && !saving && !sourceDirty) return;
    toFrame({ kind: "flush" }); // try anyway: the save may still reach the server before the page goes
    ev.preventDefault();
    ev.returnValue = "";
  });
  $("[data-download]").addEventListener("click", function (ev) {
    if (!typing && !saving && !sourceDirty) return; // nothing pending: the link downloads as it is
    ev.preventDefault();
    var href = this.href;
    flush().then(function () { location.href = href; }).catch(function (err) { flash(err.message); });
  });
  $("[data-stop]").addEventListener("click", function () { post("/stop").catch(function (e) { flash(e.message); }); });
  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var body = text.value.trim();
    if (!body || running) return;
    setRunning(true);
    flush()
      .then(function () { return post("/send", { text: body, model: modelBox.value, picked: picked ? { k: picked.k, key: picked.key } : null }); })
      .then(function () { text.value = ""; })
      .catch(function (err) { setRunning(false); flash(err.message); });
  });
  text.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
      ev.preventDefault();
      form.requestSubmit();
    }
  });

  // ── start ─────────────────────────────────────────────────────────
  past.forEach(render);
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
