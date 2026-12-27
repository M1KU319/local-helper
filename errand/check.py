"""办事结果核验。本机 Agent 解读目标、核对页和回执。宿主核验动作、来源和引用。

逐项结果、引用协议和失败重试参考 NVIDIA NOCA（Apache-2.0）。
普通浏览器只能证明已派发及看见的内容，无法签发网站受理凭据。
"""
from __future__ import annotations

import json
from collections.abc import Callable, Sequence

from local_helper.model_types import BadAnswer, ContextLimit, ModelUnavailable, Rejected, schema

DONE, UNDONE, LOOK = "办完了", "没办完", "要你看"
SAT, UNMET, UNKNOWN = "satisfied", "unmet", "unknown"
FIELDS, SAME, SUBMIT, CONFIRM = "fields", "same", "submit", "confirm"
OWN = {FIELDS: "每页必填的都填了", SAME: "核对页上的和填的一样", SUBMIT: "提交操作已派发", CONFIRM: "核实网站是否受理"}
TRIES, PAGES = 3, 40_000

NEEDS_VERSION = "needs-6"
NEEDS_SCHEMA = schema(needs={"type": "array", "items": {"type": "string"}}, submit={"type": "string", "enum": ["now", "later", "never"]}, submit_said={"type": "string"})

JUDGE_VERSION = "judge-2"

JUDGE_SCHEMA = schema(requirements={"type": "array", "items": schema(
    requirement_id={"type": "string"}, status={"type": "string", "enum": ["satisfied", "unmet", "unknown"]}, reason={"type": "string"},
    evidence={"type": "array", "items": schema(step_id={"type": "integer"}, observation_id={"type": "string"})})})

REPORT_VERSION = "report-2"
TEXT = {"type": "string"}
REPORT_SCHEMA = schema(
    step_id={"type": "integer"}, observation_id=TEXT,
    status={"type": "string", "enum": ["reported", "rejected", "draft", "pending", "unknown"]},
    quote=TEXT, number=TEXT, lines={"type": "array", "items": TEXT},
    review={"type": "array", "items": schema(fields={"type": "array", "items": TEXT}, observation_id=TEXT, quote=TEXT,
                                              status={"type": "string", "enum": [SAT, UNMET, UNKNOWN]})})

Ask = Callable[[str, dict, dict], dict]


def split(ask: Ask, said: list[str], changed: Sequence[tuple[str, list[tuple[str, str]]]] = ()) -> dict:
    """只从宿主提交的原话提取目标。表单操作记录不能替用户改主意。"""
    data = dict(said="\n".join(f"{n}. {s}" for n, s in enumerate(said, 1)),
                changed=[json.dumps(dict(field=label, history=history), ensure_ascii=False) for label, history in changed])
    for n in range(TRIES):
        try:
            ans = ask("verify_needs", data, NEEDS_SCHEMA)
        except BadAnswer as e:
            if n == TRIES - 1 or isinstance(e, Rejected):
                raise
            continue
        needs, when, quote = ans.get("needs"), ans.get("submit"), ans.get("submit_said")
        if not (isinstance(needs, list) and all(isinstance(x, str) for x in needs) and isinstance(quote, str)):
            continue
        quote = quote.strip("「」 ")
        if when in ("later", "never"):
            if not quote or not any(quote in text for text in said):
                continue
        elif when != "now" or quote:
            continue
        return {"submit": when != "never", "hold": [quote] if when == "later" else [], "no_submit": [quote] if when == "never" else [],
                "needs": list(dict.fromkeys(x.strip() for x in needs if x.strip()))}
    raise BadAnswer("要求或引用与本次输入不符")


def set_(r: dict, status: str, reason: str, evidence: list[dict] | None = None) -> None:
    r |= {"status": status if evidence or status != SAT else UNKNOWN, "reason": reason if evidence or status != SAT else f"{reason}，可是找不到存下来的那一页",
          "evidence": evidence or []}


def blank(seen: dict[str, dict]) -> dict[str, dict]:
    """必填、还空着的格。填过、网页上却读不出值的（blind，网页自己画的下拉）不算空着。"""
    return {k: s for k, s in seen.items() if s["required"] and not s["value"].strip() and not s.get("blind")}


def fields(seen: dict, filled: list[dict], pages: dict) -> dict:
    """提供可比对的控件和页次。选择列表可能只有操作记录。口令不交给模型。"""
    last = {p["page"]: p["n"] for p in sorted(pages.values(), key=lambda p: p["n"])}
    current = {f["key"]: f for f in filled}
    current.update({k: c for k, c in seen.items() if not c.get("blind")})
    out = {}
    for k, c in current.items():
        if c.get("veiled") or seen.get(k, {}).get("secret") or c["page"] not in last:
            continue
        if any(p["words"] and p["n"] > last[c["page"]] for p in pages.values()):
            out[f"k{len(out)+1}"] = {key: c.get(key) for key in ("label", "group", "role", "value")} | {"after": last[c["page"]]}
    return out


def observe(ask: Ask, said: list[str], actions: list[dict], pages: dict, controls: dict) -> dict:
    """把网页作为不受信资料。核对一次页面解读，只接受本次实际提供的逐字证据。"""
    shown, left = {}, PAGES
    for obs, p in sorted(pages.items(), key=lambda item: -item[1]["n"]):
        if p["words"]:
            if len(p["words"]) > left:
                raise BadAnswer("页面太长，无法完整核对")
            shown[obs] = p["words"]
            left -= len(p["words"])
    data = dict(said=said, actions={s["n"]: s["what"] for s in actions}, fields=controls, pages=shown)
    result = ask("verify_report", {"data": json.dumps(data, ensure_ascii=False)}, REPORT_SCHEMA)
    n, obs, status = result.get("step_id"), result.get("observation_id"), result.get("status")
    quote, number, lines = result.get("quote"), result.get("number"), result.get("lines")
    if (type(n) is not int or not all(isinstance(x, str) for x in (obs, quote, number))
            or not isinstance(lines, list) or not isinstance(result.get("review"), list)
            or status not in REPORT_SCHEMA["properties"]["status"]["enum"]):
        raise BadAnswer("网页核验结果格式不符")
    if n or obs or quote or number or lines or status != UNKNOWN:
        step = next((s for s in actions if s["n"] == n), None)
        if (not step or not step["origin"] or obs not in shown or pages[obs]["n"] < n or pages[obs].get("origin") != step["origin"]
                or any(n < s["n"] <= pages[obs]["n"] for s in actions)):
            raise BadAnswer("回执无法关联到这次派发")
        words = shown[obs]
        if not quote.strip() or quote not in words or any(not isinstance(line, str) or not line.strip() or line not in words for line in lines):
            raise BadAnswer("网页引用没有原文依据")
        if number and (status != "reported" or not number.isprintable() or not number.strip() or number not in words or number in [c["value"] for c in controls.values()]):
            raise BadAnswer("编号没有独立的页面来源")
    used = set()
    for row in result["review"]:
        if not isinstance(row, dict) or row.get("status") not in (SAT, UNMET, UNKNOWN):
            raise BadAnswer("核对结果无效")
        ids, o, text = row.get("fields"), row.get("observation_id"), row.get("quote")
        if (not isinstance(o, str) or o not in shown or not isinstance(text, str) or not text.strip() or text not in shown[o]
                or not isinstance(ids, list) or not ids):
            raise BadAnswer("核对页引用没有依据")
        for k in ids:
            if not isinstance(k, str) or k not in controls or k in used or pages[o]["n"] <= controls[k]["after"]:
                raise BadAnswer("核对项重复、缺失或引用了填写前的页面")
            used.add(k)
    return result


def audit(ask: Ask | None, needs: dict, said: list[str], steps: list[dict], pages: dict, st: dict) -> tuple[list[dict], dict]:
    """核验原生控件、浏览器派发和后续状态。网页和模型都无权签发受理凭据。"""
    reqs = []
    info = {"report": None, "why": [], "lines": []}

    def add(kind, status, reason, observations=()):
        r = {"text": OWN[kind], "by": "model" if kind == SAME else "program", "check": kind}
        set_(r, status, reason, [{"step": pages[o]["n"], "obs": o} for o in dict.fromkeys(observations)])
        reqs.append(r)

    seen = st.get("seen", {})
    controls = fields(seen, st.get("filled", []), pages)
    if seen:
        last = {p["page"]: o for o, p in sorted(pages.items(), key=lambda item: item[1]["n"])}
        walked = list(dict.fromkeys(c["page"] for c in seen.values()))
        if empty := blank(seen):
            names = [(f"〔{c['page']}〕" if len(walked) > 1 else "") + (f"{c['group']} / " if c["group"] else "")
                     + c["label"] + ("（要你自己填）" if c["secret"] else "") for c in empty.values()]
            add(FIELDS, UNMET, "还空着：" + "、".join(names))
        elif any(c["required"] and c.get("blind") for c in seen.values()):
            add(FIELDS, UNKNOWN, "必填控件无法回读")
        else:
            add(FIELDS, SAT, f"走过的 {len(walked)} 页上必填的都有值", [last[p] for p in walked] if last.keys() >= set(walked) else [])

    clicks = [s for s in steps if s["do"] == "click" and s["asked"] and not s["site"]]
    started = [s for s in clicks if s["dispatched"]]
    actions = [s for s in started if s["state"] in ("done", "unknown")]
    answer = {}
    if controls or (actions and any(p["words"] and p["n"] >= actions[0]["n"] for p in pages.values())):
        report = info["report"] = {"prompt": REPORT_VERSION, "answer": None, "error": None}
        if ask:
            try:
                answer = report["answer"] = observe(ask, said, actions, pages, controls)
            except (ModelUnavailable, BadAnswer, ContextLimit) as e:
                report["error"] = type(e).__name__
                info["why"].append("本机模型未能核对网页证据")
        if controls and not answer:
            add(SAME, UNKNOWN, "没有可验证的页面核对结果")
    if reviews := answer.get("review"):
        bad = [x for x in reviews if x["status"] != SAT]
        status = UNMET if any(x["status"] == UNMET for x in bad) else UNKNOWN if bad else SAT
        reason = "；".join(f"{x['observation_id']} 写着「{x['quote']}」，控件记录为" +
                         "、".join(f"「{controls[k]['group']} {controls[k]['label']}」{controls[k]['value']}" for k in x["fields"]) for x in bad)
        add(SAME, status, reason or f"核对页上的 {len(reviews)} 项与填写记录一致", [x["observation_id"] for x in reviews])

    if needs.get("submit") is True:
        action = next((s for s in actions if s["n"] == answer.get("step_id")), None)
        if action:
            obs = answer["observation_id"]
            status = answer["status"]
            draft = status == "draft"
            add(SUBMIT, UNMET if draft else SAT, f"第 {action['n']} 步{action['what']}已派发" + ("，页面显示仅保存了草稿" if draft else ""), [obs])
            label = {"reported": "页面声称已办理，网站受理情况未核实", "draft": "页面显示仅保存了草稿", "pending": "页面显示仍在处理",
                     "rejected": "页面显示未受理", UNKNOWN: "无法确定受理结果"}[status]
            number = f"，页面编号「{answer['number']}」" if answer["number"] else ""
            add(CONFIRM, UNMET if status in ("draft", "rejected") else UNKNOWN, f"{label}，{obs} 原文「{answer['quote']}」{number}", [obs])
            info["lines"] = answer["lines"]
            info["why"] += [f"之后第 {s['n']} 步{s['what']}可能改变结果" for s in actions if s["n"] > action["n"] and s["risky"]]
        elif started or any(s["state"] == "unknown" for s in clicks):
            add(SUBMIT, UNKNOWN, "有点击记录，无法确认是否已提交")
            add(CONFIRM, UNKNOWN, "缺少与派发对应的受理凭据")
        else:
            refused = [s for s in clicks if s["state"] == "refused"]
            reason = f"第 {refused[-1]['n']} 步{refused[-1]['what']}，你没点头" if refused else "没有成功派发的提交操作"
            add(SUBMIT, UNMET, reason)
            add(CONFIRM, UNMET, "还没交")
    elif started:
        info["why"].append("有已派发的操作，网站结果尚未核实")
    if started:
        info["why"].append("请核实网站记录，勿重复提交")
    info["why"] += [f"第 {s['n']} 步{s['what']}已派发，工具报错，无法确认网站状态" for s in started if s["state"] == "failed"]
    info["why"] += [f"第 {s['n']} 步{s['what']}未收到可验证的结果" for s in steps if s["state"] == "unknown" and s["do"] != "look"]
    reqs.extend({"text": t, "by": "model", "check": None, "status": None, "reason": None, "evidence": []} for t in needs.get("needs", []))
    return [{"id": f"r{n}", **r} for n, r in enumerate(reqs, 1)], info


def skip(reqs: list[dict], reason: str) -> None:
    for r in reqs:
        set_(r, UNKNOWN, reason)


def steps_text(steps: list[dict], pages: dict[str, dict], *, evidence: dict | None = None) -> tuple[str, str]:
    """给判的模型看的：每一步一行；存下来的整页网页，从最后一页往前放，一共 PAGES 字以内；最后一页自己就超了的，留开头。网页按不受信资料交给模型。"""
    end = {"failed": "（没做成：{note}）", "denied": "（程序拦下了，没做）", "refused": "（停下来问用户，他没点头，没做）", "unknown": "（不知道做成没有）"}
    lines = []
    for s in steps:
        p = pages.get(s["obs"]) if s["obs"] else None
        if evidence is not None and p and p["words"] is None:
            evidence[s["obs"]] = p
        tail = (f" → {s['obs']}" + ("" if p["words"] is not None else f"：{p['shown']}")) if p else end[s["state"]].format(note=s.get("note") or "")
        lines.append(f"{s['n']}. {s['what']}{tail}")
    whole, used = [], 0
    for p in sorted((p for p in pages.values() if p["words"] is not None), key=lambda p: -p["n"]):
        if used + len(p["shown"]) > PAGES and whole:
            whole.append("（更早的几页太长，没列出来）")
            break
        more = len(p["shown"]) - PAGES
        if evidence is not None and more <= 0:
            evidence[f"o{p['n']}"] = p
        whole.append(f"o{p['n']}（第 {p['n']} 步做完以后）：\n{p['shown'][:PAGES]}" + (f"\n（这一页太长，后面 {more} 字没列出来）" if more > 0 else ""))
        used += len(p["shown"])
    return "\n".join(lines), "\n\n".join(reversed(whole)) or "（没有）"


def problems(ans: dict, ids: list[str], steps: dict[int, dict], pages: dict[str, dict]) -> list[str]:
    """判的回答哪里不能用（NOCA 的 completion_errors：没判全、满足的没有证据、证据引不了）。空的就是能用。"""
    items = ans.get("requirements")
    if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
        return ["回答里要有 requirements，是一个列表，每条一个对象"]
    out, got = [], [x.get("requirement_id") for x in items]
    if not all(isinstance(i, str) for i in got):
        return ["要求编号必须是字符串"]
    out += [f"{i} 判了不止一次" for i in dict.fromkeys(i for i in got if got.count(i) > 1)]
    out += [f"少了 {i}" for i in ids if i not in got] + [f"没有 {i} 这一条" for i in dict.fromkeys(got) if i not in ids]
    for x in items:
        i, ev = x.get("requirement_id"), x.get("evidence")
        if x.get("status") not in (SAT, UNMET, UNKNOWN):
            out.append(f"{i} 的 status 只能写 satisfied、unmet、unknown")
        if not isinstance(x.get("reason"), str):
            out.append(f"{i} 要写 reason")
        if not isinstance(ev, list) or not all(isinstance(e, dict) for e in ev):
            out.append(f"{i} 的 evidence 要是一个列表，每处一个对象")
            continue
        if x.get("status") == SAT and not ev:
            out.append(f"{i} 判了 satisfied，没写 evidence")
        for e in ev:
            n, o = e.get("step_id"), e.get("observation_id")
            if not isinstance(n, int) or isinstance(n, bool) or not (isinstance(o, str) and o.startswith("o") and o[1:].isdecimal()):
                out.append(f"{i} 的 evidence 里 step_id 写数字，observation_id 写 o 几")
            elif n not in steps:
                out.append(f"{i} 引的第 {n} 步没有")
            elif steps[n]["state"] != "done":
                out.append(f"{i} 引的第 {n} 步没做成")
            elif o not in pages:
                out.append(f"{i} 引的 {o} 没有存下来")
            elif o != f"o{pages[o]['n']}" or steps.get(pages[o]["n"], {}).get("state") != "done":
                out.append(f"{i} 引的 {o} 与完成步骤不符")
            elif pages[o]["n"] < n:
                out.append(f"{i} 引的 {o} 在第 {n} 步之前，证明不了第 {n} 步")
    return out


def judge(ask: Ask, reqs: list[dict], steps: list[dict], pages: dict[str, dict]) -> dict:
    """本机模型不带工具逐条判 reqs（就地写上），程序查它的回答，不能用就把问题告诉它重答。返回 {prompt, tries, errors}；
    errors 是每次不能用的原因，判成了以后不再有用；最后还不能用的，reqs 都记成看不出，返回里多一个 failed。连不上是 ModelUnavailable，不收这一问是 Rejected。"""
    visible = {}
    lines, whole = steps_text(steps, pages, evidence=visible)
    data = dict(needs="\n".join(f"{r['id']}：{r['text']}" for r in reqs), steps=lines, pages=whole)
    by_n, errors, feedback = {s["n"]: s for s in steps}, [], None
    for n in range(1, TRIES + 1):
        try:
            ans = ask("verify_item", dict(data, feedback=feedback), JUDGE_SCHEMA)
            bad = problems(ans, [r["id"] for r in reqs], by_n, visible)
        except Rejected:
            raise
        except BadAnswer as e:
            ans, bad = None, [f"回答不是一个 JSON 对象（{str(e)[:200]}）"]
        if not bad:
            got = {x["requirement_id"]: x for x in ans["requirements"]}
            for r in reqs:
                x = got[r["id"]]
                set_(r, x["status"], x["reason"].strip(), [{"step": e["step_id"], "obs": e["observation_id"]} for e in x["evidence"]])
            return {"prompt": JUDGE_VERSION, "tries": n, "errors": errors}
        errors.append(bad)
        feedback = dict(answer=ans, errors=bad)
    skip(reqs, f"本机模型判了 {TRIES} 次，回答都不能用")
    return {"prompt": JUDGE_VERSION, "tries": TRIES, "errors": errors, "failed": True}


def conclude(reqs: list[dict], why: list[str]) -> dict:
    """死规矩。why：要求以外让人拿不准的（要求没拆成、有一步做没做成不知道、模型连不上……）。"""
    unmet, unknown = [r for r in reqs if r["status"] == UNMET], [r for r in reqs if r["status"] != SAT and r["status"] != UNMET]
    why = why + ([] if reqs else ["没有能查的要求"])
    verdict = UNDONE if unmet else LOOK if unknown or why else DONE
    return {"verdict": verdict, "missing": [r["text"] for r in unmet or unknown], "why": why}


def told(v: dict, reqs: list[dict], got: dict, guessed: list[str], yours: list[str], no_submit: list[str]) -> str:
    """给他看的话：第一行是结论。"""
    line = lambda r: f"{r['text']}（{r['reason']}）"          # noqa: E731
    unmet, unknown = [r for r in reqs if r["status"] == UNMET], [r for r in reqs if r["status"] not in (SAT, UNMET)]
    if v["verdict"] == DONE:
        out = ["办完了。"]
    elif v["verdict"] == UNDONE:
        # Show failures with direct page evidence before their consequences.
        unmet.sort(key=lambda r: not r["evidence"])
        out = ["没办完。差：" + "；".join(map(line, unmet))] + (["还看不出的：" + "；".join(map(line, unknown))] if unknown else [])
    else:
        out = ["要你看：" + "；".join([*map(line, unknown), *v["why"]])]
    if v["verdict"] == UNDONE and v["why"]:
        out.append("另外：" + "；".join(v["why"]))
    out += [f"没查交没交：你说过「{'」「'.join(no_submit)}」"] if no_submit else []
    out += ["网页原文（未核实）：", *(f"  · {x}" for x in got["lines"])] if got["lines"] else []
    out += [f"我猜的 {len(guessed)} 处：" + "、".join(guessed)] if guessed else []
    out += ["要你自己来的：" + "、".join(yours)] if yours else []
    return "\n".join(out)
