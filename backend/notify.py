"""Webhook 通知推送器（飞书 / 钉钉 / 企业微信，纯标准库，零新增依赖）。

安全红线（与 config_api.py 保持一致）：
  1. Webhook 地址与加签密钥只存放在 data/.secrets/notify.json（chmod 600、已 gitignore）
     或由环境变量提供；所有状态接口与错误日志永不回显完整 URL / 密钥明文。
  2. 严格 HTTPS + 官方域名白名单（防 SSRF / 密钥外送）：
       · feishu   : open.feishu.cn, open.larksuite.com
       · dingtalk : oapi.dingtalk.com
       · wecom    : qyapi.weixin.qq.com
     可通过 NOTIFY_WEBHOOK_HOSTS_EXTRA（逗号分隔）追加自建代理域名。
  3. 读取优先级：密钥文件 data/.secrets/notify.json > 环境变量（保存后即时生效，无需重启）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from data_paths import DATA_DIR

CHANNELS = ("feishu", "dingtalk", "wecom")
CHANNEL_LABELS = {"feishu": "飞书", "dingtalk": "钉钉", "wecom": "企业微信"}
ALLOWED_HOSTS: dict[str, set[str]] = {
    "feishu": {"open.feishu.cn", "open.larksuite.com"},
    "dingtalk": {"oapi.dingtalk.com"},
    "wecom": {"qyapi.weixin.qq.com"},
}
ENV_WEBHOOK: dict[str, str] = {
    "feishu": "NOTIFY_FEISHU_WEBHOOK",
    "dingtalk": "NOTIFY_DINGTALK_WEBHOOK",
    "wecom": "NOTIFY_WECOM_WEBHOOK",
}
ENV_SECRET: dict[str, str] = {
    "feishu": "NOTIFY_FEISHU_SECRET",
    "dingtalk": "NOTIFY_DINGTALK_SECRET",
}
SECRET_FILE = os.path.join(DATA_DIR, ".secrets", "notify.json")
MAX_LEN = 512
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_FILE_LOCK = threading.Lock()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """禁止跟随 HTTP 重定向，防止借白名单域名的 301/302/303 跳转触发内网 SSRF。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"拒绝重定向（HTTP {code}）", headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect())

_FEISHU_COLOR = {
    "danger": "red",
    "warn": "orange",
    "buy": "green",
    "info": "blue",
}


def mask_url(url: str | None) -> str:
    """只保留协议、域名与末 4 位，隐藏完整 webhook token。"""
    s = str(url or "").strip()
    if not s:
        return ""
    try:
        u = urllib.parse.urlsplit(s)
        host = u.hostname or ""
        tail = s[-4:] if len(s) > 12 else "****"
        if u.scheme and host:
            return f"{u.scheme}://{host}/…{tail}"
    except Exception:
        pass
    return s[:6] + "…" + s[-4:] if len(s) > 12 else "（已设置）"


def mask_secret(value: str | None) -> str:
    s = str(value or "").strip()
    if not s:
        return ""
    return s[:4] + "…" + s[-4:] if len(s) > 10 else "（已设置）"


def _extra_hosts() -> set[str]:
    raw = os.environ.get("NOTIFY_WEBHOOK_HOSTS_EXTRA") or ""
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def validate_url(channel: str, url: str) -> str:
    """校验 Webhook URL：拒绝控制字符、超长、非 https 及白名单外域名。"""
    if channel not in CHANNELS:
        raise ValueError(f"不支持的通知通道：{channel}")
    s = str(url or "").strip()
    if not s:
        return ""
    if len(s) > MAX_LEN:
        raise ValueError(f"{CHANNEL_LABELS[channel]} Webhook 长度不能超过 {MAX_LEN}")
    if _CTRL.search(s):
        raise ValueError(f"{CHANNEL_LABELS[channel]} Webhook 不能包含控制字符或换行")
    try:
        u = urllib.parse.urlsplit(s)
        port = u.port
    except Exception as e:
        raise ValueError(f"{CHANNEL_LABELS[channel]} Webhook 地址格式不合法") from e
    if u.username is not None or u.password is not None:
        raise ValueError(f"{CHANNEL_LABELS[channel]} Webhook 不能包含认证信息（user:pass@）")
    if u.fragment:
        raise ValueError(f"{CHANNEL_LABELS[channel]} Webhook 不能包含 # 片段")
    host = (u.hostname or "").lower()
    if u.scheme != "https":
        allow_local = (os.environ.get("NOTIFY_WEBHOOK_ALLOW_LOCAL") or "").strip().lower() in ("1", "true", "yes")
        if not (allow_local and u.scheme == "http" and host in ("127.0.0.1", "localhost")):
            raise ValueError(f"{CHANNEL_LABELS[channel]} Webhook 仅允许 https:// 地址")
    else:
        official = ALLOWED_HOSTS[channel]
        allow = official | _extra_hosts()
        if host not in allow:
            raise ValueError(
                f"{CHANNEL_LABELS[channel]} Webhook 域名 {host or '(空)'} 不在官方白名单内"
                f"（允许：{', '.join(sorted(official))}；"
                f"如需自建代理可设 NOTIFY_WEBHOOK_HOSTS_EXTRA）"
            )
        if host in official and port not in (None, 443):
            raise ValueError(f"{CHANNEL_LABELS[channel]} 官方 Webhook 仅允许默认 443 端口")
    if not u.path or u.path == "/":
        raise ValueError(f"{CHANNEL_LABELS[channel]} Webhook 缺少路径")
    return s


def _validate_secret(value: str, label: str) -> str:
    s = str(value or "").strip()
    if not s:
        return ""
    if len(s) > 256 or _CTRL.search(s):
        raise ValueError(f"{label} 加签密钥格式不合法")
    return s


def _read_file() -> dict[str, Any]:
    try:
        with open(SECRET_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_file(data: dict[str, Any]) -> None:
    parent = os.path.dirname(SECRET_FILE)
    os.makedirs(parent, exist_ok=True)
    raw_bytes = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".notify-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw_bytes)
            f.flush()
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, SECRET_FILE)
        try:
            os.chmod(SECRET_FILE, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_config() -> dict[str, dict[str, str]]:
    """读取各通道生效凭据（密钥文件优先于环境变量）。仅内部调用，勿直接对外返回。"""
    raw = _read_file()
    out: dict[str, dict[str, str]] = {}
    for ch in CHANNELS:
        sec_obj = raw.get(ch) if isinstance(raw.get(ch), dict) else {}
        f_url = str(sec_obj.get("webhook") or "").strip()
        e_url = (os.environ.get(ENV_WEBHOOK[ch]) or "").strip()
        f_sec = str(sec_obj.get("secret") or "").strip() if ch in ENV_SECRET else ""
        e_sec = (os.environ.get(ENV_SECRET[ch]) or "").strip() if ch in ENV_SECRET else ""
        out[ch] = {
            "webhook": f_url or e_url,
            "secret": f_sec or e_sec,
            "source": ("both" if f_url and e_url else "file" if f_url else "env" if e_url else "none"),
            "has_file_webhook": "1" if f_url else "",
            "has_file_secret": "1" if f_sec else "",
        }
    return out


def configured_channels() -> list[str]:
    cfg = load_config()
    return [ch for ch in CHANNELS if cfg[ch]["webhook"]]


def state() -> dict[str, Any]:
    """脱敏状态（仅返回掩码与来源，绝不含完整 URL 或密钥）。"""
    cfg = load_config()
    channels_out: dict[str, Any] = {}
    for ch in CHANNELS:
        c = cfg[ch]
        channels_out[ch] = {
            "label": CHANNEL_LABELS[ch],
            "configured": bool(c["webhook"]),
            "masked_webhook": mask_url(c["webhook"]),
            "has_secret": bool(c["secret"]),
            "masked_secret": mask_secret(c["secret"]),
            "supports_secret": ch in ENV_SECRET,
            "source": c["source"],
            "env_var": ENV_WEBHOOK[ch],
        }
    return {
        "channels": channels_out,
        "configured_count": sum(1 for v in channels_out.values() if v["configured"]),
        "file": "data/.secrets/notify.json",
    }


def load_settings() -> dict[str, Any]:
    """读取 notify.json 中的非密钥提醒设置（enabled / interval_sec）。"""
    raw = _read_file()
    s = raw.get("settings") if isinstance(raw.get("settings"), dict) else {}
    return dict(s)


def save_config(payload: dict[str, Any] | None = None, *,
                clear: list[str] | None = None,
                settings: dict[str, Any] | None = None) -> list[str]:
    """保存或清除 Webhook 配置与非密钥设置。留空字段保持原值；返回变更项列表。"""
    if payload is not None and not isinstance(payload, dict):
        raise ValueError("channels 必须是对象")
    if settings is not None and not isinstance(settings, dict):
        raise ValueError("settings 必须是对象")
    if clear is not None and not isinstance(clear, list):
        raise ValueError("clear 必须是字符串数组")

    with _FILE_LOCK:
        raw = _read_file()
        changed: list[str] = []

        if isinstance(payload, dict):
            for ch, obj in payload.items():
                if ch not in CHANNELS:
                    raise ValueError(f"不支持的通知通道：{ch}")
                if not isinstance(obj, dict):
                    raise ValueError(f"{ch} 配置必须是对象")
                cur = dict(raw.get(ch)) if isinstance(raw.get(ch), dict) else {}
                if "webhook" in obj:
                    raw_w = obj.get("webhook")
                    if raw_w is not None and not isinstance(raw_w, str):
                        raise ValueError(f"{CHANNEL_LABELS[ch]} webhook 必须是字符串")
                    val = (raw_w or "").strip()
                    if val:
                        val = validate_url(ch, val)
                        if cur.get("webhook") != val:
                            cur["webhook"] = val
                            changed.append(f"{ch}.webhook")
                if "secret" in obj and ch in ENV_SECRET:
                    raw_s = obj.get("secret")
                    if raw_s is not None and not isinstance(raw_s, str):
                        raise ValueError(f"{CHANNEL_LABELS[ch]} 加签密钥必须是字符串")
                    sval = (raw_s or "").strip()
                    if sval:
                        sval = _validate_secret(sval, CHANNEL_LABELS[ch])
                        if cur.get("secret") != sval:
                            cur["secret"] = sval
                            changed.append(f"{ch}.secret")
                if cur:
                    raw[ch] = cur

        for item in (clear or []):
            if not isinstance(item, str):
                raise ValueError("clear 项必须是字符串")
            s = item.strip()
            if s in CHANNELS:
                if s in raw:
                    raw.pop(s, None)
                    changed.append(f"clear:{s}")
            elif "." in s:
                ch, field = s.split(".", 1)
                if ch not in CHANNELS or field not in ("webhook", "secret"):
                    raise ValueError(f"非法清除项：{s}")
                cur = dict(raw.get(ch)) if isinstance(raw.get(ch), dict) else {}
                if field in cur:
                    cur.pop(field, None)
                    if cur:
                        raw[ch] = cur
                    else:
                        raw.pop(ch, None)
                    changed.append(f"clear:{s}")
            else:
                raise ValueError(f"非法清除项：{s}")

        if isinstance(settings, dict):
            cur_s = dict(raw.get("settings")) if isinstance(raw.get("settings"), dict) else {}
            _BOOL_FIELDS = (
                ("enabled", "enabled"),
                ("daily_summary_enabled", "14:40 尾盘小结开关"),
                ("regime_cap_enabled", "按大盘阶段限仓位开关"),
            )
            for k, lbl in _BOOL_FIELDS:
                if k in settings and settings[k] is not None:
                    if not isinstance(settings[k], bool):
                        raise ValueError(f"{lbl} 必须是布尔值")
                    if cur_s.get(k) != settings[k]:
                        cur_s[k] = settings[k]
                        changed.append(f"settings.{k}")
            _INT_FIELDS = (
                ("interval_sec", 15, 600, "巡检间隔"),
                ("market_interval_sec", 60, 1800, "全市场巡检间隔"),
                ("market_daily_cap", 1, 50, "全市场单日上限"),
                ("max_positions", 1, 50, "最大持仓只数"),
            )
            for k, lo, hi, lbl in _INT_FIELDS:
                if k in settings and settings[k] not in (None, ""):
                    val_in = settings[k]
                    if isinstance(val_in, bool):
                        raise ValueError(f"{lbl} 必须是整数")
                    if isinstance(val_in, float) and (val_in != val_in or abs(val_in) == float("inf")):
                        raise ValueError(f"{lbl} 不是有效数字")
                    try:
                        iv = max(lo, min(hi, int(val_in)))
                    except (TypeError, ValueError, OverflowError) as e:
                        raise ValueError(f"{lbl} 必须是整数") from e
                    if cur_s.get(k) != iv:
                        cur_s[k] = iv
                        changed.append(f"settings.{k}")
            _FLOAT_FIELDS = (
                ("capital", 1000.0, 100_000_000.0, 0, "总资金"),
                ("max_single_pct", 5.0, 100.0, 1, "单票上限比例"),
                ("risk_per_trade_pct", 0.2, 10.0, 2, "单笔最大风险比例"),
                ("min_order_amount", 100.0, 50_000.0, 0, "最小开仓门槛"),
            )
            for k, lo, hi, nd, lbl in _FLOAT_FIELDS:
                if k in settings and settings[k] not in (None, ""):
                    val_in = settings[k]
                    if isinstance(val_in, bool):
                        raise ValueError(f"{lbl} 必须是数字")
                    try:
                        fv = float(val_in)
                    except (TypeError, ValueError) as e:
                        raise ValueError(f"{lbl} 必须是数字") from e
                    if fv != fv or abs(fv) == float("inf"):
                        raise ValueError(f"{lbl} 不是有效数字")
                    fv = round(max(lo, min(hi, fv)), nd)
                    if nd == 0:
                        fv = int(fv)
                    if cur_s.get(k) != fv:
                        cur_s[k] = fv
                        changed.append(f"settings.{k}")
            _ENUM_FIELDS = (
                ("market_mode", ("alert_confirm", "confirm_only", "off"), "全市场推送时机"),
                ("market_min_grade", ("A", "B"), "全市场最低档位"),
                ("s4_policy", ("light_10", "observe", "mute"), "大盘 S4 策略"),
            )
            for k, allowed, lbl in _ENUM_FIELDS:
                if k in settings and settings[k] not in (None, ""):
                    val_in = settings[k]
                    if not isinstance(val_in, str):
                        raise ValueError(f"{lbl} 必须是字符串")
                    sv = val_in.strip()
                    if sv not in allowed:
                        raise ValueError(f"{lbl} 只能是 {', '.join(allowed)}")
                    if cur_s.get(k) != sv:
                        cur_s[k] = sv
                        changed.append(f"settings.{k}")
            if cur_s:
                raw["settings"] = cur_s

        if changed:
            _write_file(raw)
        return changed


def _utf8_truncate(text: str, max_bytes: int, suffix: str = "\n…（内容过长已截断）") -> str:
    b = text.encode("utf-8")
    if len(b) <= max_bytes:
        return text
    sb = suffix.encode("utf-8")
    cut = max(0, max_bytes - len(sb))
    return b[:cut].decode("utf-8", "ignore").rstrip() + suffix


def _post_json(url: str, body: dict[str, Any], timeout: int = 10) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "AIStock4A/1.0"},
    )
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            code = getattr(resp, "status", 200)
    except urllib.error.HTTPError as e:
        raw = ""
        try:
            raw = e.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        finally:
            try:
                e.close()
            except Exception:
                pass
        raise RuntimeError(f"HTTP {e.code}: {raw or e.reason}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络错误：{type(e.reason).__name__}") from None
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except ValueError:
        parsed = {"raw": raw[:160]}
    return code, parsed if isinstance(parsed, dict) else {}


def _sign_feishu(body: dict[str, Any], secret: str) -> dict[str, Any]:
    if not secret:
        return body
    ts = str(int(time.time()))
    s2s = f"{ts}\n{secret}"
    sign = base64.b64encode(hmac.new(s2s.encode("utf-8"), digestmod=hashlib.sha256).digest()).decode("utf-8")
    body["timestamp"] = ts
    body["sign"] = sign
    return body


def _send_feishu(url: str, secret: str, title: str, markdown: str, level: str, timeout: int,
                 card: dict[str, Any] | None = None) -> dict[str, Any]:
    mode = (os.environ.get("FEISHU_MSG_TYPE") or "card").strip().lower()
    if card and mode != "legacy":
        body_v2 = _sign_feishu({"msg_type": "interactive", "card": card}, secret)
        _, res_v2 = _post_json(url, body_v2, timeout=timeout)
        if res_v2.get("code") == 0 or res_v2.get("StatusCode") == 0:
            return {"ok": True, "reason": "", "mode": "card_v2"}
        err_v2 = str(res_v2.get("msg") or res_v2.get("StatusMessage") or res_v2)[:200]
        print(f"[notify] 飞书 Card 2.0 发送失败，自动回退旧版卡片：{err_v2}")
    body = _sign_feishu({
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": title[:120]},
                "template": _FEISHU_COLOR.get(level, "blue"),
            },
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": _utf8_truncate(markdown, 8000)}},
            ],
        },
    }, secret)
    _, res = _post_json(url, body, timeout=timeout)
    ok = res.get("code") == 0 or res.get("StatusCode") == 0
    return {"ok": ok, "reason": "" if ok else str(res.get("msg") or res.get("StatusMessage") or res)[:160], "mode": "legacy"}


def _send_dingtalk(url: str, secret: str, title: str, markdown: str, timeout: int) -> dict[str, Any]:
    post_url = url
    if secret:
        ts = str(round(time.time() * 1000))
        s2s = f"{ts}\n{secret}"
        sign = urllib.parse.quote_plus(
            base64.b64encode(hmac.new(secret.encode("utf-8"), s2s.encode("utf-8"), digestmod=hashlib.sha256).digest())
        )
        sep = "&" if "?" in url else "?"
        post_url = f"{url}{sep}timestamp={ts}&sign={sign}"
    # 钉钉 Markdown 单换行在某些客户端会折叠，统一转双空格换行
    dd_md = markdown.replace("\n", "  \n")
    body = {
        "msgtype": "markdown",
        "markdown": {
            "title": title[:100],
            "text": _utf8_truncate(f"### {title}\n\n{dd_md}", 12000),
        },
    }
    _, res = _post_json(post_url, body, timeout=timeout)
    ok = res.get("errcode") == 0
    return {"ok": ok, "reason": "" if ok else str(res.get("errmsg") or res)[:160]}


_WECOM_STYLE: dict[str, tuple[str, str, str]] = {
    "danger": ("🔴", "warning", "卖出 / 止损"),
    "warn": ("⚠️", "warning", "风控预警"),
    "buy": ("📈", "info", "买点突破"),
    "info": ("📋", "info", "状态通知"),
}
_RE_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_RE_KV_BOLD = re.compile(r"^\*\*([^*]+)\*\*[：:]\s*(.*)$")
_RE_KV_PLAIN = re.compile(r"^([^：:\s]{1,10})[：:]\s*(.*)$")
_RE_TITLE_PARENS = re.compile(r"^(.+?)\s*（([^）]+)）\s*$")
_RE_FONT_TAG = re.compile(r"</?font[^>]*>")
_RE_MULTI_PIPE = re.compile(r"\s*\|\s*")


def _utf8_truncate_wecom(text: str, max_bytes: int,
                         suffix: str = '\n\n<font color="comment">…（内容过长，剩余已截断）</font>') -> str:
    """按整行截断企微 Markdown，避免切在 <font> 标签中间导致客户端原样输出标签。"""
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    sb = suffix.encode("utf-8")
    limit = max(0, max_bytes - len(sb))
    kept: list[str] = []
    used = 0
    for line in text.split("\n"):
        lb = len(line.encode("utf-8"))
        extra = lb + (1 if kept else 0)
        if used + extra <= limit:
            kept.append(line)
            used += extra
        else:
            break
    if kept:
        return "\n".join(kept).rstrip() + suffix
    # 单行超长（无换行）时先剥离 <font> 标签再按字节截断
    return _utf8_truncate(_RE_FONT_TAG.sub("", text), max_bytes, suffix)


def _format_wecom_markdown(title: str, markdown: str, level: str = "info") -> str:
    """将通用 Markdown 转为适配企业微信标准 markdown 的卡片式排版。

    规避企微已知限制：不支持 `- ` 列表与缩进、不支持 `<font>` 与 `**`/`#` 嵌套、
    手机端行内 `` `code` `` 会变成宽红字胶囊易折行。
    """
    icon, color, tag = _WECOM_STYLE.get(level, _WECOM_STYLE["info"])
    clean_title = re.sub(r"^\[AIStock4A\]\s*", "", str(title or "").strip())
    if level == "info" and "测试" in clean_title:
        icon, tag = "✅", "通道就绪"
    elif level == "info" and "小结" in clean_title:
        icon, tag = "📋", "尾盘小结"
    sub_meta = tag
    m_tp = _RE_TITLE_PARENS.match(clean_title)
    if m_tp:
        clean_title = m_tp.group(1).strip()
        sub_meta = m_tp.group(2).strip()

    out: list[str] = [
        f"### {icon} {clean_title}",
        f'<font color="{color}">{sub_meta}</font> · <font color="comment">AIStock4A</font>',
        "",
    ]

    lines = str(markdown or "").splitlines()
    n = len(lines)

    def _strip_code(s: str) -> str:
        return _RE_INLINE_CODE.sub(r"\1", s)

    def _plain(s: str) -> str:
        return _strip_code(s).replace("**", "").strip()

    for i, raw in enumerate(lines):
        if not raw.strip():
            if out and out[-1] != "":
                out.append("")
            continue

        stripped = raw.strip()
        if stripped.startswith(">"):
            inner = _plain(stripped.lstrip(">").strip())
            if not inner:
                continue
            if any(k in inner for k in ("⚠️", "警告", "谨防")):
                out.append(f'> <font color="warning">{inner}</font>')
            else:
                if out and out[-1] != "":
                    out.append("")
                out.append(f'<font color="comment">{inner}</font>')
            continue

        if raw.startswith("- "):
            item = _strip_code(raw[2:].strip())
            has_child = (i + 1 < n and lines[i + 1].startswith("  "))
            if has_child:
                if out and out[-1] != "":
                    out.append("")
                parts = [p.strip() for p in item.split(" · ") if p.strip()]
                if len(parts) >= 2:
                    head_part = parts[0]
                    lbl_plain = _plain(parts[-1])
                    mid_plain = " · ".join(_plain(p) for p in parts[1:-1])
                    out.append(f"▸ {head_part}")
                    badge = f'<font color="{color}">{lbl_plain}</font>'
                    if mid_plain:
                        badge += f' · <font color="comment">{mid_plain}</font>'
                    out.append(f"> {badge}")
                else:
                    out.append(f"▸ {item}")
                continue
            mk = _RE_KV_BOLD.match(item) or _RE_KV_PLAIN.match(item)
            if mk:
                k, v = mk.group(1).strip(), _RE_MULTI_PIPE.sub(" · ", mk.group(2).strip())
                if k == "测试状态" and "成功" in v:
                    out.append(f'> <font color="comment">{k}：</font><font color="info">{_plain(v)}</font>')
                else:
                    out.append(f'> <font color="comment">{k}：</font>{v}')
            else:
                out.append(f"• {item}")
            continue

        if raw.startswith("  "):
            det = _strip_code(stripped)
            if det.startswith("现价 "):
                segs = _RE_MULTI_PIPE.split(det)
                fmt_segs: list[str] = []
                for seg in segs:
                    if seg.startswith("现价 "):
                        fmt_segs.append(f'<font color="comment">现价：</font>{seg[3:].strip()}')
                    elif seg.startswith("关键位 "):
                        fmt_segs.append(f'<font color="comment">关键位：</font>{seg[4:].strip()}')
                    else:
                        fmt_segs.append(seg)
                out.append("> " + " · ".join(fmt_segs))
            elif det.startswith("预估量比 "):
                segs = _RE_MULTI_PIPE.split(det)
                fmt_segs = []
                for seg in segs:
                    if seg.startswith("预估量比 "):
                        fmt_segs.append(f'<font color="comment">量比：</font>{seg[5:].strip()}')
                    elif seg.startswith("预估分 "):
                        fmt_segs.append(f'<font color="comment">预估分：</font>{seg[4:].strip()}')
                    elif seg.startswith("参考止损 "):
                        fmt_segs.append(f'<font color="comment">参考止损：</font>{seg[5:].strip()}')
                    else:
                        fmt_segs.append(seg)
                out.append("> " + " · ".join(fmt_segs))
            else:
                mk = _RE_KV_BOLD.match(det) or _RE_KV_PLAIN.match(det)
                if mk and mk.group(1).strip() in ("建议仓位", "依据", "异动"):
                    k, v = mk.group(1).strip(), mk.group(2).strip()
                    if k == "建议仓位" and " | " in v:
                        pos_p, stop_p = v.split(" | ", 1)
                        stop_clean = re.sub(r"^(?:参考)?止损[：:\s]*", "", stop_p.strip())
                        out.append(f'> <font color="comment">建议仓位：</font>{pos_p.strip()}')
                        if "；" in stop_clean:
                            st_main, st_tip = stop_clean.split("；", 1)
                            out.append(f'> <font color="comment">参考止损：</font>{st_main.strip()}')
                            out.append(f'> <font color="comment">分批提示：</font>{st_tip.strip()}')
                        else:
                            out.append(f'> <font color="comment">参考止损：</font>{stop_clean}')
                    else:
                        out.append(f'> <font color="comment">{k}：</font>{_RE_MULTI_PIPE.sub(" · ", v)}')
                else:
                    out.append(f"> {_RE_MULTI_PIPE.sub(' · ', det)}")
            continue

        out.append(_strip_code(stripped))

    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def public_app_url() -> str:
    """返回对外可点击访问的面板根地址（用于企微模板卡片跳转），未配时返回空串。"""
    raw = (os.environ.get("APP_PUBLIC_URL") or os.environ.get("NOTIFY_APP_URL") or "").strip().rstrip("/")
    if not raw:
        return ""
    try:
        u = urllib.parse.urlparse(raw)
        if u.scheme in ("http", "https") and u.netloc:
            return raw
    except Exception:
        pass
    return ""


def _clip(text: Any, limit: int) -> str:
    s = str(text or "").strip()
    if len(s) <= limit:
        return s
    return s[: max(1, limit - 1)].rstrip() + "…"


def _sanitize_wecom_card(card: dict[str, Any]) -> dict[str, Any]:
    """按企业微信 text_notice 模板卡片字段上限做安全裁剪，确保必填 card_action 存在。"""
    out = dict(card)
    out["card_type"] = "text_notice"
    src = out.get("source")
    if isinstance(src, dict):
        s_copy = dict(src)
        if s_copy.get("desc") is not None:
            s_copy["desc"] = _clip(s_copy["desc"], 20)
        out["source"] = s_copy
    mt = out.get("main_title")
    if isinstance(mt, dict):
        m_copy = dict(mt)
        if m_copy.get("title") is not None:
            m_copy["title"] = _clip(m_copy["title"], 36)
        if m_copy.get("desc") is not None:
            m_copy["desc"] = _clip(m_copy["desc"], 44)
        out["main_title"] = m_copy
    ec = out.get("emphasis_content")
    if isinstance(ec, dict):
        e_copy = dict(ec)
        if e_copy.get("title") is not None:
            e_copy["title"] = _clip(e_copy["title"], 14)
        if e_copy.get("desc") is not None:
            e_copy["desc"] = _clip(e_copy["desc"], 22)
        out["emphasis_content"] = e_copy
    qa = out.get("quote_area")
    if isinstance(qa, dict):
        q_copy = dict(qa)
        q_copy.setdefault("type", 0)
        if q_copy.get("title") is not None:
            q_copy["title"] = _clip(q_copy["title"], 24)
        if q_copy.get("quote_text") is not None:
            q_copy["quote_text"] = _clip(q_copy["quote_text"], 160)
        out["quote_area"] = q_copy
    if out.get("sub_title_text") is not None:
        out["sub_title_text"] = _clip(out["sub_title_text"], 160)
    hcl = out.get("horizontal_content_list")
    if isinstance(hcl, list):
        clean_hcl = []
        for row in hcl[:6]:
            if not isinstance(row, dict) or not row.get("keyname"):
                continue
            r_copy = dict(row)
            r_copy["keyname"] = _clip(r_copy["keyname"], 5)
            r_copy["value"] = _clip(r_copy.get("value", ""), 30)
            clean_hcl.append(r_copy)
        out["horizontal_content_list"] = clean_hcl
    jl = out.get("jump_list")
    if isinstance(jl, list):
        clean_jl = []
        for j in jl[:3]:
            if isinstance(j, dict) and j.get("type") == 1 and j.get("url") and j.get("title"):
                clean_jl.append({"type": 1, "url": str(j["url"]), "title": _clip(j["title"], 18)})
        if clean_jl:
            out["jump_list"] = clean_jl
        else:
            out.pop("jump_list", None)
    ca = out.get("card_action")
    if not (isinstance(ca, dict) and ca.get("type") in (1, 2) and (ca.get("type") != 1 or ca.get("url"))):
        fallback_url = public_app_url() or "https://work.weixin.qq.com"
        out["card_action"] = {"type": 1, "url": fallback_url}
    return out


def _send_wecom_cards(url: str, cards: list[dict[str, Any]], timeout: int) -> dict[str, Any]:
    sent = 0
    for idx, raw_card in enumerate(cards):
        if idx > 0:
            time.sleep(0.15)
        body = {"msgtype": "template_card", "template_card": _sanitize_wecom_card(raw_card)}
        _, res = _post_json(url, body, timeout=timeout)
        if res.get("errcode") != 0:
            code = res.get("errcode")
            msg = str(res.get("errmsg") or res)[:160]
            return {"ok": False, "sent": sent, "reason": f"template_card errcode={code}: {msg}"}
        sent += 1
    return {"ok": True, "sent": sent, "reason": ""}


def _send_wecom(url: str, title: str, markdown: str, level: str, timeout: int,
                cards: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    mode = (os.environ.get("WECOM_MSG_TYPE") or "card").strip().lower()
    if cards and mode != "markdown":
        res = _send_wecom_cards(url, cards, timeout=timeout)
        if res.get("ok"):
            return {"ok": True, "reason": "", "mode": "template_card"}
        print(f"[notify] 企微模板卡片发送失败，自动回退 markdown：{res.get('reason')}")
        if res.get("sent", 0) > 0:
            return {"ok": True, "reason": f"部分卡片已发送（{res.get('sent')}张），后续失败：{res.get('reason')}", "mode": "template_card"}
    content = _utf8_truncate_wecom(_format_wecom_markdown(title, markdown, level=level), 3900)
    body = {"msgtype": "markdown", "markdown": {"content": content}}
    _, res = _post_json(url, body, timeout=timeout)
    ok = res.get("errcode") == 0
    return {"ok": ok, "reason": "" if ok else str(res.get("errmsg") or res)[:160], "mode": "markdown"}


def send(title: str, markdown: str, *, level: str = "info",
         channels: list[str] | None = None, timeout: int = 10,
         wecom_cards: list[dict[str, Any]] | None = None,
         feishu_card: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """向指定（或全部已配置）Webhook 通道发送消息，返回 {channel: {ok, reason}}。"""
    cfg = load_config()
    targets = [c for c in (channels or CHANNELS) if c in CHANNELS]
    results: dict[str, dict[str, Any]] = {}
    for ch in targets:
        raw_url = cfg[ch]["webhook"]
        if not raw_url:
            if channels is not None:
                results[ch] = {"ok": False, "reason": f"{CHANNEL_LABELS[ch]} Webhook 未配置"}
            continue
        try:
            url = validate_url(ch, raw_url)
            sec = cfg[ch]["secret"]
            if ch == "feishu":
                results[ch] = _send_feishu(url, sec, title, markdown, level, timeout, card=feishu_card)
            elif ch == "dingtalk":
                results[ch] = _send_dingtalk(url, sec, title, markdown, timeout)
            else:
                results[ch] = _send_wecom(url, title, markdown, level, timeout, cards=wecom_cards)
        except Exception as e:
            results[ch] = {"ok": False, "reason": str(e)[:180]}
    return results


__all__ = [
    "CHANNELS", "CHANNEL_LABELS", "SECRET_FILE",
    "mask_url", "mask_secret", "validate_url", "public_app_url",
    "load_config", "load_settings", "configured_channels", "state", "save_config", "send",
]
