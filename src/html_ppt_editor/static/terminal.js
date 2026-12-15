// Claude Code in the side panel (a server started with --terminal): the keys typed here go to it and its screen comes
// back, both over one web socket. The page adds one thing: with each Enter it saves what is typed in the preview and
// tells the server which element is picked, so "이거" in a request is that element (terminal.py: begin_turn).
(function () {
  "use strict";
  var editor = window.hpeEditor;
  var box = document.querySelector("[data-terminal]");
  var note = document.querySelector("[data-terminal-note]");
  var term = new Terminal({
    fontFamily: '"D2Coding", "Cascadia Mono", Consolas, "SF Mono", Menlo, "DejaVu Sans Mono", monospace',
    fontSize: 13,
    scrollback: 5000,
    cursorBlink: true,
    theme: { background: "#1b1f24", foreground: "#e6e9ed", cursor: "#7cc4ea", selectionBackground: "#3a5a70" },
    linkHandler: { activate: function (ev, uri) { openLink(uri); } },
  });
  var fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  term.loadAddon(new WebLinksAddon.WebLinksAddon(function (ev, uri) { openLink(uri); }));
  term.open(box);

  function openLink(uri) {
    if (/^https:\/\//.test(uri)) window.open(uri, "_blank", "noopener");
  }

  // what Claude Code copies (its sign-in address with "c", /copy) goes to the browser's clipboard; reading it is not offered
  term.parser.registerOscHandler(52, function (data) {
    var body = data.slice(data.indexOf(";") + 1);
    if (body === "?" || !navigator.clipboard) return true;
    try {
      var bytes = Uint8Array.from(atob(body), function (c) { return c.charCodeAt(0); });
      navigator.clipboard.writeText(new TextDecoder().decode(bytes)).catch(function () {});
    } catch (e) {}
    return true;
  });

  var socket = null;
  var wait = 500;
  function send(message) {
    if (socket && socket.readyState === 1) socket.send(JSON.stringify(message));
  }
  function size() { return { t: "size", cols: term.cols, rows: term.rows }; }
  function connect() {
    socket = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + editor.base + "/terminal");
    socket.binaryType = "arraybuffer";
    socket.onopen = function () {
      wait = 500;
      note.hidden = true;
      term.reset(); // (the server sends the screen so far again)
      fit.fit();
      send(size());
    };
    socket.onmessage = function (ev) { term.write(new Uint8Array(ev.data)); };
    socket.onclose = function () {
      note.hidden = false;
      setTimeout(connect, wait);
      wait = Math.min(wait * 2, 8000);
    };
  }

  // keys go out in order; one with Enter in it waits for the preview's save, and the pick goes just before it
  var last = Promise.resolve();
  term.onData(function (data) {
    last = last.then(function () {
      if (data.indexOf("\r") < 0) return send({ t: "keys", d: data });
      return editor.flush(!!editor.picked()).catch(function (err) { editor.flash(err.message); }).then(function () {
        var el = editor.picked();
        send({ t: "pick", picked: el ? { k: el.k, key: el.key } : null });
        send({ t: "keys", d: data });
      });
    });
  });
  term.attachCustomKeyEventHandler(function (ev) {
    if (ev.key === "Enter" && ev.shiftKey && !ev.isComposing) { // a new line in the request, as Claude Code's own terminal setup has it
      if (ev.type === "keydown") send({ t: "keys", d: "\x1b\r" });
      ev.preventDefault();
      return false;
    }
    if (ev.ctrlKey && !ev.shiftKey && (ev.key === "c" || ev.key === "C") && term.hasSelection()) return false; // copy, not stop
    if (ev.ctrlKey && !ev.shiftKey && (ev.key === "v" || ev.key === "V")) return false; // the browser's paste
    return true;
  });
  term.onResize(function () { send(size()); });
  new ResizeObserver(function () { fit.fit(); }).observe(box);

  editor.ask = function () { term.focus(); };
  window.hpeTerminal = term; // (for checks)
  connect();
})();
