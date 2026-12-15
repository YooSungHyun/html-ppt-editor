"""A maker of made-up files that unpack themselves (what html_ppt_editor/bundle.py reads), for the tests and ui_check."""

import base64
import gzip
import json

LOADER = """<script>
document.addEventListener('DOMContentLoaded', async function () {
  var read = function (n) { return JSON.parse(document.querySelector('script[type="__bundler/' + n + '"]').textContent); };
  var files = read('manifest'), page = read('template'), at = {};
  for (var id of Object.keys(files)) {
    var f = files[id], body = Uint8Array.from(atob(f.data), function (c) { return c.charCodeAt(0); });
    if (f.compressed) body = await new Response(new Blob([body]).stream().pipeThrough(new DecompressionStream('gzip'))).blob();
    at[id] = /^font/.test(f.mime) ? 'data:' + f.mime + ';base64,' + f.data : URL.createObjectURL(new Blob([body], { type: f.mime }));
    page = page.split(id).join(at[id]);
  }
  window.__resources = {};
  read('ext_resources').forEach(function (r) { window.__resources[r.id] = at[r.uuid]; });
  page = page.replace(/\\s+(integrity|crossorigin)="[^"]*"/g, '');
  document.documentElement.replaceWith(new DOMParser().parseFromString(page, 'text/html').documentElement);
  for (var old of Array.from(document.scripts)) {
    var s = document.createElement('script');
    for (var a of old.attributes) s.setAttribute(a.name, a.value);
    s.textContent = old.textContent;
    var loaded = s.src ? new Promise(function (r) { s.onload = s.onerror = r; }) : null;
    old.replaceWith(s);
    await loaded;
  }
});
</script>"""


def make_bundle(
    page: str, files: dict[str, tuple[str, bytes, bool]], resources=(), frames=(), close="<\\/"
) -> str:
    """A page packed in one file that unpacks itself, the way bundle.py knows them (the loader is a short one of our
    own). files: uuid → (MIME type, content, gzipped?)."""
    manifest = {
        uuid: {
            "mime": mime,
            "compressed": zipped,
            "data": base64.b64encode(gzip.compress(data, mtime=0) if zipped else data).decode(),
        }
        for uuid, (mime, data, zipped) in files.items()
    }
    blocks = {
        "manifest": json.dumps(manifest),
        "ext_resources": json.dumps([{"id": i, "uuid": u} for i, u in resources]),
        "page_order": json.dumps(list(frames)),
        "template": json.dumps(page, ensure_ascii=False).replace("</", close),
    }
    scripts = "".join(f'\n  <script type="__bundler/{n}">\n{body}\n  </script>' for n, body in blocks.items())
    return (
        '<!DOCTYPE html>\n<html>\n<head>\n  <meta charset="utf-8">\n  <title>묶음</title>\n</head>\n<body>\n'
        f'  <div id="__bundler_loading">Unpacking...</div>\n  {LOADER}{scripts}\n</body>\n</html>\n'
    )
