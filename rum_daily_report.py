#!/usr/bin/env python3
"""RUM 每日访问统计 → 飞书卡片消息（含设备/OS/浏览器分布）"""
import hashlib, hmac, json, time, requests, os
from datetime import datetime, timezone, timedelta

# ── 配置 ──
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ID = 158785
TZ = timezone(timedelta(hours=8))

# 所有埋点事件名（与 index.html 中 trackClick 保持一致）
EVENT_NAMES = [
    "选择文件夹", "选择视频文件", "文件夹加载", "视频文件加载",
    "选择事件", "选择片段", "切换摄像头", "切换布局",
    "播放", "暂停", "切换倍速", "截图",
    "开始录制", "停止录制", "下载原始文件", "元数据",
    "打赏作者", "切换侧边栏",
    "删除事件", "删除片段", "删除事件成功", "删除片段成功", "多选删除入口",
]

def _load_env():
    env_file = os.path.join(SCRIPT_DIR, "application.env")
    creds = {}
    if os.path.exists(env_file):
        with open(env_file) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    creds[k.strip()] = v.strip().strip('"').strip("'")
    return creds

creds = _load_env()
SECRET_ID = creds.get("TENCENT_SECRET_ID", "")
SECRET_KEY = creds.get("TENCENT_SECRET_KEY", "")
FEISHU_APP_ID = creds.get("FEISHU_APP_ID", "")
FEISHU_APP_SECRET = creds.get("FEISHU_APP_SECRET", "")
FEISHU_USER_ID = creds.get("FEISHU_USER_ID", "")

# ── TC3 签名 ──
def _sign_tc3(secret_id, secret_key, host, service, action, payload, region="ap-guangzhou"):
    timestamp = int(time.time())
    date = time.strftime("%Y-%m-%d", time.gmtime(timestamp))
    ct = "application/json; charset=utf-8"
    canonical_headers = f"content-type:{ct}\nhost:{host}\nx-tc-action:{action.lower()}\n"
    signed_headers = "content-type;host;x-tc-action"
    hashed_payload = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    canonical_request = f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
    credential_scope = f"{date}/{service}/tc3_request"
    string_to_sign = f"TC3-HMAC-SHA256\n{timestamp}\n{credential_scope}\n{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"

    def sign(key, msg):
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    secret_date = sign(("TC3" + secret_key).encode("utf-8"), date)
    secret_service = sign(secret_date, service)
    secret_signing = sign(secret_service, "tc3_request")
    signature = hmac.new(secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    authorization = f"TC3-HMAC-SHA256 Credential={secret_id}/{credential_scope}, SignedHeaders={signed_headers}, Signature={signature}"
    return {
        "Authorization": authorization, "Content-Type": ct, "Host": host,
        "X-TC-Action": action, "X-TC-Timestamp": str(timestamp),
        "X-TC-Version": "2021-06-22", "X-TC-Region": region,
    }, f"https://{host}/"

def _call_rum(action, params):
    headers, url = _sign_tc3(SECRET_ID, SECRET_KEY, "rum.tencentcloudapi.com", "rum", action, json.dumps(params))
    r = requests.post(url, headers=headers, data=json.dumps(params), timeout=15)
    resp = r.json().get("Response", {})
    if "Error" in resp:
        raise Exception(f"{resp['Error']['Code']}: {resp['Error']['Message']}")
    return resp

def _parse_count(resp):
    """从 RUM 响应中提取 allCount 总和"""
    parsed = json.loads(resp.get("Result", "{}"))
    count = 0
    for r in parsed.get("results", []):
        for s in r.get("series", []):
            for v in s.get("values", []):
                if len(v) > 1:
                    count += int(v[1])
    return count

def _parse_tagged(resp, tag_key):
    """从 DescribeDataPerformancePageV2 响应中提取按 tag 聚合的计数。

    注意: 该接口返回多个 result 块——只有第一个块（values 数组长度==2,
    形如 [[0, 29]]）是 PV 计数；其余块是性能指标（FCP/LCP 等，values 长度
    8/28），不能累加。只统计 len(v)==2 的 series。
    """
    parsed = json.loads(resp.get("Result", "{}"))
    totals = {}
    for r in parsed.get("results", []):
        for s in r.get("series", []):
            tag_val = s.get("tags", {}).get(tag_key, "Unknown")
            for v in s.get("values", []):
                # 只统计 [0, N] 两元素形式的 PV 计数 series
                if len(v) == 2 and isinstance(v[1], (int, float)) and v[1] == int(v[1]) and v[1] > 0:
                    totals[tag_val] = totals.get(tag_val, 0) + int(v[1])
    return sorted(totals.items(), key=lambda x: -x[1])

def _friendly_name(raw, category):
    """把 RUM 的原始设备/OS/浏览器名转成人类友好名称"""
    import re
    if category == "os":
        # CPU iPhone OS 26_5_2 like Mac OS X → iPhone (iOS 26.5)
        m = re.match(r"CPU iPhone OS (\d+)_(\d+)(?:_(\d+))? like Mac OS X", raw)
        if m:
            ver = ".".join(g for g in m.groups() if g)
            return f"iPhone (iOS {ver})"
        # Intel Mac OS X 10_15_7 → macOS
        if "Mac OS X" in raw:
            return "macOS"
        if raw.startswith("Windows"):
            return raw  # Windows 10, Windows 7
        if raw.startswith("Linux"):
            return "Linux"
        if raw.startswith("Android"):
            return raw  # Android 13, Android 15
        return raw
    elif category == "device":
        # Intel Mac OS X 10_15_7 → Mac
        if "Mac OS X" in raw:
            return "Mac"
        # CPU iPhone OS 18_7 like Mac OS X → iPhone
        if "iPhone" in raw or "CPU iPhone" in raw:
            return "iPhone"
        # Linux x86_64 → Linux
        if raw.startswith("Linux"):
            return "Linux"
        if raw.startswith("Windows"):
            return raw  # Windows 10, Windows 7
        # Pixel 9, PFFM10 → keep as is
        return raw
    elif category == "browser":
        # Chrome150.0.0.0 → Chrome 150
        m = re.match(r"(Chrome|Edge|Firefox|Safari)(\d+)", raw)
        if m:
            return f"{m.group(1)} {m.group(2)}"
        # Headless Chrome148.0.0.0 → Headless Chrome 148
        m = re.match(r"Headless Chrome(\d+)", raw)
        if m:
            return f"Headless Chrome {m.group(1)}"
        # Electron37.7.0 → Electron 37
        m = re.match(r"Electron(\d+)", raw)
        if m:
            return f"Electron {m.group(1)}"
        return raw
    return raw

# ── 获取最近24小时数据 ──
def get_daily_stats():
    """获取最近24小时的 PV/UV/事件数 + 设备分布"""
    now = datetime.now(TZ)
    start_ts = int((now - timedelta(hours=24)).timestamp())
    end_ts = int(now.timestamp())

    date_str = now.strftime("%Y-%m-%d %H:%M")

    results = {
        "date": date_str,
        "pv": 0, "uv": 0, "events_total": 0,
        "top_events": [],
        "devices": [], "oses": [], "browsers": [], "regions": [],
    }

    # PV
    try:
        resp = _call_rum("DescribeDataPvUrlStatisticsV2", {
            "StartTime": start_ts, "EndTime": end_ts,
            "Type": "pv", "ID": PROJECT_ID,
        })
        results["pv"] = _parse_count(resp)
    except Exception as e:
        results["pv"] = f"ERR: {e}"

    # UV
    try:
        resp = _call_rum("DescribeDataPvUrlStatisticsV2", {
            "StartTime": start_ts, "EndTime": end_ts,
            "Type": "uv", "ID": PROJECT_ID,
        })
        results["uv"] = _parse_count(resp)
    except Exception as e:
        results["uv"] = f"ERR: {e}"

    # 按事件名逐个查询
    event_counts = []
    for name in EVENT_NAMES:
        try:
            resp = _call_rum("DescribeDataEventUrlV2", {
                "StartTime": start_ts, "EndTime": end_ts,
                "Type": "event", "ID": PROJECT_ID,
                "Name": name,
            })
            cnt = _parse_count(resp)
            if cnt > 0:
                event_counts.append((name, cnt))
        except Exception:
            pass

    event_counts.sort(key=lambda x: -x[1])
    results["top_events"] = event_counts[:5]
    results["events_total"] = sum(c for _, c in event_counts)

    # 设备型号分布
    try:
        resp = _call_rum("DescribeDataPerformancePageV2", {
            "StartTime": start_ts, "EndTime": end_ts,
            "Type": "device", "ID": PROJECT_ID,
        })
        raw = _parse_tagged(resp, "device")[:6]
        results["devices"] = [(_friendly_name(name, "device"), cnt) for name, cnt in raw]
    except Exception as e:
        results["devices"] = [("ERR", str(e))]

    # 操作系统分布
    try:
        resp = _call_rum("DescribeDataPerformancePageV2", {
            "StartTime": start_ts, "EndTime": end_ts,
            "Type": "os", "ID": PROJECT_ID,
        })
        raw = _parse_tagged(resp, "os")[:6]
        results["oses"] = [(_friendly_name(name, "os"), cnt) for name, cnt in raw]
    except Exception as e:
        results["oses"] = [("ERR", str(e))]

    # 浏览器分布
    try:
        resp = _call_rum("DescribeDataPerformancePageV2", {
            "StartTime": start_ts, "EndTime": end_ts,
            "Type": "browser", "ID": PROJECT_ID,
        })
        raw = _parse_tagged(resp, "browser")[:6]
        results["browsers"] = [(_friendly_name(name, "browser"), cnt) for name, cnt in raw]
    except Exception as e:
        results["browsers"] = [("ERR", str(e))]

    # 地域分布（国家/省份/城市混合粒度）
    try:
        resp = _call_rum("DescribeDataPerformancePageV2", {
            "StartTime": start_ts, "EndTime": end_ts,
            "Type": "region", "ID": PROJECT_ID,
        })
        results["regions"] = _parse_tagged(resp, "region")[:6]
    except Exception as e:
        results["regions"] = [("ERR", str(e))]

    return results

# ── 发送飞书卡片消息 ──
def send_feishu_card(stats):
    token_url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
    r = requests.post(token_url, json={
        "app_id": FEISHU_APP_ID, "app_secret": FEISHU_APP_SECRET
    }, timeout=10)
    token = r.json().get("tenant_access_token", "")
    if not token:
        print(f"[ERR] 获取飞书 token 失败: {r.text}")
        return False

    date_str = stats["date"]

    def _rank_md(title, items, emoji_map=None):
        """生成 Markdown 排行文本，每行格式: 🔴 标签: N 次"""
        if not items:
            return ""
        lines = [f"**{title}**"]
        for i, (name, cnt) in enumerate(items):
            icon = ""
            if emoji_map and i < len(emoji_map):
                icon = emoji_map[i]
            if isinstance(cnt, (int, float)):
                lines.append(f"{icon} {name}: {int(cnt)} 次")
            else:
                lines.append(f"{icon} {name}: {cnt}")
        return "\n".join(lines)

    pv = stats["pv"]
    uv = stats["uv"]
    total_ev = stats["events_total"]

    # 设备分布卡片元素
    elements = [
        {
            "tag": "markdown",
            "content": f"**📊 特斯拉监控查看器 · 近24小时访问统计**\n截止：{date_str}"
        },
        {"tag": "hr"},
        # PV / UV / 事件
        {
            "tag": "column_set",
            "flex_mode": "bisect",
            "background_style": "default",
            "columns": [
                {
                    "tag": "column", "width": "weighted", "weight": 1,
                    "elements": [{"tag": "markdown", "content": f"**PV**\n{pv}"}]
                },
                {
                    "tag": "column", "width": "weighted", "weight": 1,
                    "elements": [{"tag": "markdown", "content": f"**UV**\n{uv}"}]
                },
                {
                    "tag": "column", "width": "weighted", "weight": 1,
                    "elements": [{"tag": "markdown", "content": f"**事件**\n{total_ev}"}]
                },
            ]
        },
        {"tag": "hr"},
        # 设备型号分布
        {"tag": "markdown", "content": _rank_md("📱 设备型号", stats["devices"], ["🔴", "🟠", "🟡", "🟢", "🔵", "🟣"])},
        # 操作系统分布
        {"tag": "markdown", "content": _rank_md("💻 操作系统", stats["oses"], ["🔴", "🟠", "🟡", "🟢", "🔵", "🟣"])},
        # 浏览器分布
        {"tag": "markdown", "content": _rank_md("🌐 浏览器", stats["browsers"], ["🔴", "🟠", "🟡", "🟢", "🔵", "🟣"])},
        # 地域分布
        {"tag": "markdown", "content": _rank_md("🌍 地域分布", stats["regions"], ["🔴", "🟠", "🟡", "🟢", "🔵", "🟣"])},
        {"tag": "hr"},
    ]

    # 事件排行（只有有数据时才显示）
    if stats["top_events"]:
        rank_md = "**🔥 事件排行 Top 5**\n"
        for i, (name, cnt) in enumerate(stats["top_events"]):
            rank_md += f"{i+1}. {name}：{cnt} 次\n"
        elements.append({"tag": "markdown", "content": rank_md})
        elements.append({"tag": "hr"})

    # 按钮
    elements.append({
        "tag": "action",
        "actions": [{
            "tag": "button",
            "text": {"tag": "plain_text", "content": "打开网站"},
            "url": "https://stephenyi.cn/tesla-cam/",
            "type": "default",
        }]
    })

    card = {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "text": "🚗 特斯拉监控查看器"},
            "template": "blue",
        },
        "elements": elements,
    }

    msg_url = "https://open.feishu.cn/open-apis/im/v1/messages"
    params = {"receive_id_type": "open_id"}
    body = {
        "receive_id": FEISHU_USER_ID,
        "msg_type": "interactive",
        "content": json.dumps(card),
    }
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    r = requests.post(msg_url, params=params, headers=headers, json=body, timeout=10)
    if r.status_code == 200:
        print("[OK] 飞书卡片已发送")
        return True
    else:
        print(f"[ERR] 发送失败: {r.text}")
        return False

# ── 主流程 ──
def main():
    stats = get_daily_stats()
    print(f"日期: {stats['date']}")
    print(f"PV: {stats['pv']}, UV: {stats['uv']}, 事件: {stats['events_total']}")
    print(f"设备: {stats['devices']}")
    print(f"系统: {stats['oses']}")
    print(f"浏览器: {stats['browsers']}")
    print(f"地域: {stats['regions']}")
    print(f"Top 5: {stats['top_events']}")
    send_feishu_card(stats)

if __name__ == "__main__":
    main()
