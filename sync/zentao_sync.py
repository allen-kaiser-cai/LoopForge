#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从禅道同步 Bug / 需求到 LoopForge，责任人取禅道创建者(openedBy)。

用法：
  python3 zentao_sync.py --kind bug --product 16 --dry-run
  python3 zentao_sync.py --kind bug --product 16 --limit 5
"""
import argparse, json, os, re, sys, urllib.request, urllib.error

ZT_BASE = os.environ.get("ZT_BASE", "http://zentao.inter.wcansoft.com")
ZT_ACCOUNT = os.environ.get("ZT_ACCOUNT", "")
ZT_PASSWORD = os.environ.get("ZT_PASSWORD", "")
LF_BASE = os.environ.get("LF_BASE", "http://127.0.0.1:8090")
LF_TOKEN = os.environ.get("LF_TOKEN", "")
# 禅道产品 → 平台项目与仓库映射
PRODUCT_MAP = {
    "15": {"projectId": "ssp", "repositoryId": "repo-1795168336065336888"},
    "16": {"projectId": "erp", "repositoryId": "repo-1794980170097751605"},
}

def zt_token():
    body = json.dumps({"account": ZT_ACCOUNT, "password": ZT_PASSWORD}).encode()
    req = urllib.request.Request(ZT_BASE + "/api.php/v1/tokens", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())["token"]

def zt_get(token, path):
    req = urllib.request.Request(ZT_BASE + path, headers={"token": token})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())

def lf(method, path, body=None):
    req = urllib.request.Request(LF_BASE + path, method=method,
                                 headers={"Authorization": "Bearer " + LF_TOKEN,
                                          "Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]

def plain(html):
    h = re.sub(r"<br\s*/?>", "\n", html or "")
    h = re.sub(r"</p>", "\n", h)
    h = re.sub(r"<[^>]+>", "", h)
    for a, b in [("&gt;", ">"), ("&lt;", "<"), ("&amp;", "&"), ("&nbsp;", " ")]:
        h = h.replace(a, b)
    return re.sub(r"\n{3,}", "\n\n", h).strip()

def user_map():
    st, res = lf("GET", "/api/users")
    users = json.loads(res) if st == 200 else []
    by_login = {}
    for u in users:
        login = (u.get("loginName") or "").strip().lower()
        if login:
            by_login[login] = u
    return by_login

def match_user(by_login, account):
    return by_login.get((account or "").strip().lower())

def fetch_items(token, kind, product, limit):
    items = []
    page = 1
    while True:
        if kind == "bug":
            d = zt_get(token, f"/api.php/v1/products/{product}/bugs?page={page}&limit=100")
            rows = d.get("bugs") or []
        else:
            d = zt_get(token, f"/api.php/v1/products/{product}/stories?page={page}&limit=100")
            rows = d.get("stories") or []
        items.extend(rows)
        total = d.get("total") or 0
        if page * 100 >= total or not rows or (limit and len(items) >= limit):
            break
        page += 1
    return items[:limit] if limit else items

def existing_markers(project_id):
    st, res = lf("GET", f"/api/issues?projectId={project_id}")
    issues = json.loads(res) if st == 200 else []
    if isinstance(issues, dict):
        issues = issues.get("items") or []
    found = set()
    for i in issues:
        m = re.search(r"\[禅道#(\d+)\]", i.get("title") or "")
        if m:
            found.add(m.group(1))
    return found

FRONTEND_HINTS = ["页面", "弹窗", "按钮", "样式", "布局", "白屏", "显示", "换行", "溢出", "下拉", "标签", "前端", "界面", "截图"]
BACKEND_HINTS = ["接口", "报错", "异常", "库存", "金额", "计算", "数据", "定时", "任务", "审批", "单据", "日志", "traceId", "数据库"]

def classify_bug(item):
    """按标题+步骤+附件类型判断前后端，返回 (类型, 依据, 置信度)。"""
    text = f"{item.get('title') or ''} {item.get('steps') or ''}"
    front = [k for k in FRONTEND_HINTS if k in text]
    back = [k for k in BACKEND_HINTS if k in text]
    has_image = bool(item.get("files"))
    score_f = len(front) + (2 if has_image else 0)
    score_b = len(back)
    if score_b > score_f:
        return "后端", "命中后端关键词：" + "、".join(back[:4]), "中" if score_b >= 2 else "低"
    if score_f > score_b:
        return "前端", "命中前端关键词：" + "、".join(front[:4]) + ("，且带截图" if has_image else ""), "中" if score_f >= 3 else "低"
    return "未判定", "前后端关键词数量相当，需人工确认", "低"

def description(item, kind):
    who = (item.get("openedBy") or {})
    assigned = (item.get("assignedTo") or {})
    kind_name = "Bug" if kind == "bug" else "需求"
    lines = [
        "## 禅道来源", "",
        f"- {kind_name}：#{item.get('id')} {item.get('title')}",
        f"- 产品：{item.get('product')} ｜ 模块：{item.get('module')}",
        f"- 状态：{item.get('status')} ｜ 优先级：{item.get('pri')}"
        + (f" ｜ 严重级别：{item.get('severity')}" if kind == "bug" else ""),
        f"- 创建者：{who.get('realname') or who.get('account')} ｜ 指派：{assigned.get('realname') or assigned.get('account') or '-'}",
        f"- 链接：{ZT_BASE}/index.php?m={kind}&f=view&{kind}ID={item.get('id')}",
        "",
    ]
    body = plain(item.get("steps") or item.get("spec") or "")
    if body:
        lines += ["## 描述", "", body, ""]
    if kind == "bug":
        sys_type, basis, conf = classify_bug(item)
        lines += ["## 系统类型判定（同步时自动预判，需执行方复核）", "",
                  f"- 判定：**{sys_type}**（置信度 {conf}）",
                  f"- 依据：{basis}",
                  "- 前端 Bug：先看截图，重点核对接口 URL/入参/返回与控制台报错，不查 SLS；",
                  "- 后端 Bug：先用 traceId/单据号或关键字查 SLS 日志（LogStore 与纪律见角色说明）。",
                  ""]
    lines += ["## 修复要求", "",
              "1. 先定位根因并说明定位依据；",
              "2. 最小改动，不重构、不改无关模块；",
              "3. 补充覆盖该场景的单元测试；",
              "4. 输出根因说明、改动清单、验证命令与结果。", ""]
    return "\n".join(lines)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", choices=["bug", "story"], default="bug")
    ap.add_argument("--product", required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    target = PRODUCT_MAP.get(str(args.product))
    if not target:
        print(f"产品 {args.product} 未配置映射，请在 PRODUCT_MAP 里补充"); return 2
    if not (ZT_ACCOUNT and ZT_PASSWORD and LF_TOKEN):
        print("缺少 ZT_ACCOUNT / ZT_PASSWORD / LF_TOKEN"); return 2

    token = zt_token()
    users = user_map()
    items = fetch_items(token, args.kind, args.product, args.limit)
    existing = existing_markers(target["projectId"])
    created = skipped = unmatched = 0
    for it in items:
        if str(it.get("status")) in ("closed", "resolved") and args.kind == "bug":
            print(f"  跳过 #{it.get('id')} 状态 {it.get('status')}"); skipped += 1; continue
        iid = str(it.get("id"))
        if iid in existing:
            print(f"  已存在 #{iid}，跳过"); skipped += 1; continue
        creator = (it.get("openedBy") or {}).get("account") or ""
        user = match_user(users, creator)
        if not user:
            print(f"  #{iid} 创建者 {creator} 无平台账号映射，跳过"); unmatched += 1; continue
        issue = {
            "id": f"iss-zt-{iid}", "projectId": target["projectId"],
            "kind": "bug" if args.kind == "bug" else "requirement",
            "title": f"[禅道#{iid}] {it.get('title')}",
            "description": description(it, args.kind),
            "status": "open", "priority": "high",
            "assigneeUserId": user["id"],
            "repositoryIds": [target["repositoryId"]],
        }
        print(f"  #{iid} 创建者 {creator} → 平台 {user.get('loginName')}(id={user['id']})")
        if args.dry_run:
            created += 1; continue
        st, res = lf("PUT", "/api/issues", issue)
        print("    create:", st, res[:120])
        if st == 200:
            created += 1
        else:
            skipped += 1
    print(f"完成：创建 {created}，跳过 {skipped}，无账号映射 {unmatched}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
