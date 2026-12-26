"""Run the real browser tool against an in-memory DOM. No network, browser or model."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
URL = "https://forms.example.test/send?token=synthetic-secret"


@pytest.fixture
def browser(tmp_path):
    modules = tmp_path / ".qwen/browser-use/node_modules"
    for path, code in {
        "@qwen-code/browser-use/dist/index.js": "export const setupBrowserRuntime = () => ({browsers: {get: () => globalThis.browser}});",
        "@modelcontextprotocol/sdk/dist/esm/server/mcp.js": """
            export class McpServer {
              registerTool(name, schema, run) { globalThis.tools[name] = run; }
              connect() {}
            }""",
        "@modelcontextprotocol/sdk/dist/esm/server/stdio.js": "export class StdioServerTransport {}",
        "zod/index.js": "export const z = {string: () => z, enum: () => z, min: () => z, optional: () => z, describe: () => z};",
    }.items():
        target = modules / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(code)
        (target.parent / "package.json").write_text('{"type":"module"}')

    def run(after, override=False):
        node = shutil.which("node") or json.loads((ROOT / "errand/mcp.json").read_text())["mcpServers"]["errand"]["command"]
        out = subprocess.run([node, "--input-type=module"], input=SCENARIO, capture_output=True, text=True, cwd=ROOT,
                             env={"HOME": str(tmp_path), "ERRAND_RUN": str(tmp_path),
                                  "CASE": json.dumps(dict(action=URL, after=after, override=override))}, timeout=10)
        assert out.returncode == 0, out.stderr
        assert "synthetic-secret" not in out.stdout + out.stderr + (tmp_path / "state.json").read_text()
        return json.loads(out.stdout)
    return run


SCENARIO = r"""
import fs from 'node:fs';
import {execFileSync} from 'node:child_process';
const {action, after, override} = JSON.parse(process.env.CASE);
const url = 'https://page.example.test/form';
const attrs = override ? {formaction: 'send?token=synthetic-secret', formmethod: 'POST'} : {};
const button = {
  tagName: 'BUTTON', type: 'submit', innerText: 'Send',
  matches: () => true, closest: () => null, getRootNode: () => ({}),
  getAttribute: n => attrs[n] ?? null, querySelectorAll: () => [],
  ownerDocument: {baseURI: 'https://forms.example.test/', defaultView: {
    location: new URL(url), getComputedStyle: () => ({opacity: 1})
  }},
  getBoundingClientRect: () => ({width: 80, height: 30}),
  form: {action: override ? url : action, method: override ? 'get' : 'post',
         getAttribute: n => n === 'action' ? 'send?token=synthetic-secret' : 'post'},
  formAction: action, formMethod: 'post'
};
button.form.elements = [button];
let looks = 0, clicks = 0;
const tab = {
  url: () => url, goto() {}, title: () => 'Example',
  playwright: {
    evaluate() {},
    domSnapshot() {
      // This change happens during the last checklist refresh, after approval.
      if (++looks === 2) Object.assign(button.form, after);
      return '- button "Send" [ref=e1]';
    },
    locator: () => ({count: () => 1, evaluate: fn => fn(button), click: () => { clicks++; }})
  },
  getJsDialog: () => ({message: 'ok'})
};
globalThis.browser = {tabs: {list: () => [], new: () => tab}};
globalThis.tools = {};
await import('./errand/browser.mjs');
// The synthetic host grants the exact controls shown before the test changes the DOM.
function approve(tool,input,decision) {
  return JSON.parse(execFileSync('.venv/bin/python',['-c',`
import json,sys,os,time
from pathlib import Path
from errand import dispatch
run=Path(os.environ["ERRAND_RUN"])
tool,args,decision=json.load(sys.stdin)
if tool=='open':
    dispatch.begin(run,'host')
state=run/'state.json'
row=dict(tool=tool,input=args,decision=decision,id=tool,session='host',filled=0,t_ms=time.time_ns()//1_000_000)
updated=dispatch.issue(row,dispatch.context(run),json.loads(state.read_text()) if state.exists() else {})
with (run/'gate.jsonl').open('a') as f:
    print(json.dumps(row),file=f)
print(json.dumps(updated))
`],{input:JSON.stringify([tool,input,decision])}));
}
const opened = await tools.open(approve('open',{url},'allow'));
const {form} = JSON.parse(fs.readFileSync(process.env.ERRAND_RUN + '/state.json')).items.e1;
let message;
try { message = await tools.click(approve('click',{ref:'e1'},'ask')); } catch(e) { message = e.message; }
console.log(JSON.stringify({form, clicks, message, opened}));
process.exit(0);
"""


@pytest.mark.parametrize("override", [False, True])
def test_dom_resolved_action_and_submitter_override(browser, override):
    got = browser({}, override)
    assert got["form"] == {"host": "forms.example.test", "method": "post", "path": "/send"}
    assert got["clicks"] == 1


@pytest.mark.parametrize("after", [
    {"action": URL + "-changed"},
    {"action": URL.replace("https:", "http:")},
    {"action": URL.replace(".test/", ".test:8443/")},
    {"action": URL.replace("forms.", "other.")},
    {"method": "get"},
    {"action": "data:text/plain,example"},
    {"action": "invalid"},
])
def test_changed_or_unverifiable_destination_is_never_clicked(browser, after):
    got = browser(after)
    assert got["clicks"] == 0
    assert "页面变了" in got["message"] or "无法核验表单" in got["message"]
