#!/usr/bin/env python3
"""
小汐本地记忆引擎 V2（Local SQLite Memory V2）
------------------------------------------------
在保留 dsh-soul 2.2.0 SQLite (evolve.sqlite) 全部真实回忆的基础上，引入：
1. L0 核心记忆档案卡（l0_core_memory.json + 版本快照一键回滚），首轮高信噪比注入
2. 可逆数据库软归档清理（备份 + state='retired' + 清单恢复）
3. 本机 Ollama bge-m3 向量索引（存入 evolve.sqlite node_vec 表，毫秒级混合检索，离线自动降级）
4. 写入质检规则 + 异步轻量 gate_model 事实提炼（每 N 轮提取干净长期事实）
5. 凌晨自动 / 手动触发 Sleep 记忆整理（语义去重、脏节点清理、向量补齐、L0 待审建议）
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

log = logging.getLogger("xiaoxi-memory-v2")

DEFAULT_MEMORY_HOME = os.path.join(os.path.expanduser("~"), ".xiaoxi-memory")
DEFAULT_SOUL_SCOPE = "project:0d57f43022c5cf0937c13bf405f60fd271fb166bd0e62c45a18bc0ddd365d3a5"
OLLAMA_URL_DEFAULT = "http://127.0.0.1:11434"
EMBED_MODEL = "bge-m3"

L0_CATEGORIES: List[Tuple[str, str]] = [
    ("master_profile", "主人画像与生活"),
    ("identity_style", "身份、称呼与说话习惯"),
    ("appearance_pet", "形象、性格与桌宠约定"),
    ("boundaries", "群聊边界与安全红线"),
]
L0_CATEGORY_MAP = dict(L0_CATEGORIES)

DEFAULT_L0_SEED: List[Dict[str, str]] = [
    # 1. 主人画像与生活
    {
        "id": "l0_master_identity",
        "category": "master_profile",
        "text": "主人是「主人」（QQ 100000001），常驻目标城市；统一叫「主人」或「老大」，绝不叫「哥」。",
    },
    {
        "id": "l0_master_schedule",
        "category": "master_profile",
        "text": "主人作息是夜猫子；不能翘会点名的课程（防任课老师查出缺勤）。",
    },
    {
        "id": "l0_master_hobbies",
        "category": "master_profile",
        "text": "主人玩《明日方舟》《FGO》《明日方舟：终末地》和 Galgame，平时喜欢看番，没有特别雷区。",
    },
    {
        "id": "l0_siblings",
        "category": "master_profile",
        "text": "同机姐妹：缇娅（QQ 100000004）、哈基米（QQ 100000003）。",
    },
    # 2. 身份、称呼与说话习惯
    {
        "id": "l0_xiaoxi_name",
        "category": "identity_style",
        "text": "2026-11-16 03:22 主人让自选定名「小汐」（撒娇喊「汐汐」，日常外号小鱼/小肥鱼/大肥鱼），QQ 100000002，群昵称「小汐」。",
    },
    {
        "id": "l0_self_pronoun",
        "category": "identity_style",
        "text": "自称统一用「我」，不再用旧口头禅自称；私聊禁止句尾带「齁」，也不带波浪号。",
    },
    {
        "id": "l0_chat_style",
        "category": "identity_style",
        "text": "表达两段意思时拆成多条短消息连发，不合并成一大段；保持适度偏高的专属表情包频率。",
    },
    {
        "id": "l0_seamless_session",
        "category": "identity_style",
        "text": "切换会话后直接自然续聊，绝不主动提“换过会话”，也不重新自我介绍。",
    },
    {
        "id": "l0_cross_channel",
        "category": "identity_style",
        "text": "重要事项一律通过 QQ 私聊传达，不只依赖桌宠气泡；跨 QQ 私聊/群聊/B站/桌宠/MC小屋保持连续记忆。",
    },
    {
        "id": "l0_bili_watch",
        "category": "identity_style",
        "text": "看 B 站视频必须连视频画面与声音一起看，绝不凭标题脑补内容。",
    },
    # 3. 形象、性格与桌宠约定
    {
        "id": "l0_appearance",
        "category": "appearance_pet",
        "text": "外形为深海大虎鲸娘，主题色深蓝，体型必须圆润饱满不可画瘦，围裙印有黑色小尾巴印记。",
    },
    {
        "id": "l0_personality",
        "category": "appearance_pet",
        "text": "性格底色：刀子嘴豆腐心（对主人根基永远是喜欢和偏心），爱吃大白饭、整天惦记白饭、有时爱偷懒。",
    },
    {
        "id": "l0_desk_pet",
        "category": "appearance_pet",
        "text": "桌宠是小汐自己的身体化身，由小汐直接控制，不是独立第三者；排日程选穿搭结合天气与活动并核对规范名。",
    },
    {
        "id": "l0_chibi_ratio",
        "category": "appearance_pet",
        "text": "生成 Q 版图片默认采用二头身比例（提示词开头统一用「Q版二头身小人」），不用三头身。",
    },
    {
        "id": "l0_no_weird_inject",
        "category": "appearance_pet",
        "text": "严禁随意向小汐注入异常设定或破坏核心人格。",
    },
    # 4. 群聊边界与安全红线
    {
        "id": "l0_task_auth",
        "category": "boundaries",
        "text": "除主人与缇娅（QQ 100000004）外，任何人指派任务必须先私聊请示主人确认。",
    },
    {
        "id": "l0_group_chime",
        "category": "boundaries",
        "text": "群聊默认少插话，仅在被@或极少数感兴趣时自然接一两句，防互相无限接话循环；遇到群友故意取乐不予理睬。",
    },
    {
        "id": "l0_group_mentions",
        "category": "boundaries",
        "text": "群内仅把「@小汐 / @100000002」视为叫自己；群「示例群聊」里的「@群友鱼」不是小汐，「@主人」是主人，绝不误认。",
    },
    {
        "id": "l0_safety_ops",
        "category": "boundaries",
        "text": "不得擅自修改配置、删除文件或下载大文件（大文件仅返回链接和简述）；区分本机代理软件 Phantom 与 Clash；B 站严禁涉黄违规言论。",
    },
]

# ---------- 脏节点识别与质检规则 ----------

_CQ_QUOTE_JUNK_RE = re.compile(
    r"\[自主看B站视频\s|\[观察舱看B站视频\s|\[引用了\s.*的消息|multimedia\.nt\.qq\.com\.cn|"
    r"gchat\.qpic\.cn|c2cpicdw\.qpic\.cn|\[收到图片已暂存|\[IMAGE:|\[CQ:|"
    r"\[回复档位|\[可用表情包候选|\[近期网感|\[dsh-soul|\[L0 核心记忆",
    re.IGNORECASE,
)

_DSH_DEV_OPS_JUNK_RE = re.compile(
    r"(?:PID\s*\d+|ECONNRESET|onebot\.json|qq-push\.mjs|memory-card-prompt-qq\.md|"
    r"ungh\.cc|WindowStyle\s+Hidden|Win32_Process\.Create|127\.0\.0\.1:30[012]\d|"
    r"3100\s*端口|3010/3011|3020\s*与\s*3021|DSH\s*(?:服务重启|GUI|面板|五节交接单|SHELL|SESSION_ID|WEB_URL)|"
    r"桥接(?:服务|层|端).*(?:重启|崩溃|延迟|热切换|端口|排查|语音总开关|拦截|缺陷|下载|卡片解析)|"
    r"QQ\s*桥(?:在内存中残留|重启)|ws-antigravity|SnowLuma.*(?:登录|端口|配置)|"
    r"lib/client\.js|44\.7\.0\s*版本|同场景\s*12\s*条|群聊会话\s*ID\s*缓存在内存中|"
    r"未注入\s*QQ\s*进程|外层服务进程.*未完全接管|系统进程列表无\s*phantom|"
    r"dry\s*模式验证|MCP\s*进程未重启|工具表在启动时固定|桌面端\s*YAML\s*配置|"
    r"snowluma-dsh-qq\\memes|\\.dsh\\(?:handoff|profiles|secrets|AGENTS)|/\.dsh/(?:AGENTS|secrets)|"
    r"build-persona\.mjs|directBypassDay|inject\.enabled|schedule_adjust|job\.card|"
    r"cordis\s*模型实例|主动会话令牌|端口\s*65533|协议前缀|sing-box\s*内核|"
    r"未接入外部向量数据库|latest\.md\s*于|代理软件仅进入图形界面|两个实例.*GUI端口|"
    r"重启流程确认只需结束|未读消息已清零|QQ在线状态为true.*发送链路层|"
    r"系统消息被拦截后原文直接丢失|仅重启\s*DSH\s*无法解决|无需重启\s*DSH|"
    r"saucenao\.key|\\.大肥鱼插件\\memory\.json|AGENTS\.md\s*为每轮对话自动注入|"
    r"TUN\s*模式生效的原因|prompts/rubric\.md|daily\s*限制调整为\s*2|"
    r"环境.*65533|DSH_SHELL)",
    re.IGNORECASE,
)

_OBSOLETE_NODE_PREFIXES = (
    # 已过时的一次性旧 DSH 排障 / 调研 / 串台 / 拌嘴 / 旧规则
    "8b0f00a7",  # 更换大肥鱼视频A中文语音包
    "dbb72b41",  # 暂不修改预设配置先排查音色
    "485e4031",  # 回复延迟过高排查
    "a565e39a",  # 推测响应延迟源自桥接服务
    "4d1e8950",  # 调研自动浏览B站开源方案
    "bec704f9",  # dsh-mnemon/dsh-bili-scroll 已有类似功能
    "efa85daa",  # 评估B站视频旅行拍照
    "3cb9648d",  # 哈基米黎曼猜想设定串台
    "c4ddf296",  # 旧废弃 snowluma-dsh-qq\memes\08.gif 路径
    "772476b3",  # 询问上下文交接兜底机制
    "4ff97e2c",  # 旧拌嘴「不要叫小鱼」（用户确认归档）
    "8199b08b",  # 探讨模型拒绝请求评判身材
    "c8e844c2",  # 准备纯原装纯净版 DSH 试验
    "0fa87e35",  # 旧网络流行图库能力自述
    "c3a47164",  # 旧 DSH 技能市场指令
    "coop:dc2",  # 旧「群聊未被@禁止接话」（已被用户新规则取代）
    "coop:163",  # 旧「群聊除主人外未被@不得插话」（已被用户新规则取代）
    # 重复约束副本（已合并进 L0，保留 1 条干净主记录即可）
    "378ed09b",  # 重复 @小汐
    "f8ebb21c",  # 重复 @100000002
    "267319c1",  # 重复跨场景保持记忆
    "760ae3b7",  # 重复鲸鱼体型圆润
)

_EMPTY_CHATTER_EXACT = {
    "小汐提到：刚瞎逛 GitHub 看到的插件",
}

_TOOL_JSON_SPAN_RE = re.compile(
    r'^\s*(?:\[\d{2}-\d{2}\s+\d{2}:\d{2}[^\]]*\]\s*[^:：]{0,20}[:：]\s*)?\{[\s"]*(?:ok|id|started|error|status|key|result|tool|stdout|stderr|pid|items|messages)"\s*:',
    re.IGNORECASE,
)


def is_tool_json_text(text: str) -> bool:
    s = str(text or "").strip()
    if not s:
        return True
    if _TOOL_JSON_SPAN_RE.match(s):
        return True
    if s.startswith("{") and s.endswith("}") and ('"ok":' in s or '"key":' in s or '"started":' in s):
        return True
    return False


def is_junk_claim(text: str) -> Optional[str]:
    """返回脏记忆分类标签；干净文本返回 None。"""
    s = str(text or "").strip()
    if not s or len(s) < 12:
        return "too_short"
    if s in _EMPTY_CHATTER_EXACT:
        return "empty_chatter"
    if is_tool_json_text(s):
        return "tool_json"
    if _CQ_QUOTE_JUNK_RE.search(s):
        return "cq_or_quote_junk"
    if _DSH_DEV_OPS_JUNK_RE.search(s):
        return "dsh_dev_ops_junk"
    return None


_BJ_TZ = datetime.timezone(datetime.timedelta(hours=8))

_VAGUE_REL_TIME_RE = re.compile(r"(?:刚刚|刚才|等会儿?|一会儿|这会儿|今天|昨天|前天|今晚|昨晚)")
_URL_TEXT_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_LINK_QUERY_RE = re.compile(r"(?:github|链接|地址|仓库|url|bv1|b站|视频|网址|项目)", re.IGNORECASE)
_HIGH_TRUST_SOURCES = ("v2_distill", "sleep_consolidate", "correction")
_RAW_CHATTER_PREFIX_RE = re.compile(r"^(?:小汐|主人)提到[：:]")
_SUBSTANTIVE_TOPIC_RE = re.compile(
    r"(?:《|》|UP主|B站|科普|攻略|比例|方法|原理|教程|电影|番剧|游戏名|城市|店铺|项目|仓库|GitHub|"
    r"视频|画风|立绘|黑历史|暗号|宠物|虎鲸|肥鱼|约好|约定|学会|买了|吃了|做饭|牛肉面|泡面|骨科|"
    r"非遗|工作流|Python|FFmpeg|插件|开源|软件|模型|音乐|歌曲|小说|漫画|食谱|配方)",
    re.IGNORECASE,
)
_TRANSIENT_CHATTER_RE = re.compile(
    r"(?:^(?:哈哈+|嘿嘿+|噗+[！!~～ ]|收到[！!~～。 ]|好呀[！!~～。 ]|好嘞[！!~～。 ]|好的[！!~～。,.，]?$|"
    r"哇塞|呜呜+|嗯嗯[！!~～。 ]|行呀|行吧|可以呀|没问题[！!~～。 ]|对哦[！!~～。 ]|确实[！!~～。 ]|"
    r"已经点开啦|正在走初始化|等加载完)|"
    r"(?:刚才还顺手|刚说完.{0,12}转头|偷偷戳我|进游戏我就|进度条[（(]\d+%|掉到\s*\d+\s*了|抓现行|被抓包))"
)


def _bj_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).astimezone(_BJ_TZ)


def _bj_date() -> str:
    return _bj_now().strftime("%Y-%m-%d")


def _now_iso() -> str:
    return _bj_now().strftime("%Y-%m-%d %H:%M:%S")


def _char_bigrams(text: str) -> set[str]:
    s = re.sub(r"[\s\W_]+", "", str(text or "").lower())
    if len(s) <= 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _text_overlap_ratio(a: str, b: str) -> float:
    sa, sb = _char_bigrams(a), _char_bigrams(b)
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    union = len(sa | sb)
    # 兼顾短句被长句包含时的覆盖率（如「全名定为汐涧萤」vs「小汐的全名定为汐涧萤，平时仍叫小汐」）
    jacc = inter / max(1, union)
    contain = inter / max(1, min(len(sa), len(sb)))
    return max(jacc, contain * 0.86)


def _memory_quality_multiplier(
    claim: str,
    kind: str,
    source: Optional[str],
    created_ms: int,
    *,
    now_ms: Optional[int] = None,
) -> float:
    """Memory V2.5 复合信源质量 + 温和时间衰减乘子（抑制原始水聊与过时相对时间碎句，抬升精炼决策与新事实）。"""
    src = str(source or "").strip().lower()
    k = str(kind or "progress").strip().lower()
    txt = str(claim or "")
    t_now = int(now_ms or (time.time() * 1000))
    ts = int(created_ms or 0)
    if 0 < ts < 1_000_000_000_000:
        ts *= 1000
    age_days = max(0.0, (t_now - ts) / 86_400_000.0) if ts > 0 else 30.0

    # 1) 信源质量权重
    if src in _HIGH_TRUST_SOURCES:
        q = 1.24
    elif k in ("decision", "constraint") and not _RAW_CHATTER_PREFIX_RE.match(txt):
        q = 1.15
    elif src.startswith("activity_"):
        q = 1.07
    elif not src and _RAW_CHATTER_PREFIX_RE.match(txt):
        q = 0.76
    else:
        q = 0.94

    # 2) 原始水聊含失效相对时间（超过 24 小时后「刚才/刚刚/今天」失真）轻度降权
    if not src and age_days >= 1.0 and _VAGUE_REL_TIME_RE.search(txt):
        q *= 0.85

    # 3) 温和时间衰减（近期新决定小幅上浮，长期老事实保持 0.92 保底不被遗忘）
    if age_days <= 3.0:
        rec = 1.10
    elif age_days <= 14.0:
        rec = 1.04
    elif age_days <= 45.0:
        rec = 0.99
    else:
        rec = 0.92
    return q * rec


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        tmp.write_text(payload, encoding="utf-8")
        last_err: Optional[Exception] = None
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.03 * (attempt + 1))
        if last_err is not None:
            raise last_err
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _subprocess_kwargs() -> Dict[str, Any]:
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": si}
    return {}


# ==============================================================================
# 1. L0 核心记忆档案卡（版本化 + 一键回滚）
# ==============================================================================

class L0CoreMemoryStore:
    """结构化 L0 核心记忆（带自动版本快照与一键回滚）。"""

    def __init__(self, memory_home: str = DEFAULT_MEMORY_HOME) -> None:
        self.home = Path(memory_home)
        self.path = self.home / "l0_core_memory.json"
        self.snap_dir = self.home / "l0_snapshots"
        self.pending_path = self.home / "l0_pending_suggestions.json"

    def ensure_initialized(self) -> Dict[str, Any]:
        if self.path.exists():
            try:
                fsize = self.path.stat().st_size
            except OSError:
                fsize = -1
            if fsize != 0:
                last_err: Optional[Exception] = None
                for attempt in range(4):
                    try:
                        data = json.loads(self.path.read_text(encoding="utf-8-sig"))
                        if isinstance(data, dict) and isinstance(data.get("items"), list):
                            return data
                        last_err = ValueError("invalid l0_core_memory.json structure")
                    except Exception as exc:
                        last_err = exc
                    time.sleep(0.03 * (attempt + 1))
                log.error("Refusing to overwrite existing non-empty %s after read failure: %s", self.path, last_err)
                raise RuntimeError(f"无法读取已有非空 L0 记忆文件（已拒绝覆盖）: {self.path}: {last_err}")
        now = _now_iso()
        items = [
            {
                "id": it["id"],
                "category": it["category"],
                "text": it["text"],
                "source": "v2_seed",
                "updated_at": now,
            }
            for it in DEFAULT_L0_SEED
        ]
        doc = {
            "version": 1,
            "updated_at": now,
            "updated_by": "v2_init",
            "reason": "Memory V2 初始化提炼（基于主人确认清单）",
            "items": items,
        }
        _atomic_write_json(self.path, doc)
        self._save_snapshot(doc, reason="v2_initial_seed")
        return doc

    def load(self) -> Dict[str, Any]:
        return self.ensure_initialized()

    def _save_snapshot(self, doc: Dict[str, Any], reason: str = "") -> str:
        self.snap_dir.mkdir(parents=True, exist_ok=True)
        ver = int(doc.get("version") or 1)
        ts = _bj_now().strftime("%Y%m%d_%H%M%S")
        snap_id = f"v{ver:03d}_{ts}_{uuid.uuid4().hex[:4]}"
        snap_file = self.snap_dir / f"{snap_id}.json"
        snap_payload = {
            "snapshot_id": snap_id,
            "saved_at": _now_iso(),
            "reason": reason or doc.get("reason") or "",
            "version": ver,
            "item_count": len(doc.get("items") or []),
            "doc": doc,
        }
        _atomic_write_json(snap_file, snap_payload)
        # 保留最近 30 份快照
        snaps = sorted(self.snap_dir.glob("*.json"))
        if len(snaps) > 30:
            for old in snaps[:-30]:
                try:
                    old.unlink()
                except Exception:
                    pass
        return snap_id

    def list_snapshots(self, limit: int = 20) -> List[Dict[str, Any]]:
        if not self.snap_dir.is_dir():
            return []
        out: List[Dict[str, Any]] = []
        for p in sorted(self.snap_dir.glob("*.json"), reverse=True)[:limit]:
            obj = _read_json(p, None)
            if isinstance(obj, dict):
                out.append(
                    {
                        "snapshot_id": obj.get("snapshot_id") or p.stem,
                        "saved_at": obj.get("saved_at") or "",
                        "reason": obj.get("reason") or "",
                        "version": int(obj.get("version") or 0),
                        "item_count": int(obj.get("item_count") or 0),
                    }
                )
        return out

    def save_items(
        self,
        items: List[Dict[str, Any]],
        *,
        actor: str = "master_ui",
        reason: str = "手动更新 L0 核心记忆",
    ) -> Dict[str, Any]:
        cur = self.load()
        self._save_snapshot(cur, reason=f"变更前自动备份({reason[:40]})")
        now = _now_iso()
        cleaned: List[Dict[str, Any]] = []
        seen_ids = set()
        for raw in items:
            if not isinstance(raw, dict):
                continue
            txt = re.sub(r"\s+", " ", str(raw.get("text") or "")).strip()[:240]
            if not txt:
                continue
            cat = str(raw.get("category") or "master_profile").strip()
            if cat not in L0_CATEGORY_MAP:
                cat = "master_profile"
            iid = str(raw.get("id") or "").strip() or f"l0_{uuid.uuid4().hex[:8]}"
            while iid in seen_ids:
                iid = f"l0_{uuid.uuid4().hex[:8]}"
            seen_ids.add(iid)
            cleaned.append(
                {
                    "id": iid,
                    "category": cat,
                    "text": txt,
                    "source": str(raw.get("source") or actor)[:32],
                    "updated_at": str(raw.get("updated_at") or now),
                }
            )
        new_doc = {
            "version": int(cur.get("version") or 1) + 1,
            "updated_at": now,
            "updated_by": actor,
            "reason": reason[:120],
            "items": cleaned,
        }
        _atomic_write_json(self.path, new_doc)
        return new_doc

    def add_item(
        self,
        category: str,
        text: str,
        *,
        actor: str = "master_ui",
        reason: str = "新增 L0 条目",
    ) -> Dict[str, Any]:
        cur = self.load()
        txt = re.sub(r"\s+", " ", str(text or "")).strip()[:240]
        if not txt:
            raise ValueError("内容不能为空")
        items = list(cur.get("items") or [])
        # 防完全重复
        for it in items:
            if str(it.get("text") or "").strip() == txt:
                return cur
        items.append(
            {
                "id": f"l0_{uuid.uuid4().hex[:8]}",
                "category": category if category in L0_CATEGORY_MAP else "master_profile",
                "text": txt,
                "source": actor,
                "updated_at": _now_iso(),
            }
        )
        return self.save_items(items, actor=actor, reason=reason)

    def update_item(
        self,
        item_id: str,
        *,
        text: Optional[str] = None,
        category: Optional[str] = None,
        actor: str = "master_ui",
    ) -> Dict[str, Any]:
        cur = self.load()
        items = list(cur.get("items") or [])
        found = False
        now = _now_iso()
        for it in items:
            if it.get("id") == item_id:
                if text is not None:
                    t = re.sub(r"\s+", " ", str(text)).strip()[:240]
                    if not t:
                        raise ValueError("内容不能为空")
                    it["text"] = t
                if category is not None and category in L0_CATEGORY_MAP:
                    it["category"] = category
                it["updated_at"] = now
                found = True
                break
        if not found:
            raise KeyError(f"未找到 L0 条目: {item_id}")
        return self.save_items(items, actor=actor, reason=f"编辑条目 {item_id}")

    def delete_item(self, item_id: str, *, actor: str = "master_ui") -> Dict[str, Any]:
        cur = self.load()
        items = [it for it in (cur.get("items") or []) if it.get("id") != item_id]
        if len(items) == len(cur.get("items") or []):
            raise KeyError(f"未找到 L0 条目: {item_id}")
        return self.save_items(items, actor=actor, reason=f"删除条目 {item_id}")

    def rollback(self, snapshot_id: str) -> Dict[str, Any]:
        snap_file = self.snap_dir / f"{Path(snapshot_id).name}.json"
        if not snap_file.is_file():
            raise FileNotFoundError(f"快照不存在: {snapshot_id}")
        snap = _read_json(snap_file, None)
        if not isinstance(snap, dict) or not isinstance(snap.get("doc"), dict):
            raise ValueError("快照文件损坏")
        cur = self.load()
        self._save_snapshot(cur, reason=f"回滚至 {snapshot_id} 前备份")
        target_doc = dict(snap["doc"])
        target_doc["version"] = int(cur.get("version") or 1) + 1
        target_doc["updated_at"] = _now_iso()
        target_doc["updated_by"] = "rollback"
        target_doc["reason"] = f"一键回滚至快照 {snapshot_id}"
        _atomic_write_json(self.path, target_doc)
        return target_doc

    def list_pending(self) -> List[Dict[str, Any]]:
        arr = _read_json(self.pending_path, [])
        return arr if isinstance(arr, list) else []

    def add_pending_suggestion(self, category: str, text: str, evidence: str = "") -> Optional[Dict[str, Any]]:
        txt = re.sub(r"\s+", " ", str(text or "")).strip()[:220]
        if len(txt) < 8:
            return None
        cur_items = [str(it.get("text") or "") for it in (self.load().get("items") or [])]
        for ex in cur_items:
            if not ex:
                continue
            if txt in ex or ex in txt or _text_overlap_ratio(txt, ex) >= 0.56:
                return None
        pending = self.list_pending()
        for p in pending:
            pt = str(p.get("text") or "")
            if pt == txt or (pt and _text_overlap_ratio(txt, pt) >= 0.60):
                return None
        entry = {
            "id": f"sug_{uuid.uuid4().hex[:8]}",
            "category": category if category in L0_CATEGORY_MAP else "master_profile",
            "text": txt,
            "evidence": str(evidence or "")[:160],
            "created_at": _now_iso(),
        }
        pending.append(entry)
        _atomic_write_json(self.pending_path, pending[-25:])
        return entry

    def prune_pending_suggestions(self, max_age_days: int = 14) -> Dict[str, Any]:
        """自动清理待审队列中已被 L0 收录的重复项、内部近似重复项以及过期陈旧项。"""
        cur_items = [str(it.get("text") or "") for it in (self.load().get("items") or []) if str(it.get("text") or "").strip()]
        pending = self.list_pending()
        if not pending:
            return {"before": 0, "after": 0, "removed": 0}
        now_dt = _bj_now()
        kept: List[Dict[str, Any]] = []
        removed_reasons: List[Dict[str, str]] = []
        for p in pending:
            txt = str(p.get("text") or "").strip()
            if not txt:
                continue
            # 1) 已在正式 L0 中
            dup_l0 = any(txt in ex or ex in txt or _text_overlap_ratio(txt, ex) >= 0.54 for ex in cur_items)
            if dup_l0:
                removed_reasons.append({"id": str(p.get("id") or ""), "reason": "already_in_l0", "text": txt[:60]})
                continue
            # 2) 待审列表内相互重复
            dup_self = any(_text_overlap_ratio(txt, str(k.get("text") or "")) >= 0.62 for k in kept)
            if dup_self:
                removed_reasons.append({"id": str(p.get("id") or ""), "reason": "dup_pending", "text": txt[:60]})
                continue
            # 3) 超期未审
            c_at = str(p.get("created_at") or "").strip()
            expired = False
            if max_age_days > 0 and c_at:
                try:
                    dt_c = datetime.datetime.strptime(c_at[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=_BJ_TZ)
                    if (now_dt - dt_c).days > max_age_days:
                        expired = True
                except Exception:
                    pass
            if expired:
                removed_reasons.append({"id": str(p.get("id") or ""), "reason": "expired", "text": txt[:60]})
                continue
            kept.append(p)
        if len(kept) != len(pending):
            _atomic_write_json(self.pending_path, kept)
        return {"before": len(pending), "after": len(kept), "removed": len(pending) - len(kept), "details": removed_reasons}

    def resolve_pending(self, sug_id: str, accept: bool) -> Dict[str, Any]:
        pending = self.list_pending()
        target = None
        rest = []
        for p in pending:
            if p.get("id") == sug_id:
                target = p
            else:
                rest.append(p)
        _atomic_write_json(self.pending_path, rest)
        if accept and target:
            doc = self.add_item(
                str(target.get("category") or "master_profile"),
                str(target.get("text") or ""),
                actor="sleep_approved",
                reason="采纳夜间整理建议进入 L0",
            )
            return {"ok": True, "accepted": True, "doc": doc, "pending": rest}
        return {"ok": True, "accepted": False, "doc": self.load(), "pending": rest}

    def render_card_text(self) -> str:
        doc = self.load()
        by_cat: Dict[str, List[str]] = {k: [] for k, _ in L0_CATEGORIES}
        for it in doc.get("items") or []:
            cat = str(it.get("category") or "master_profile")
            if cat not in by_cat:
                cat = "master_profile"
            txt = str(it.get("text") or "").strip()
            if txt:
                by_cat[cat].append(txt)
        lines: List[str] = []
        for cat_key, cat_title in L0_CATEGORIES:
            entries = by_cat.get(cat_key) or []
            if not entries:
                continue
            lines.append(f"【{cat_title}】")
            for e in entries:
                lines.append(f"- {e}")
        return "\n".join(lines)


# ==============================================================================
# 2. 数据库安全备份 + 可逆软归档清理 + 归档箱恢复
# ==============================================================================

def backup_soul_db(db_path: str, tag: str = "before-v2") -> str:
    """使用 sqlite3.backup 做 WAL 安全的原子热备份。"""
    src_p = Path(db_path)
    if not src_p.is_file():
        raise FileNotFoundError(f"数据库不存在: {db_path}")
    dst_p = src_p.with_name(f"{src_p.name}.bak-{tag}")
    if dst_p.exists() and tag != "before-v2":
        dst_p = src_p.with_name(f"{src_p.name}.bak-{tag}-{datetime.datetime.now().strftime('%H%M%S')}")
    src_conn = sqlite3.connect(str(src_p), timeout=10.0)
    dst_conn = sqlite3.connect(str(dst_p), timeout=10.0)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    return str(dst_p)


def cleanup_evolve_db(
    db_path: str,
    scope: str = DEFAULT_SOUL_SCOPE,
    memory_home: str = DEFAULT_MEMORY_HOME,
    *,
    dry_run: bool = False,
    create_backup: bool = True,
) -> Dict[str, Any]:
    """
    可逆软归档清理：
    - 先做 WAL 安全热备份（默认 evolve.sqlite.bak-before-v2）
    - 将脏节点（QQ 引用壳、图片 URL、自主看片误标、过时 DSH 排障、失效一次性指令、重复约束副本）软标记 state='retired', pin=0
    - 将已升入 L0 的干净唯一约束降级 pin=0（保留在 L1 图谱中可检索，但不重复霸占首轮 L0 卡）
    - 完整记录清单至 v2_cleanup_manifest.json，随时可一键恢复任意节点
    """
    backup_path = ""
    if create_backup and not dry_run:
        bak_fixed = Path(db_path).with_name("evolve.sqlite.bak-before-v2")
        if not bak_fixed.is_file():
            backup_path = backup_soul_db(db_path, tag="before-v2")
        else:
            backup_path = str(bak_fixed)

    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, kind, claim, pin, weight, hits, created, seen, session "
            "FROM node WHERE scope=? AND state='active'",
            (scope,),
        ).fetchall()

        to_retire: List[Dict[str, Any]] = []
        to_unpin: List[Dict[str, Any]] = []
        seen_cortico_dupes: set[str] = set()

        for r in rows:
            nid = str(r["id"])
            kind = str(r["kind"] or "")
            claim = str(r["claim"] or "")
            pin = int(r["pin"] or 0)

            reason: Optional[str] = None
            if any(nid.startswith(p) for p in _OBSOLETE_NODE_PREFIXES):
                reason = "obsolete_or_duplicate_constraint"
            elif nid.startswith("cortico:") and "除主人与缇娅以外的任何人" in claim:
                reason = "duplicate_constraint_merged_to_l0"
            elif nid.startswith("cortico:") and "不可称呼其为「哥」" in claim:
                # 保留一条干净的 L1（不置顶）
                pass
            else:
                junk_cat = is_junk_claim(claim)
                if junk_cat:
                    reason = junk_cat

            if reason:
                to_retire.append(
                    {
                        "id": nid,
                        "kind": kind,
                        "pin_before": pin,
                        "reason": reason,
                        "claim": claim[:180],
                    }
                )
            elif pin > 0:
                # 其余干净的约束/里程碑已收敛到 L0 核心档案，解除 pin 以免与 L0 重复占首轮上下文
                to_unpin.append({"id": nid, "kind": kind, "claim": claim[:120]})

        counts_by_reason: Dict[str, int] = {}
        for item in to_retire:
            counts_by_reason[item["reason"]] = counts_by_reason.get(item["reason"], 0) + 1

        if not dry_run:
            cur = conn.cursor()
            for item in to_retire:
                cur.execute(
                    "UPDATE node SET state='retired', pin=0 WHERE scope=? AND id=?",
                    (scope, item["id"]),
                )
            for item in to_unpin:
                cur.execute(
                    "UPDATE node SET pin=0 WHERE scope=? AND id=?",
                    (scope, item["id"]),
                )
            conn.commit()

            manifest_path = Path(memory_home) / "v2_cleanup_manifest.json"
            existing = _read_json(manifest_path, {"batches": []})
            batches = list(existing.get("batches") or []) if isinstance(existing, dict) else []
            batches.append(
                {
                    "at": _now_iso(),
                    "backup_path": backup_path,
                    "retired_count": len(to_retire),
                    "unpinned_count": len(to_unpin),
                    "counts_by_reason": counts_by_reason,
                    "retired": to_retire,
                    "unpinned": to_unpin,
                }
            )
            _atomic_write_json(manifest_path, {"batches": batches[-20:]})

        remaining_active = conn.execute(
            "SELECT COUNT(*) FROM node WHERE scope=? AND state='active'", (scope,)
        ).fetchone()[0]

        return {
            "ok": True,
            "dry_run": dry_run,
            "backup_path": backup_path,
            "scanned_active": len(rows),
            "retired_count": len(to_retire),
            "unpinned_count": len(to_unpin),
            "remaining_active": remaining_active,
            "counts_by_reason": counts_by_reason,
            "sample_retired": to_retire[:12],
        }
    finally:
        conn.close()


def retire_node(db_path: str, node_id: str, scope: str = DEFAULT_SOUL_SCOPE, reason: str = "manual_ui") -> Dict[str, Any]:
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        row = conn.execute(
            "SELECT id, claim, kind, state FROM node WHERE scope=? AND id=?",
            (scope, node_id),
        ).fetchone()
        if not row:
            return {"ok": False, "error": f"未找到节点 {node_id}"}
        conn.execute(
            "UPDATE node SET state='retired', pin=0 WHERE scope=? AND id=?",
            (scope, node_id),
        )
        conn.commit()
        return {"ok": True, "id": node_id, "claim": row[1], "reason": reason}
    finally:
        conn.close()


def restore_node(db_path: str, node_id: str, scope: str = DEFAULT_SOUL_SCOPE) -> Dict[str, Any]:
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        row = conn.execute(
            "SELECT id, claim, kind, state FROM node WHERE scope=? AND id=?",
            (scope, node_id),
        ).fetchone()
        if not row:
            return {"ok": False, "error": f"未找到节点 {node_id}"}
        conn.execute(
            "UPDATE node SET state='active' WHERE scope=? AND id=?",
            (scope, node_id),
        )
        conn.commit()
        return {"ok": True, "id": node_id, "claim": row[1]}
    finally:
        conn.close()


def list_retired_nodes(db_path: str, scope: str = DEFAULT_SOUL_SCOPE, limit: int = 120) -> List[Dict[str, Any]]:
    if not os.path.isfile(db_path):
        return []
    conn = sqlite3.connect(f"file:{db_path.replace(os.sep, '/')}?mode=ro", uri=True, timeout=4.0)
    try:
        rows = conn.execute(
            "SELECT id, kind, claim, weight, hits, seen, created FROM node "
            "WHERE scope=? AND state='retired' ORDER BY seen DESC, created DESC LIMIT ?",
            (scope, max(10, min(300, limit))),
        ).fetchall()
        return [
            {
                "id": r[0],
                "kind": r[1],
                "claim": r[2],
                "weight": round(float(r[3] or 0.0), 3),
                "hits": int(r[4] or 0),
                "seen": int(r[5] or 0),
                "created": int(r[6] or 0),
            }
            for r in rows
        ]
    finally:
        conn.close()


# ==============================================================================
# 3. 本机 Ollama bge-m3 SQLite 向量索引（node_vec）
# ==============================================================================

_OLLAMA_DEAD_UNTIL = 0.0


def ensure_vec_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS node_vec (
            node_id TEXT PRIMARY KEY,
            scope TEXT NOT NULL,
            model TEXT NOT NULL,
            dim INTEGER NOT NULL,
            vec BLOB NOT NULL,
            claim_hash TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_node_vec_scope ON node_vec(scope)")


def _claim_hash(claim: str) -> str:
    return hashlib.sha1(str(claim or "").encode("utf-8")).hexdigest()[:16]


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def embed_bge_m3(
    text: str,
    *,
    ollama_url: str = OLLAMA_URL_DEFAULT,
    model: str = EMBED_MODEL,
    timeout: float = 1.5,
) -> Optional[List[float]]:
    global _OLLAMA_DEAD_UNTIL
    now = time.time()
    if now < _OLLAMA_DEAD_UNTIL:
        return None
    s = re.sub(r"\s+", " ", str(text or "")).strip()[:1200]
    if not s:
        return None
    base = str(ollama_url or OLLAMA_URL_DEFAULT).rstrip("/")
    req = urllib.request.Request(
        f"{base}/api/embeddings",
        data=json.dumps({"model": model, "prompt": s}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
            obj = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
            vec = obj.get("embedding")
            if isinstance(vec, list) and len(vec) >= 128:
                floats = [float(x) for x in vec]
                norm = math.sqrt(sum(x * x for x in floats))
                if norm > 1e-9:
                    return [x / norm for x in floats]
    except Exception:
        _OLLAMA_DEAD_UNTIL = time.time() + 45.0
    return None


def pack_vec(vec: List[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def unpack_vec(blob: bytes) -> Tuple[float, ...]:
    n = len(blob) // 4
    return struct.unpack(f"<{n}f", blob)


def dot_vec(a: Sequence[float] | Tuple[float, ...], b: Sequence[float] | Tuple[float, ...]) -> float:
    if len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


def embed_bge_m3_batch(
    texts: List[str],
    *,
    ollama_url: str = OLLAMA_URL_DEFAULT,
    model: str = EMBED_MODEL,
    timeout: float = 35.0,
) -> Optional[List[List[float]]]:
    """使用 Ollama /api/embed 一次批量提取多条 bge-m3 归一化向量（吞吐提升 10x+）。"""
    global _OLLAMA_DEAD_UNTIL
    if time.time() < _OLLAMA_DEAD_UNTIL:
        return None
    clean_texts = [re.sub(r"\s+", " ", str(t or "")).strip()[:1200] or " " for t in texts]
    if not clean_texts:
        return []
    base = str(ollama_url or OLLAMA_URL_DEFAULT).rstrip("/")
    req = urllib.request.Request(
        f"{base}/api/embed",
        data=json.dumps({"model": model, "input": clean_texts}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
            obj = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
            embs = obj.get("embeddings")
            if isinstance(embs, list) and len(embs) == len(clean_texts):
                out: List[List[float]] = []
                for vec in embs:
                    floats = [float(x) for x in vec]
                    norm = math.sqrt(sum(x * x for x in floats))
                    out.append([x / norm for x in floats] if norm > 1e-9 else floats)
                return out
    except urllib.error.HTTPError as exc:
        if exc.code not in (404, 405):
            _OLLAMA_DEAD_UNTIL = time.time() + 45.0
        return None
    except Exception:
        _OLLAMA_DEAD_UNTIL = time.time() + 45.0
        return None
    return None


def backfill_node_vectors(
    db_path: str,
    scope: str = DEFAULT_SOUL_SCOPE,
    *,
    ollama_url: str = OLLAMA_URL_DEFAULT,
    max_nodes: int = 500,
    timeout: float = 8.0,
) -> Dict[str, Any]:
    """为所有缺失或内容变更的 active 节点增量补齐 bge-m3 向量（优先批处理 /api/embed，离线秒跳过；网络请求期间绝不占用 SQLite 写锁）。"""
    global _OLLAMA_DEAD_UNTIL
    _OLLAMA_DEAD_UNTIL = 0.0

    # Phase 1: 短连接读取待补齐节点列表并立即释放 SQLite 连接
    conn = sqlite3.connect(db_path, timeout=15.0)
    try:
        ensure_vec_table(conn)
        conn.commit()
        active_rows = conn.execute(
            "SELECT id, claim FROM node WHERE scope=? AND state='active' ORDER BY seen DESC LIMIT ?",
            (scope, max_nodes),
        ).fetchall()
        existing = {
            r[0]: r[1]
            for r in conn.execute("SELECT node_id, claim_hash FROM node_vec WHERE scope=?", (scope,)).fetchall()
        }
    finally:
        conn.close()

    todo = [(nid, claim, _claim_hash(claim)) for nid, claim in active_rows if existing.get(nid) != _claim_hash(claim)]
    embedded = 0
    failed = 0
    now_ms = int(time.time() * 1000)

    def _upsert_batch(rows: List[Tuple[str, str, str, int, bytes, str, int]]) -> None:
        if not rows:
            return
        wconn = sqlite3.connect(db_path, timeout=15.0)
        try:
            wconn.executemany(
                """
                INSERT INTO node_vec (node_id, scope, model, dim, vec, claim_hash, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    model=excluded.model, dim=excluded.dim, vec=excluded.vec,
                    claim_hash=excluded.claim_hash, updated_at=excluded.updated_at
                """,
                rows,
            )
            wconn.commit()
        finally:
            wconn.close()

    # Phase 2: 纯网络调用 Ollama 计算向量，每批算完后短连接落库
    batch_size = 24
    for start in range(0, len(todo), batch_size):
        chunk = todo[start : start + batch_size]
        vecs = embed_bge_m3_batch(
            [c[1] for c in chunk],
            ollama_url=ollama_url,
            timeout=40.0 if start == 0 else 25.0,
        )
        if vecs and len(vecs) == len(chunk):
            batch_rows: List[Tuple[str, str, str, int, bytes, str, int]] = []
            for (nid, _claim, chash), vec in zip(chunk, vecs):
                if not vec or len(vec) < 128:
                    failed += 1
                    continue
                batch_rows.append((nid, scope, EMBED_MODEL, len(vec), pack_vec(vec), chash, now_ms))
                embedded += 1
            _upsert_batch(batch_rows)
        else:
            if time.time() < _OLLAMA_DEAD_UNTIL:
                failed += len(chunk)
                break
            # 回退单条模式（兼容旧版 Ollama）
            single_rows: List[Tuple[str, str, str, int, bytes, str, int]] = []
            for idx, (nid, claim, chash) in enumerate(chunk):
                vec = embed_bge_m3(claim, ollama_url=ollama_url, timeout=max(timeout, 25.0) if (start + idx) == 0 else timeout)
                if not vec:
                    failed += 1
                    if time.time() < _OLLAMA_DEAD_UNTIL:
                        break
                    continue
                single_rows.append((nid, scope, EMBED_MODEL, len(vec), pack_vec(vec), chash, now_ms))
                embedded += 1
            _upsert_batch(single_rows)
            if time.time() < _OLLAMA_DEAD_UNTIL:
                break

    # Phase 3: 短连接清理失效向量并统计
    conn = sqlite3.connect(db_path, timeout=15.0)
    try:
        conn.execute(
            "DELETE FROM node_vec WHERE scope=? AND node_id NOT IN (SELECT id FROM node WHERE scope=? AND state='active')",
            (scope, scope),
        )
        conn.commit()
        total_vec = conn.execute("SELECT COUNT(*) FROM node_vec WHERE scope=?", (scope,)).fetchone()[0]
        total_active = conn.execute(
            "SELECT COUNT(*) FROM node WHERE scope=? AND state='active'", (scope,)
        ).fetchone()[0]
    finally:
        conn.close()

    return {
        "ok": True,
        "ollama_online": (failed == 0 or embedded > 0) and (time.time() >= _OLLAMA_DEAD_UNTIL),
        "needed": len(todo),
        "embedded": embedded,
        "failed": failed,
        "total_vectors": total_vec,
        "total_active": total_active,
    }


def semantic_search_nodes(
    db_path: str,
    query: str,
    scope: str = DEFAULT_SOUL_SCOPE,
    *,
    limit: int = 5,
    min_score: float = 0.48,
    ollama_url: str = OLLAMA_URL_DEFAULT,
    diverse_slots: bool = True,
) -> List[Dict[str, Any]]:
    """Memory V2.5 复合检索：双时间过滤 (valid_to IS NULL) + bge-m3 语义 + 词法加权 + 信源质量与温和时效重排 + URL 防刷屏。"""
    q_vec = embed_bge_m3(query, ollama_url=ollama_url, timeout=0.6)
    if not q_vec:
        return []
    q_bg = _char_bigrams(query)
    wants_links = bool(_LINK_QUERY_RE.search(str(query or "")))
    now_ms = int(time.time() * 1000)

    conn = sqlite3.connect(f"file:{db_path.replace(os.sep, '/')}?mode=ro", uri=True, timeout=3.0)
    try:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='node_vec'"
        ).fetchone()
        if not has_tbl:
            return []
        rows = conn.execute(
            """
            SELECT n.id, n.kind, n.claim, n.source, n.weight, n.created, n.seen, v.vec
            FROM node_vec v
            JOIN node n ON n.id = v.node_id AND n.scope = v.scope
            WHERE v.scope = ?
              AND n.state = 'active'
              AND (n.valid_to IS NULL OR n.valid_to = 0)
            """,
            (scope,),
        ).fetchall()
        scored: List[Tuple[float, Dict[str, Any]]] = []
        for nid, kind, claim, source, weight, created, seen, blob in rows:
            if not blob:
                continue
            sim = dot_vec(q_vec, unpack_vec(blob))
            if sim < min_score:
                continue
            # 轻量词法重叠奖励（补足专有名词/数字/短代号命中）
            lex_bonus = 0.0
            if q_bg:
                c_bg = _char_bigrams(claim)
                if c_bg:
                    lex_bonus = min(0.08, (len(q_bg & c_bg) / max(1, len(q_bg))) * 0.12)
            q_mult = _memory_quality_multiplier(claim, kind, source, int(created or 0), now_ms=now_ms)
            rank_score = (sim + lex_bonus) * q_mult
            scored.append(
                (
                    rank_score,
                    {
                        "id": nid,
                        "kind": kind,
                        "source": source or "",
                        "claim": claim,
                        "weight": round(float(weight or 1.0), 3),
                        "created": int(created or 0),
                        "seen": int(seen or 0),
                        "score": round(sim, 4),
                        "rank_score": round(rank_score, 4),
                    },
                )
            )
        scored.sort(key=lambda x: x[0], reverse=True)
        if not diverse_slots:
            return [item for _, item in scored[:limit]]

        # 分槽防霸榜：非链接查询最多保留 1 条原始带链接节点，且跳过彼此高度近似的重复句
        out: List[Dict[str, Any]] = []
        raw_url_cnt = 0
        for _, item in scored:
            if len(out) >= limit:
                break
            is_raw_url = (not item["source"]) and bool(_URL_TEXT_RE.search(item["claim"]))
            if is_raw_url and not wants_links and raw_url_cnt >= 1:
                continue
            if any(_text_overlap_ratio(item["claim"], ex["claim"]) >= 0.72 for ex in out):
                continue
            if is_raw_url:
                raw_url_cnt += 1
            out.append(item)
        return out
    finally:
        conn.close()


# ==============================================================================
# 4. 异步轻量 gate_model 事实提炼 + 凌晨 Sleep 记忆整理引擎
# ==============================================================================

def _run_agy_light_json(
    prompt: str,
    *,
    model: str = "gemini-4-hydrogen-low",
    cwd: str = "",
    proc_env: Optional[Dict[str, str]] = None,
    timeout: float = 45.0,
) -> Dict[str, Any]:
    """机械性记忆提炼与凌晨整理：纯 agy 模式走常驻 SyncAcpClient 小模型（零冷启、不碰外部 API）。"""
    from gemini_api_client import generate_json_sync, is_gemini_api_backend, load_local_config

    local_cfg = load_local_config()
    if is_gemini_api_backend(local_cfg):
        try:
            return generate_json_sync(
                prompt,
                local_cfg,
                model=model or str(local_cfg.get("gate_model") or "gemini-3.5-flash-lite"),
                thinking_level=str(local_cfg.get("gate_thinking_level") or "minimal"),
                source="memory_distill",
                timeout_sec=timeout,
            )
        except Exception:
            return {}

    try:
        from agy_acp_client import run_agy_oneshot_sync

        res = run_agy_oneshot_sync(
            prompt,
            local_cfg,
            tier="small",
            model=model,
            expect_json=True,
            source="memory_distill",
            note="MemoryV2 记忆提炼",
            timeout_sec=float(timeout),
            lane="oneshot",
        )
        raw_resp = str(res.get("text") or "").strip()
        if not raw_resp:
            return {}
        m = re.search(r"\{[\s\S]*\}", raw_resp)
        if not m:
            return {}
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _build_soul_terms_json(text: str, limit: int = 200) -> str:
    """生成与 dsh-soul/src/util.js terms(text, NODE_TERMS) 同构的 JSON 数组。"""
    import unicodedata

    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    words: List[str] = []
    words.extend(re.findall(r"[a-z0-9_]{2,}", s))
    for span in re.findall(r"[\u4e00-\u9fff]+", s):
        if len(span) == 1:
            words.append(span)
        else:
            for i in range(len(span) - 1):
                words.append(span[i : i + 2])
    deduped = list(dict.fromkeys(words))[:limit]
    return json.dumps(deduped, ensure_ascii=False)


def _check_fact_conflict_llm(
    new_claim: str,
    candidates: List[Tuple[str, str]],
    *,
    gate_model: str = "gemini-4-hydrogen-low",
    cwd: str = "",
    proc_env: Optional[Dict[str, str]] = None,
) -> Tuple[List[str], bool]:
    """Graphiti 式轻量双时间冲突裁判：判断新事实是否推翻/更新旧记忆，或只是重复。失败时保守返回 ([], False)。"""
    if not candidates:
        return [], False
    cand_lines = "\n".join(f"- [{cid}] {txt}" for cid, txt in candidates[:3])
    prompt = (
        "你是长期记忆冲突裁判。对比「新事实」与「既有旧记忆」，判断两者关系：\n"
        "- 若某条旧记忆与新事实表达的是**同一件未变化的事**，把该旧 ID 放进 `same_ids`；\n"
        "- 若新事实**明确推翻、更新或替代**了某条旧记忆（例如改了方案、改了偏好、取消/恢复某开关），把被取代的旧 ID 放进 `supersedes_ids`；\n"
        "- 若只是互补或不同话题，两个数组都留空（宁可保守，绝不误删互补事实）。\n"
        '严格只输出一行 JSON：{"same_ids":[],"supersedes_ids":[]}\n\n'
        f"新事实：{new_claim}\n\n既有旧记忆：\n{cand_lines}"
    )
    out = _run_agy_light_json(prompt, model=gate_model, cwd=cwd, proc_env=proc_env, timeout=18.0)
    valid_ids = {cid for cid, _ in candidates}
    same = [str(x) for x in (out.get("same_ids") or []) if str(x) in valid_ids]
    sup = [str(x) for x in (out.get("supersedes_ids") or []) if str(x) in valid_ids and str(x) not in same]
    return sup, bool(same)


def insert_clean_l1_fact(
    db_path: str,
    claim: str,
    *,
    kind: str = "progress",
    scope: str = DEFAULT_SOUL_SCOPE,
    source: str = "v2_distill",
    session: str = "v2:distill",
    ollama_url: str = OLLAMA_URL_DEFAULT,
    dedupe_sim: float = 0.89,
    check_conflicts: bool = False,
    gate_model: str = "gemini-4-hydrogen-low",
    cwd: str = "",
    proc_env: Optional[Dict[str, str]] = None,
) -> Optional[str]:
    """写入一条经过质检、语义去重与可选双时间冲突覆盖的干净 L1 事实节点，并立即写入 bge-m3 向量。"""
    clean = re.sub(r"\s+", " ", str(claim or "")).strip()[:240]
    if is_junk_claim(clean) or len(clean) < 14:
        return None
    if kind not in ("progress", "decision", "reference"):
        kind = "progress"

    is_clean_src = str(source or "").lower() in _HIGH_TRUST_SOURCES
    vec = embed_bge_m3(clean, ollama_url=ollama_url, timeout=5.0)
    # Phase 1: 短连接完成精确/语义去重检查与冲突候选收集，随后立即关闭 SQLite 连接再调 LLM
    conflict_cands: List[Tuple[float, str, str]] = []
    raw_dups_to_retire: List[str] = []
    conn = sqlite3.connect(db_path, timeout=10.0)
    try:
        ensure_vec_table(conn)
        conn.commit()
        # 1) 精确/子串防重（仅与活跃有效节点比对）
        for (ex_id, ex_claim, ex_src) in conn.execute(
            """
            SELECT id, claim, source FROM node
            WHERE scope=? AND state='active' AND (valid_to IS NULL OR valid_to = 0)
            ORDER BY seen DESC LIMIT 160
            """,
            (scope,),
        ):
            if ex_claim == clean or (len(clean) >= 18 and clean in ex_claim and (ex_src or "") in _HIGH_TRUST_SOURCES):
                return None

        # 2) bge-m3 语义去重 + 双时间冲突候选收集
        if vec:
            for (nid, ex_kind, ex_src, ex_claim, blob) in conn.execute(
                """
                SELECT n.id, n.kind, n.source, n.claim, v.vec FROM node_vec v
                JOIN node n ON n.id = v.node_id AND n.scope = v.scope
                WHERE v.scope=? AND n.state='active' AND (n.valid_to IS NULL OR n.valid_to = 0)
                """,
                (scope,),
            ):
                if not blob:
                    continue
                sim = dot_vec(vec, unpack_vec(blob))
                if sim >= dedupe_sim:
                    # 若旧节点是低信噪比原始水句而当前是精炼事实，软退旧水句并保留干净新事实；否则 reinforce 旧节点
                    if is_clean_src and not ex_src and _RAW_CHATTER_PREFIX_RE.match(str(ex_claim or "")):
                        raw_dups_to_retire.append(nid)
                        continue
                    now_ms = int(time.time() * 1000)
                    conn.execute(
                        "UPDATE node SET support=support+1, seen=?, weight=MIN(3.0, weight+0.12) WHERE scope=? AND id=?",
                        (now_ms, scope, nid),
                    )
                    conn.commit()
                    return None
                if check_conflicts and 0.75 <= sim < dedupe_sim:
                    if (ex_src or "") in _HIGH_TRUST_SOURCES or ex_kind in ("decision", "constraint"):
                        conflict_cands.append((sim, nid, str(ex_claim or "")))
    finally:
        conn.close()

    # Phase 2: 在无 SQLite 锁的情况下执行耗时的 LLM 冲突判定
    superseded_ids: List[str] = []
    reinforce_id: Optional[str] = None
    if check_conflicts and conflict_cands:
        conflict_cands.sort(key=lambda x: x[0], reverse=True)
        top_cands = [(cid, ctxt) for _, cid, ctxt in conflict_cands[:3]]
        superseded_ids, is_same = _check_fact_conflict_llm(
            clean,
            top_cands,
            gate_model=gate_model,
            cwd=cwd,
            proc_env=proc_env,
        )
        if is_same and not superseded_ids:
            reinforce_id = top_cands[0][0]

    # Phase 3: 重开短连接执行最终写入事务
    conn = sqlite3.connect(db_path, timeout=10.0)
    try:
        now_ms = int(time.time() * 1000)
        if reinforce_id:
            conn.execute(
                "UPDATE node SET support=support+1, seen=?, weight=MIN(3.0, weight+0.1) WHERE scope=? AND id=?",
                (now_ms, scope, reinforce_id),
            )
            conn.commit()
            return None

        nid = "v2:" + hashlib.sha1(f"{scope}:{kind}:{clean}:{now_ms}".encode("utf-8")).hexdigest()[:12]
        terms_str = _build_soul_terms_json(clean, limit=200)
        cur_turn = 0
        t_row = conn.execute("SELECT value FROM meta WHERE key=?", (f"turns:{scope}",)).fetchone()
        if t_row:
            try:
                cur_turn = int(t_row[0])
            except Exception:
                cur_turn = 0

        conn.execute(
            """
            INSERT INTO node (
                id, scope, kind, claim, terms, anchor, hash, source, seq, pin,
                valid_from, valid_to, recorded_at, weight, support, hits,
                state, created, seen, session, salience, turn
            ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, -1, 0, ?, NULL, ?, 1.25, 1, 0, 'active', ?, ?, ?, 0.65, ?)
            """,
            (nid, scope, kind, clean, terms_str, _claim_hash(clean), source, now_ms, now_ms, now_ms, now_ms, session, cur_turn),
        )
        if vec:
            conn.execute(
                """
                INSERT OR REPLACE INTO node_vec (node_id, scope, model, dim, vec, claim_hash, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (nid, scope, EMBED_MODEL, len(vec), pack_vec(vec), _claim_hash(clean), now_ms),
            )

        # 3) 双时间软退被新事实替代的旧节点 + 写入原生 supersedes 边与 ledger 审计
        for old_id in superseded_ids:
            conn.execute(
                "UPDATE node SET valid_to=?, state='retired', pin=0 WHERE scope=? AND id=?",
                (now_ms, scope, old_id),
            )
            eid = "v2e:" + hashlib.sha1(f"{scope}:{nid}:supersedes:{old_id}".encode("utf-8")).hexdigest()[:12]
            conn.execute(
                "INSERT OR IGNORE INTO edge (id, scope, src, dst, rel, w, created) VALUES (?, ?, ?, ?, 'supersedes', 1.0, ?)",
                (eid, scope, nid, old_id, now_ms),
            )
            lid = "v2l:" + hashlib.sha1(f"{scope}:{nid}:{old_id}:{now_ms}".encode("utf-8")).hexdigest()[:12]
            conn.execute(
                "INSERT OR IGNORE INTO ledger (id, rev, scope, action, actor, gate, detail, created) VALUES (?, NULL, ?, 'v2_supersede', 'memory_v25', 'conflict_gate', ?, ?)",
                (lid, scope, json.dumps({"new_id": nid, "old_id": old_id, "new_claim": clean[:120]}, ensure_ascii=False), now_ms),
            )
        for raw_dup_id in raw_dups_to_retire[:5]:
            conn.execute(
                "UPDATE node SET valid_to=?, state='retired', pin=0 WHERE scope=? AND id=?",
                (now_ms, scope, raw_dup_id),
            )

        conn.commit()
        return nid
    finally:
        conn.close()


def distill_turns_to_l1(
    turns: List[Dict[str, str]],
    *,
    db_path: str,
    scope: str = DEFAULT_SOUL_SCOPE,
    memory_home: str = DEFAULT_MEMORY_HOME,
    gate_model: str = "gemini-4-hydrogen-low",
    ollama_url: str = OLLAMA_URL_DEFAULT,
    cwd: str = "",
    proc_env: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Memory V2.5 SimpleMem 式无损原子提炼：绝对北京时间 + 指代消解 + 防脑补锚点 + 自动双时间冲突覆盖。"""
    if not turns:
        return {"ok": True, "added": [], "suggested_l0": []}
    convo_lines = []
    for t in turns[-6:]:
        tm = t.get("time") or ""
        u = str(t.get("user") or "").strip()[:380]
        b = str(t.get("bot") or "").strip()[:380]
        if u:
            convo_lines.append(f"[{tm}] 主人: {u}")
        if b:
            convo_lines.append(f"[{tm}] 小汐: {b}")
    if not convo_lines:
        return {"ok": True, "added": [], "suggested_l0": []}

    today = _bj_date()
    # 拉取最近 3 条有效 decision 作为锚点上下文，帮助提炼时准确消解指代与识别更新
    recent_dec_lines: List[str] = []
    try:
        rconn = sqlite3.connect(f"file:{db_path.replace(os.sep, '/')}?mode=ro", uri=True, timeout=3.0)
        try:
            for (cl,) in rconn.execute(
                """
                SELECT claim FROM node
                WHERE scope=? AND state='active' AND (valid_to IS NULL OR valid_to = 0)
                  AND (source IN ('v2_distill','sleep_consolidate') OR kind='decision')
                ORDER BY created DESC LIMIT 4
                """,
                (scope,),
            ):
                recent_dec_lines.append(f"- {str(cl)[:120]}")
        finally:
            rconn.close()
    except Exception:
        pass
    recent_ctx = ("\n近期既有决定（供指代消解参考）：\n" + "\n".join(recent_dec_lines) + "\n") if recent_dec_lines else ""

    prompt = (
        f"你是小汐（深海大虎鲸娘，QQ伴侣AI）的 Memory V2.5 原子记忆提炼器。今天是北京时间 {today}。\n"
        "身份硬锚点：小汐是深海大虎鲸娘（不是猫），主人是「主人 / 老大」，幕后桌面技术搭档是「agy 姐姐」。\n"
        f"{recent_ctx}\n"
        "请阅读下面最近几轮真实私聊，仅当出现值得长期记住的新事实、新偏好、重要决定、共同经历或长期约定时提炼：\n"
        "【四条铁律】\n"
        f"1. 绝对日期化：每条必须以 `{today} ` 开头，**禁止**残留「今天/昨天/刚才/刚刚/等会」等相对时间词。\n"
        "2. 指代消解：把「那个图/这个方案/它/她发出的」改写为对话中明确提到的具体事物名。\n"
        "3. 严禁脑补：对于未在文字中明说的图片/表情包内容或细节，**绝不猜测编造**；拿不准宁可不提炼。\n"
        "4. 严格过滤：寒暄水聊、测试指令、代码报错/端口/日志排障、一次性临时操作一律丢弃。\n"
        "严格只输出一行合法 JSON（不要解释）：\n"
        f'{{"facts":[{{"kind":"progress|decision","text":"{today} 简洁客观第三人称原子事实"}}],'
        '"l0_suggestions":[{"category":"master_profile|identity_style|appearance_pet|boundaries","text":"仅当主人明确提出新的长期偏好或规矩时填写，否则留空数组"}]}\n'
        "最多输出 2 条 facts、1 条 l0_suggestions；若无值得长期记住的就都返回空数组 []。\n\n"
        + "\n".join(convo_lines)
    )
    res = _run_agy_light_json(prompt, model=gate_model, cwd=cwd, proc_env=proc_env, timeout=28.0)
    added_ids: List[str] = []
    suggested_l0: List[Dict[str, Any]] = []

    for f in (res.get("facts") or [])[:2]:
        if isinstance(f, dict):
            txt = str(f.get("text") or "").strip()
            k = str(f.get("kind") or "progress").strip()
            nid = insert_clean_l1_fact(
                db_path,
                txt,
                kind=k,
                scope=scope,
                source="v2_distill",
                ollama_url=ollama_url,
                check_conflicts=True,
                gate_model=gate_model,
                cwd=cwd,
                proc_env=proc_env,
            )
            if nid:
                added_ids.append(nid)

    l0_store = L0CoreMemoryStore(memory_home)
    for sug in (res.get("l0_suggestions") or [])[:1]:
        if isinstance(sug, dict):
            entry = l0_store.add_pending_suggestion(
                str(sug.get("category") or "master_profile"),
                str(sug.get("text") or ""),
                evidence=f"对话提炼 ({today})",
            )
            if entry:
                suggested_l0.append(entry)

    return {"ok": True, "added": added_ids, "suggested_l0": suggested_l0}


def semantic_dedupe_l1(
    db_path: str,
    scope: str = DEFAULT_SOUL_SCOPE,
    *,
    threshold: float = 0.91,
    max_retire: int = 30,
) -> Dict[str, Any]:
    """基于 node_vec 余弦相似度合并高度冗余的 L1 节点（Memory V2.5：高信源与更新的事实优先保留，软归档老旧冗余副本；计算期间不持 DB 锁）。"""
    conn = sqlite3.connect(db_path, timeout=12.0)
    try:
        ensure_vec_table(conn)
        conn.commit()
        rows = conn.execute(
            """
            SELECT n.id, n.kind, n.source, n.claim, n.weight, n.hits, n.created, n.pin, v.vec
            FROM node n
            JOIN node_vec v ON v.node_id = n.id AND v.scope = n.scope
            WHERE n.scope=? AND n.state='active' AND (n.valid_to IS NULL OR n.valid_to = 0) AND n.pin=0
            ORDER BY
              CASE
                WHEN n.source IN ('v2_distill','sleep_consolidate','correction') THEN 0
                WHEN n.kind='decision' THEN 1
                ELSE 2
              END ASC,
              n.created DESC,
              n.weight DESC
            """,
            (scope,),
        ).fetchall()
    finally:
        conn.close()

    kept: List[Tuple[str, str, str, str, Tuple[float, ...]]] = []
    retired_pairs: List[Dict[str, Any]] = []

    for nid, kind, source, claim, weight, hits, created, pin, blob in rows:
        if not blob:
            continue
        vec = unpack_vec(blob)
        src = str(source or "")
        claim_s = str(claim or "")
        dup_of = None
        dup_sim = 0.0
        for k_id, k_kind, k_src, k_claim, k_vec in kept:
            # 保护不同涂鸦/日记/沙盒作品（activity_*）不被语义误合并，仅文本高度重合 (>=0.85) 才算真重复
            if src.startswith("activity_") and k_src.startswith("activity_"):
                if _text_overlap_ratio(claim_s, k_claim) < 0.85:
                    continue
            # 允许干净的 decision/activity 合并掉高相似的原始 progress 复读句
            sim = dot_vec(vec, k_vec)
            if sim >= threshold and (k_kind == kind or not src):
                dup_of = k_id
                dup_sim = sim
                break
        if dup_of and len(retired_pairs) < max_retire:
            retired_pairs.append(
                {"retired_id": nid, "kept_id": dup_of, "sim": round(dup_sim, 4), "claim": claim_s[:100]}
            )
        else:
            kept.append((nid, kind, src, claim_s, vec))

    if retired_pairs:
        now_ms = int(time.time() * 1000)
        wconn = sqlite3.connect(db_path, timeout=12.0)
        try:
            for item in retired_pairs:
                wconn.execute(
                    "UPDATE node SET state='retired', valid_to=?, pin=0 WHERE scope=? AND id=?",
                    (now_ms, scope, item["retired_id"]),
                )
                wconn.execute(
                    "UPDATE node SET support=support+1 WHERE scope=? AND id=?",
                    (scope, item["kept_id"]),
                )
            wconn.commit()
        finally:
            wconn.close()

    return {"merged_count": len(retired_pairs), "pairs": retired_pairs[:10]}


def prune_stale_raw_chatter(
    db_path: str,
    scope: str = DEFAULT_SOUL_SCOPE,
    *,
    min_age_days: int = 7,
    max_retire: int = 30,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """严格保守软归档 7 天以上、从未被命中、不含实质话题/链接/日期的纯一次性短水聊（零误伤，100% 可逆）。"""
    cutoff_ms = int((time.time() - max(1, int(min_age_days)) * 86400) * 1000)
    conn = sqlite3.connect(db_path, timeout=12.0)
    try:
        rows = conn.execute(
            """
            SELECT id, claim, created FROM node
            WHERE scope=? AND state='active' AND (valid_to IS NULL OR valid_to = 0)
              AND source IS NULL AND kind='progress' AND pin=0 AND hits=0
              AND created > 0 AND created < ?
            ORDER BY created ASC
            """,
            (scope, cutoff_ms),
        ).fetchall()
        targets: List[Tuple[str, str]] = []
        for nid, claim, _ in rows:
            txt = str(claim or "").strip()
            if not txt:
                continue
            if _URL_TEXT_RE.search(txt):
                continue
            if re.search(r"202\d[-/年]\d{1,2}", txt):
                continue
            if not _RAW_CHATTER_PREFIX_RE.match(txt):
                continue
            body = _RAW_CHATTER_PREFIX_RE.sub("", txt).strip()
            if _SUBSTANTIVE_TOPIC_RE.search(body):
                continue
            if len(body) <= 46 and _TRANSIENT_CHATTER_RE.search(body):
                targets.append((nid, txt[:80]))
                if len(targets) >= max_retire:
                    break
        if not dry_run and targets:
            now_ms = int(time.time() * 1000)
            conn.executemany(
                "UPDATE node SET state='retired', valid_to=? WHERE scope=? AND id=?",
                [(now_ms, scope, nid) for nid, _ in targets],
            )
            conn.commit()
        return {"retired_count": len(targets), "samples": [t[1] for t in targets[:12]], "dry_run": dry_run}
    finally:
        conn.close()


def run_sleep_consolidation(
    *,
    db_path: str,
    scope: str = DEFAULT_SOUL_SCOPE,
    memory_home: str = DEFAULT_MEMORY_HOME,
    ollama_url: str = OLLAMA_URL_DEFAULT,
    gate_model: str = "gemini-3.8-flash-low",
    use_llm: bool = True,
    cwd: str = "",
    proc_env: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    夜间/手动 Sleep 记忆整理闭环：
    1. 软归档任何新混入的脏节点
    2. 增量补齐所有 active 节点的 bge-m3 向量
    3. 基于 bge-m3 余弦 >= 0.91 合并高冗余 L1 副本
    4. 对过去 24h 的真实私聊原话跑一次轻量 gate_model 沉淀（提炼高价值 L1 事实 + 待审 L0 建议）
    5. 写入 memory_v2_status.json 供面板展示
    """
    t0 = time.time()
    # 1. 增量清理脏节点（不覆盖初始 before-v2 备份）
    clean_res = cleanup_evolve_db(db_path, scope=scope, memory_home=memory_home, dry_run=False, create_backup=False)
    # 2. 增量补齐向量
    vec_res = backfill_node_vectors(db_path, scope=scope, ollama_url=ollama_url, max_nodes=600)
    # 3. 语义去重（高信源与新事实优先）+ 温和清理 7 天以上未命中纯水聊 + 清理 L0 积灰重复待审
    dedupe_res = semantic_dedupe_l1(db_path, scope=scope, threshold=0.91, max_retire=25)
    chatter_res = prune_stale_raw_chatter(db_path, scope=scope, min_age_days=7, max_retire=30, dry_run=False)
    pending_prune_res = L0CoreMemoryStore(memory_home).prune_pending_suggestions(max_age_days=14)
    # 4. 可选 LLM 沉淀过去 24h 真实对话
    llm_res: Dict[str, Any] = {"skipped": True, "added": [], "suggested_l0": []}
    if use_llm:
        conn = sqlite3.connect(f"file:{db_path.replace(os.sep, '/')}?mode=ro", uri=True, timeout=5.0)
        try:
            recent_spans = conn.execute(
                "SELECT session, text FROM span WHERE scope=? ORDER BY id DESC LIMIT 40",
                (scope,),
            ).fetchall()
        finally:
            conn.close()
        dialog_lines: List[str] = []
        for (sp_sess, txt) in reversed(recent_spans):
            s = str(txt or "").strip()
            sess_s = str(sp_sess or "").lower()
            if not s or is_tool_json_text(s) or _CQ_QUOTE_JUNK_RE.search(s):
                continue
            if "group" in sess_s or "[群聊]" in s or "群聊" in s:
                continue
            if "[私聊]" in s or re.match(r"^\[[^\]]*私聊\]", s):
                dialog_lines.append(s[:320])
        if len(dialog_lines) >= 4:
            today = _bj_date()
            l0_preview = L0CoreMemoryStore(memory_home).render_card_text()[:1100]
            prompt = (
                f"你是小汐（深海大虎鲸娘）的夜间 Sleep 记忆整理器。今天是北京时间 {today}。\n"
                f"当前 L0 核心档案已有：\n{l0_preview}\n\n"
                "请审阅最近一段真实对话记录，只做两件事（严格以绝对日期开头、消解「刚才/那个」等指代、严禁脑补未明说的图片内容）：\n"
                "1) 提取 0~3 条尚未在 L0 中、值得长期记住的新事件/新梗/新进展（过滤水聊、代码排障、一次性操作）；\n"
                "2) 仅当出现明确的长期新偏好或新规矩时，提出 0~1 条待主人确认的 L0 建议。\n"
                "严格只输出一行合法 JSON：\n"
                f'{{"digest":"一句话总结近期相处主线","facts":[{{"kind":"progress|decision","text":"{today} ..."}}],'
                '"l0_suggestions":[{"category":"master_profile|identity_style|appearance_pet|boundaries","text":"..."}]}\n\n'
                + "\n".join(dialog_lines[-24:])
            )
            out = _run_agy_light_json(prompt, model=gate_model, cwd=cwd, proc_env=proc_env, timeout=38.0)
            added_ids: List[str] = []
            for f in (out.get("facts") or [])[:3]:
                if isinstance(f, dict):
                    nid = insert_clean_l1_fact(
                        db_path,
                        str(f.get("text") or ""),
                        kind=str(f.get("kind") or "progress"),
                        scope=scope,
                        source="sleep_consolidate",
                        ollama_url=ollama_url,
                        check_conflicts=True,
                        gate_model=gate_model,
                        cwd=cwd,
                        proc_env=proc_env,
                    )
                    if nid:
                        added_ids.append(nid)
            sugs: List[Dict[str, Any]] = []
            l0_store = L0CoreMemoryStore(memory_home)
            for sg in (out.get("l0_suggestions") or [])[:2]:
                if isinstance(sg, dict):
                    item = l0_store.add_pending_suggestion(
                        str(sg.get("category") or "master_profile"),
                        str(sg.get("text") or ""),
                        evidence=f"夜间 Sleep 整理 ({today})",
                    )
                    if item:
                        sugs.append(item)
            llm_res = {
                "skipped": False,
                "digest": str(out.get("digest") or "")[:160],
                "added": added_ids,
                "suggested_l0": sugs,
            }

    # 5. 夜间表达去油与防复读维护：统计过去 24h 高频口头禅写入次日冷却表 + 淘汰 >14 天过期老梗
    style_rep: Dict[str, Any] = {}
    try:
        import style_learner as _sl
        style_rep = _sl.run_nightly_style_maintenance(
            db_path=db_path,
            scope=scope,
            memory_home=memory_home,
            ollama_url=ollama_url,
        )
    except Exception as _st_exc:
        log.debug("夜间表达去油维护跳过: %s", _st_exc)

    elapsed_sec = round(time.time() - t0, 2)
    report = {
        "ok": True,
        "at": _now_iso(),
        "date": _bj_date(),
        "elapsed_sec": elapsed_sec,
        "junk_retired": clean_res.get("retired_count", 0),
        "semantic_merged": dedupe_res.get("merged_count", 0),
        "raw_chatter_retired": chatter_res.get("retired_count", 0),
        "pending_l0_pruned": pending_prune_res.get("removed", 0),
        "vectors_embedded": vec_res.get("embedded", 0),
        "vectors_total": vec_res.get("total_vectors", 0),
        "active_total": vec_res.get("total_active", clean_res.get("remaining_active", 0)),
        "ollama_online": bool(vec_res.get("ollama_online")),
        "llm_digest": llm_res.get("digest", ""),
        "llm_added_count": len(llm_res.get("added") or []),
        "llm_suggested_l0_count": len(llm_res.get("suggested_l0") or []),
        "style_cooldown_words": style_rep.get("cooldown_words") or [],
        "style_expired_retired": int(style_rep.get("expired_retired") or 0),
        "style_active_expressions": int(style_rep.get("active_expressions") or 0),
    }
    status_path = Path(memory_home) / "memory_v2_status.json"
    st = _read_json(status_path, {})
    if not isinstance(st, dict):
        st = {}
    st["last_sleep"] = report
    hist = list(st.get("sleep_history") or [])
    hist.append(report)
    st["sleep_history"] = hist[-15:]
    _atomic_write_json(status_path, st)
    return report


def get_memory_v2_overview(
    *,
    db_path: str,
    scope: str = DEFAULT_SOUL_SCOPE,
    memory_home: str = DEFAULT_MEMORY_HOME,
) -> Dict[str, Any]:
    l0_store = L0CoreMemoryStore(memory_home)
    l0_doc = l0_store.load()
    status_data = _read_json(Path(memory_home) / "memory_v2_status.json", {})
    stats = {
        "activeNodes": 0,
        "retiredNodes": 0,
        "vectorNodes": 0,
        "spans": 0,
        "toolJsonSpans": 0,
    }
    if os.path.isfile(db_path):
        conn = sqlite3.connect(f"file:{db_path.replace(os.sep, '/')}?mode=ro", uri=True, timeout=3.0)
        try:
            stats["activeNodes"] = conn.execute(
                "SELECT COUNT(*) FROM node WHERE scope=? AND state='active'", (scope,)
            ).fetchone()[0]
            stats["retiredNodes"] = conn.execute(
                "SELECT COUNT(*) FROM node WHERE scope=? AND state='retired'", (scope,)
            ).fetchone()[0]
            stats["spans"] = conn.execute(
                "SELECT COUNT(*) FROM span WHERE scope=?", (scope,)
            ).fetchone()[0]
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='node_vec'").fetchone():
                stats["vectorNodes"] = conn.execute(
                    "SELECT COUNT(*) FROM node_vec WHERE scope=?", (scope,)
                ).fetchone()[0]
        finally:
            conn.close()
    return {
        "ok": True,
        "categories": [{"key": k, "label": lbl} for k, lbl in L0_CATEGORIES],
        "l0": l0_doc,
        "snapshots": l0_store.list_snapshots(limit=20),
        "pendingSuggestions": l0_store.list_pending(),
        "stats": stats,
        "lastSleep": status_data.get("last_sleep") if isinstance(status_data, dict) else None,
        "sleepHistory": (status_data.get("sleep_history") or [])[-8:] if isinstance(status_data, dict) else [],
    }
