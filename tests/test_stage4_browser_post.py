"""A hidden non-persistent WKWebView and a real loopback POST receiver. No remote content."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl

import pytest
from test_errand import empty, home, inbox  # noqa: F401
from test_errand_kept import Live

HTML = """<!DOCTYPE html><meta charset=utf-8><title>Seats</title>
<form method=post action="/receiver"><table>
<tr><td>C4<td><input name="notes[]" aria-label="其他信息">
<tr><td>D8<td><input name="notes[]" aria-label="其他信息">
</table><label>城市<input name=city required></label><button>提交</button></form>
<script>
fetch('/signal').then(r=>r.text()).then(i=>{
    if (i) document.querySelectorAll('input')[Number(i)].value='inserted';
    fetch('/ack');
});
</script>"""


@pytest.mark.parametrize("changed", ["0", "1", ""])
def test_native_post_payload(tmp_path, home, changed):  # noqa: F811
    release, ack = threading.Event(), threading.Event()
    received = []

    class Receiver(BaseHTTPRequestHandler):
        def reply(self, content):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(content.encode())

        def do_GET(self):
            if self.path == "/signal":
                assert release.wait(20)
                self.reply(changed)
            elif self.path == "/ack":
                self.reply("ok")
                ack.set()
            else:
                self.reply(HTML)

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            received.append((self.path, parse_qsl(body, keep_blank_values=True)))
            self.reply("<h1>已收到</h1>")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    h = Live(tmp_path, home, f"{url} 城市填青岛", target=url)
    try:
        assert h.do("open", url=url)[0] == "allow"
        h.bind(**{h.ref('textbox "城市'): "entry", h.ref('button "提交'): "change"})
        assert h.put_in('textbox "城市', "青岛", "青岛")[0] == "allow"
        decision, review = h.pre("click", {"ref": h.ref('button "提交')})
        assert decision == "ask" and "青岛" in review and not received
        release.set()
        assert ack.wait(10)
        result = h.rpc("tools/call", {"name": "click", "arguments": h.updated})
        if changed:
            assert not received, received
            assert result["isError"] and result["content"][0]["text"] in {
                "页面变了，先 look 再来。",
                "页面上的内容和刚才给用户看的清单不一样了（用户自己改过，或者网页改的），再点一次。"
            }
        else:
            assert received == [("/receiver", [("notes[]", ""), ("notes[]", ""), ("city", "青岛")])]
            assert "已收到" in result["content"][0]["text"]
        assert sum(r["decision"] == "ask" for r in h.rows("gate.jsonl")) == 1
    finally:
        release.set()
        h.p.stdin.close()
        h.p.wait(15)
        server.shutdown()
        server.server_close()
