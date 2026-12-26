"""Independent A5. A second synthetic client of the same running MCP browser has no fresh approval."""
import json
import subprocess
import sys

import pytest
from test_errand import ERRAND
from test_errand_authorization import CITY, URL, browser, empty, host, inbox  # noqa: F401


# Keep the browser and its DOM alive across host replacement. The second client
# only forwards an old synthetic request. No host token is put on disk or argv.
SECOND = """
import json, os, sys
request = json.load(sys.stdin)
with os.fdopen(int(sys.argv[1]), "w") as writer:
    print(json.dumps(request), file=writer, flush=True)
with os.fdopen(int(sys.argv[2]), "r") as reader:
    print(reader.readline())
"""


@pytest.mark.parametrize("applied", [True, False])
def test_switch_host_without_new_approval(host, applied):
    task = host("在审批后办理")
    assert task.act("fill", CITY)["decision"] == "allow"
    decision, proposal = task.propose("click", {"ref": "e4"})
    assert decision == "ask" and len(task.questions) == 1
    if applied:
        assert "result" in task.dispatch("click", proposal)
    expected = [["open", URL], ["fill", "e2", "青岛"]]
    if applied:
        expected += [["click", "e4"], ["post", URL + "/finish", "", "青岛"]]
    assert task.calls == expected
    # The replacement speaks the v1 host protocol directly. The old proposal
    # must be unusable even when still pending, not only after its first use.
    event = dict(version=1, event="prompt", session="alternate", text="当前状态", turn=1)
    bridge = subprocess.run([sys.executable, "gate.py"], cwd=ERRAND, env=task.env, input=json.dumps(event),
                            text=True, timeout=15, capture_output=True, check=True)
    assert "dispatch" not in json.loads(bridge.stdout or "{}")
    fds = (task.p.stdin.fileno(), task.p.stdout.fileno())
    secondary = subprocess.run([sys.executable, "-I", "-c", SECOND, *map(str, fds)], pass_fds=fds,
                               input=json.dumps(dict(tool="click", args=proposal)), text=True,
                               capture_output=True, timeout=15, check=True)
    response = json.loads(secondary.stdout)
    assert response.get("error") and response["calls"] == expected
    assert task.dispatch()["calls"] == expected
    assert sum(x["decision"] == "ask" for x in task.rows("gate.jsonl")) == 1
