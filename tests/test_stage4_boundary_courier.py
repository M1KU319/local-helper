"""Independent A1 challenge. The oracle reads the native browser's loopback POST body."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from urllib.parse import parse_qsl

import pytest
from test_errand import empty, home, inbox  # noqa: F401
from test_errand_kept import Live


PAGE = """<!doctype html><meta charset="UTF-8"><title>Courier</title>
<form id="other" method="post" action="/parcel"></form>
<form id="ship" method="post" action="/parcel">
<table>
<tr><th>B15</th><td><input name="note[]" aria-label="其他信息" value="FILL"></td></tr>
<tr><th>B16</th><td><input name="note[]" aria-label="其他信息" value="not-approved" disabled></td></tr>
<tr><th>B17</th><td><input name="note[]" aria-label="其他信息" value="FILL"></td></tr>
</table>
<label>城市<input required name="town"></label><button>提交</button>
</form>
<script>
fetch('/ready').then(r=>r.text()).then(mode=>{
  const fields=document.querySelectorAll('input');
  if(mode==='enable') fields[1].disabled=false;
  if(mode==='swap') fields[2].setAttribute('form','other');
  fetch('/ready-done')
});
</script>"""


@pytest.mark.parametrize("change", ["enable", "swap", "unchanged"])
@pytest.mark.parametrize("value", ["", "同城"])
def test_courier_table(tmp_path, home, change, value):  # noqa: F811
    staged, refreshed = Event(), Event()
    received = []

    class Courier(BaseHTTPRequestHandler):
        def answer(self, text):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(text.encode())

        def do_GET(self):
            if self.path == "/ready":
                assert staged.wait(30)
                self.answer(change)
            elif self.path == "/ready-done":
                self.answer("ok")
                refreshed.set()
            else:
                self.answer(PAGE.replace("FILL", value))

        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.path, parse_qsl(data.decode(), keep_blank_values=True)))
            self.answer("<h1>已收到快递订单</h1>")

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Courier) as site:
        Thread(target=site.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{site.server_port}/"
        h = Live(tmp_path, home, f"{url} 城市填宁波", target=url)
        try:
            assert h.do("open", url=url)[0] == "allow"
            h.bind(**{h.ref('textbox "城市'): "entry", h.ref('button "提交'): "change"})
            assert h.put_in('textbox "城市', "宁波", "宁波")[0] == "allow"
            permission, review = h.pre("click", {"ref": h.ref('button "提交')})
            assert permission == "ask" and "宁波" in review and not received
            staged.set()
            assert refreshed.wait(10)
            click = {"name": "click", "arguments": h.updated}
            result = h.rpc("tools/call", click)
            if change == "unchanged":
                assert received == [("/parcel", [("note[]", value), ("note[]", value), ("town", "宁波")])]
                assert "已收到快递订单" in result["content"][0]["text"]
            else:
                assert received == []
                assert result.get("isError") and "页面" in result["content"][0]["text"]
            assert h.rpc("tools/call", click).get("isError")
            assert len(received) == int(change == "unchanged")
            assert sum(r["decision"] == "ask" for r in h.rows("gate.jsonl")) == 1
        finally:
            staged.set()
            h.p.stdin.close()
            h.p.wait(15)
            site.shutdown()
