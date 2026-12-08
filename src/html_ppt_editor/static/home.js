// The list page: drop a file to upload it at once; delete a document after a confirmation.
(function () {
  "use strict";
  var drop = document.querySelector("[data-drop]");
  if (drop) {
    var input = drop.querySelector("input[type=file]");
    ["dragenter", "dragover"].forEach(function (t) {
      drop.addEventListener(t, function () { drop.classList.add("over"); });
    });
    ["dragleave", "drop"].forEach(function (t) {
      drop.addEventListener(t, function () { drop.classList.remove("over"); });
    });
    input.addEventListener("change", function () {
      if (input.files.length) drop.requestSubmit();
    });
  }
  document.querySelectorAll("[data-delete]").forEach(function (b) {
    b.addEventListener("click", function () {
      if (!confirm("'" + b.getAttribute("data-name") + "' 을(를) 지울까요? 판과 대화 기록도 함께 지워집니다.")) return;
      fetch("/docs/" + b.getAttribute("data-delete") + "/delete", { method: "POST" }).then(function (r) {
        if (r.ok) location.reload();
        else r.json().then(function (d) { alert(d.error || "지우지 못했습니다."); });
      });
    });
  });
})();
