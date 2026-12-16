#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""缺陷待分诊：通知责任人选择 L1/L2；超过 4 小时未选自动按 L2 派发。"""
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.request


def load_env(path):
    try:
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except FileNotFoundError:
        pass


for _f in ("/opt/lf-orchestrator/env", "/opt/lf-notify/env"):
    load_env(_f)

BASE = os.environ.get("LF_BASE", "http://127.0.0.1:8090")
TOKEN = os.environ.get("LF_TOKEN", "")
STATE = "/opt/lf-orchestrator/triage-state.json"
PAGE = os.environ.get("LF_PAGE", "http://192.168.105.18:8090")
APPKEY = os.environ.get("DING_APPKEY", "")
APPSECRET = os.environ.get("DING_APPSECRET", "")
USERS_FILE = os.environ.get("DING_USERS", "/opt/lf-notify/ding-users.json")
TRIAGE_HOURS = 4


def api(path, method="GET", body=None):
    req = urllib.request.Request(BASE + path, method=method,
                                 headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]
    except Exception as e:  # 平台重启/网络抖动：本轮跳过，下一轮重试
        print("api error", path, e, file=sys.stderr)
        return 0, ""


_token = {"value": None, "exp": 0}


def ding_token():
    if _token["value"] and _token["exp"] > time.time():
        return _token["value"]
    body = json.dumps({"appKey": APPKEY, "appSecret": APPSECRET}).encode()
    req = urllib.request.Request("https://api.dingtalk.com/v1.0/oauth2/accessToken", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.loads(r.read().decode())
    if not d.get("accessToken"):
        raise RuntimeError(d)
    _token["value"] = d["accessToken"]
    _token["exp"] = time.time() + 7000
    return _token["value"]


def ding_direct(user_ids, text):
    body = json.dumps({"robotCode": APPKEY, "userIds": user_ids, "msgKey": "sampleMarkdown",
                       "msgParam": json.dumps({"title": "LoopForge 缺陷待分诊", "text": text}, ensure_ascii=False)}).encode()
    req = urllib.request.Request("https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend", data=body,
                                 headers={"Content-Type": "application/json", "x-acs-dingtalk-access-token": ding_token()})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.loads(r.read().decode())
    if d.get("invalidStaffIdList"):
        raise RuntimeError(d)
    return d


def send_logins(logins, text):
    try:
        users = json.load(open(USERS_FILE))
    except Exception:
        users = {}
    targets = []
    for l in logins:
        if users.get(l) and users[l] not in targets:
            targets.append(users[l])
    if not targets:
        print("no ding target", logins, file=sys.stderr)
        return False
    try:
        ding_direct(targets, text)
        print("sent triage", logins, flush=True)
        return True
    except Exception as e:
        print("ding send error", e, file=sys.stderr)
        return False


def parse_iso(value):
    try:
        return datetime.datetime.fromisoformat((value or "").replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}


def save_state(state):
    try:
        json.dump(state, open(STATE, "w"), ensure_ascii=False)
    except Exception as e:
        print("save state error", e, file=sys.stderr)


def platform_users():
    by_id = {}
    try:
        st, data = api("/api/users")
        if st == 200:
            items = data if isinstance(data, list) else data.get("items", [])
            for u in items:
                by_id[u.get("id")] = u
    except Exception:
        pass
    return by_id


def pending_text(issue, reporter, assignee):
    iid = issue.get("id") or ""
    num = issue.get("number") or iid.replace("iss-zt-", "")
    title = issue.get("title") or ""
    return (f"### 新缺陷待分诊（{TRIAGE_HOURS} 小时内有效）\n\n"
            f"**禅道**：#{num}\n\n**标题**：{title}\n\n"
            f"**提交人**：{reporter}\n\n**责任人**：{assignee}\n\n"
            f"请在 IDE 中执行（任一）：\n"
            f"  ide_triage_choose({json.dumps({'issueId': iid, 'mode': 'L1'}, ensure_ascii=False)})\n"
            f"  ide_triage_choose({json.dumps({'issueId': iid, 'mode': 'L2'}, ensure_ascii=False)})\n"
            f"或由项目组长代选。超过 {TRIAGE_HOURS} 小时未选择，将自动按 L2 标准流程派发。\n\n"
            f"L1 快修适用：文案、样式、显示类小改动（单仓库、≤2 文件、≤50 行）\n"
            f"L2 标准适用：涉及接口、数据、流程、权限、配置的改动")


def mark_timeout(issue, state, users, now):
    iid = issue.get("id")
    desc = issue.get("description") or ""
    note = ("\n\n## 待分诊超时（自动）\n\n"
            f"超过 {TRIAGE_HOURS} 小时未选择修复档位，已自动按 L2 标准流程派发。\n")
    if "待分诊超时（自动）" not in desc:
        desc += note
    body = {
        "id": iid, "projectId": issue.get("projectId"), "title": issue.get("title"),
        "description": desc, "status": "open", "priority": issue.get("priority") or "high",
        "workflowId": (issue.get("projectId") or "ssp") + "-bug-clarify",
        "assigneeUserId": issue.get("assigneeUserId") or 1,
        "branchLine": issue.get("branchLine") or "standard",
        "repositoryIds": issue.get("repositoryIds") or [],
        "baseBranch": issue.get("baseBranch") or "",
        "repositoryBranches": issue.get("repositoryBranches") or {},
        "fixMode": "L2",
        "triageAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    st, res = api("/api/issues", "PUT", body)
    if st != 200:
        print("timeout update failed", iid, st, str(res)[:120], file=sys.stderr)
        return False
    st_d, res_d = api(f"/api/issues/{iid}/dispatch", "POST", {"workflowId": body["workflowId"]})
    if st_d != 201:
        print("timeout dispatch first try failed", iid, st_d, str(res_d)[:120], file=sys.stderr)
        st_d, res_d = api(f"/api/issues/{iid}/dispatch", "POST", {"workflowId": body["workflowId"], "rerun": True})
    if st_d != 201:
        print("timeout dispatch failed", iid, st_d, str(res_d)[:120], file=sys.stderr)
        return False
    assignee = users.get(issue.get("assigneeUserId") or 0) or {}
    login = assignee.get("loginName") or ""
    text = (f"### 缺陷待分诊超时，已按 L2 派发\n\n**禅道**：#{issue.get('number')}\n\n"
            f"**标题**：{issue.get('title')}\n\n超过 {TRIAGE_HOURS} 小时未选择档位，"
            f"平台已自动按 L2 标准流程派发澄清段。")
    ok = send_logins([login, "caiyihua"], text)
    if not ok:
        print("timeout notify not delivered", iid, file=sys.stderr)
    print("triaged timeout", iid, "dispatch", st_d, flush=True)
    return True


def main():
    state = load_state()
    st, data = api("/api/issues?limit=200")
    if st != 200:
        print("issues fetch failed", st, file=sys.stderr)
        return 0
    items = data if isinstance(data, list) else (data.get("items") or [])
    users = platform_users()
    now = time.time()
    changed = False
    for issue in items:
        if (issue.get("kind") or "") != "bug":
            continue
        if (issue.get("status") or "") in ("closed", "cancelled", "done"):
            continue
        deadline = parse_iso(issue.get("triageDeadline"))
        if not deadline:
            continue
        if (issue.get("fixMode") or "").strip():
            continue
        iid = issue.get("id")
        if now >= deadline:
            if state.get("timeout:" + iid):
                continue
            if mark_timeout(issue, state, users, now):
                state["timeout:" + iid] = int(now)
                state.pop("notify:" + iid, None)
                changed = True
            continue
        if state.get("notify:" + iid):
            continue
        assignee = users.get(issue.get("assigneeUserId") or 0) or {}
        reporter = users.get(issue.get("reporterUserId") or 0) or {}
        text = pending_text(issue, reporter.get("chineseName") or reporter.get("loginName") or "—",
                            assignee.get("chineseName") or assignee.get("loginName") or "—")
        login = assignee.get("loginName") or ""
        ok = send_logins([login] if login else [], text)
        if not ok:
            ok = send_logins(["caiyihua"], text)
        if ok:
            state["notify:" + iid] = int(now)
            changed = True
        else:
            print("pending notify failed", iid, file=sys.stderr)
    if changed:
        save_state(state)
    print("done, triage notifications", sum(1 for k in state if k.startswith("notify:")), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
