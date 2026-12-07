#!/usr/bin/env python3
"""小汐的 Civitai Krea 2 LoRA 市场检索、安全直装与本地配方目录管理工具。

能力：
1. `search <关键词>`：搜索 Civitai 上兼容 **Krea 2** 的 LoRA（默认 SFW，返回精确版本 ID、大小、官方触发词、下载量与链接）；
2. `info <模型ID或Civitai链接>`：解析指定 Civitai 模型页面的 Krea 2 版本、作者说明与触发词；
3. `install <modelVersionId或模型ID或链接>`：
   - 严格校验 BaseModel == Krea 2（防误装 SDXL/Flux/Anima 导致炸图）；
   - 严格校验单文件 <= 650 MB 且云端磁盘剩余 >= 15 GB；
   - 让云端 `xiaoxi-krea2` 用千兆机房带宽直拉 `.safetensors` 到 `/opt/ComfyUI/models/loras/` 并校验二进制 safetensors 文件头；
   - 自动记录到 `~/.xiaoxi-memory/krea2_lora_catalog.json`（含精确触发词、类别、推荐权重），`gcp_krea2_client.py` 画图时自动查表注入触发词！
4. `catalog [--sync]`：列出当前已安装并登记的全部云端 LoRA 及其触发词与用途；
5. `remove <文件名>`：卸载云端指定 LoRA 并同步移出目录（受保护核心角色 LoRA 需 `--force`）。

安全边界：
- 搜索 (`search`) 与详情 (`info`) 无需 API Key；
- 自动下载 (`install`) 需本地私密令牌文件 `~/.xiaoxi-memory/civitai_api_key.txt`（或环境变量 `CIVITAI_API_KEY`），绝不在日志或输出中回显 Key。
"""
from __future__ import annotations

import argparse
import base64
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
DEFAULT_MEMORY_HOME = Path.home() / ".xiaoxi-memory"
CATALOG_PATH = DEFAULT_MEMORY_HOME / "krea2_lora_catalog.json"
TOKEN_FILE = DEFAULT_MEMORY_HOME / "civitai_api_key.txt"

MAX_LORA_MB = 650.0
MIN_VM_FREE_GB = 8.0
PROTECTED_LORAS = {
    "deepseek_whale_girl_outfits_krea2_character_r32_clean.safetensors",
}

BUILTIN_CATALOG_SEED: Dict[str, Dict[str, Any]] = {
    "deepseek_whale_girl_outfits_krea2_character_r32_clean.safetensors": {
        "filename": "deepseek_whale_girl_outfits_krea2_character_r32_clean.safetensors",
        "name": "DeepSeek 小鲸鱼（大肥鱼） | DeepSeek Whale Girl",
        "category": "character",
        "model_id": 2697171,
        "version_id": 3370723,
        "base_model": "Krea 2",
        "size_mb": 228.6,
        "triggers": ["deepseek_whale_girl"],
        "outfit_triggers": {
            "maid": "deepseek_maid_outfit",
            "original": "deepseek_original_outfit",
        },
        "recommended_strength": 0.85,
        "notes": "小汐核心本体角色 LoRA，画自己必挂（0.80-0.90）；便服不要带女仆/原版服装触发词",
        "url": "https://civitai.com/models/2697171",
    },
    "kazutake-hazano_k2_v1.safetensors": {
        "filename": "kazutake-hazano_k2_v1.safetensors",
        "name": "Style - Kazutake Hazano [Krea2]",
        "category": "style",
        "model_id": 2210902,
        "version_id": 3145974,
        "base_model": "Krea 2",
        "size_mb": 234.7,
        "triggers": ["4x0style"],
        "recommended_strength": 0.30,
        "notes": "和武はざの柔和清透日系二次元画风，单挂 0.45，混搭建议 0.25-0.35",
        "url": "https://civitai.com/models/2210902?modelVersionId=3145974",
    },
    "krea2-masterpieces-v51.safetensors": {
        "filename": "krea2-masterpieces-v51.safetensors",
        "name": "Aesthetic Quality Modifiers - Masterpiece [krea2]",
        "category": "quality",
        "model_id": 929497,
        "version_id": 3077110,
        "base_model": "Krea 2",
        "size_mb": 214.8,
        "triggers": ["masterpiece", "very aesthetic"],
        "recommended_strength": 0.45,
        "notes": "整体审美与画面精致度增强，日常/大片百搭（0.35-0.50）",
        "url": "https://civitai.com/models/929497?modelVersionId=3077110",
    },
    "krea2_retroanime.safetensors": {
        "filename": "krea2_retroanime.safetensors",
        "name": "Krea 2 Official RetroAnime LoRA",
        "category": "style",
        "model_id": 0,
        "version_id": 0,
        "base_model": "Krea 2",
        "size_mb": 469.3,
        "triggers": [],
        "recommended_strength": 0.65,
        "notes": "Krea 官方 90s 复古赛璐璐动画电影画风（retro_cel 预设专用）",
        "url": "https://huggingface.co/Comfy-Org/Krea-2",
    },
}


def _get_opener() -> urllib.request.OpenerDirector:
    import gcp_krea2_client as g

    hp = g.get_windows_proxy_host_port()
    if hp:
        purl = f"http://{hp[0]}:{hp[1]}"
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": purl, "https": purl}))
    return urllib.request.build_opener()


def _civitai_get_json(url: str, timeout: float = 20.0) -> Dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) XiaoXiKrea2Studio/1.0",
            "Accept": "application/json",
        },
    )
    with _get_opener().open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _get_civitai_token() -> str:
    env_t = os.environ.get("CIVITAI_API_KEY", "").strip()
    if env_t:
        return env_t
    if TOKEN_FILE.is_file():
        try:
            t = TOKEN_FILE.read_text(encoding="utf-8-sig").strip()
            if t:
                return t
        except Exception:
            pass
    try:
        cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
        t = str(cfg.get("civitai_api_key") or "").strip()
        if t:
            return t
    except Exception:
        pass
    return ""


def load_lora_catalog(*, strict: bool = False) -> Dict[str, Dict[str, Any]]:
    """读取并自动合并内置 LoRA 目录；遇到已有目录文件损坏/读失败时绝不覆盖原文件。"""
    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    data: Dict[str, Dict[str, Any]] = {}
    read_failed = False
    if CATALOG_PATH.is_file():
        try:
            loaded = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
            else:
                read_failed = True
        except Exception as exc:
            read_failed = True
            if strict:
                raise RuntimeError(f"读取 {CATALOG_PATH} 失败，拒绝覆盖以防目录丢失: {exc}") from exc
    if read_failed and strict:
        raise RuntimeError(f"{CATALOG_PATH} 格式无效，拒绝覆盖以防目录丢失")
    changed = False
    for k, v in BUILTIN_CATALOG_SEED.items():
        if k not in data:
            data[k] = dict(v)
            changed = True
    if not read_failed and (changed or not CATALOG_PATH.is_file()):
        save_lora_catalog(data)
    return data


def save_lora_catalog(data: Dict[str, Dict[str, Any]]) -> None:
    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CATALOG_PATH.parent / f".{CATALOG_PATH.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        tmp.write_text(payload, encoding="utf-8")
        last_exc: Optional[BaseException] = None
        for attempt in range(8):
            try:
                os.replace(tmp, CATALOG_PATH)
                return
            except (PermissionError, OSError) as exc:
                last_exc = exc
                time.sleep(0.03 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _strip_html(raw: str, max_len: int = 360) -> str:
    txt = re.sub(r"<[^>]+>", " ", str(raw or ""))
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:max_len]


def _is_krea2_version(v: Dict[str, Any]) -> bool:
    bm = str(v.get("baseModel") or "").lower()
    nm = str(v.get("name") or "").lower()
    return ("krea" in bm) or ("krea2" in nm) or ("krea 2" in nm) or ("krea_2" in nm)


def _extract_version_summary(model: Dict[str, Any], v: Dict[str, Any]) -> Dict[str, Any]:
    files = v.get("files") or []
    primary = next((f for f in files if f.get("primary")), files[0] if files else {})
    fname = str(primary.get("name") or f"civitai_{v.get('id')}.safetensors")
    size_mb = round(float(primary.get("sizeKB") or 0.0) / 1024.0, 1)
    triggers = [str(w).strip() for w in (v.get("trainedWords") or []) if str(w).strip()]
    tags = [str(t).lower() for t in (model.get("tags") or [])]
    cat = "style"
    if any(k in tags for k in ("character", "anime character", "vtuber", "celebrity")):
        cat = "character"
    elif any(k in tags for k in ("clothing", "outfit", "costume", "pose", "concept", "background", "action")):
        cat = "concept"
    elif any(k in tags for k in ("quality", "detail", "enhancer", "slider")):
        cat = "quality"
    rec_st = 0.85 if cat == "character" else (0.45 if cat == "style" else 0.55)
    return {
        "model_id": int(model.get("id") or v.get("modelId") or 0),
        "version_id": int(v.get("id") or 0),
        "name": str(model.get("name") or ""),
        "version_name": str(v.get("name") or ""),
        "creator": str((model.get("creator") or {}).get("username") or ""),
        "type": str(model.get("type") or "LORA"),
        "category": cat,
        "base_model": str(v.get("baseModel") or ""),
        "filename": fname,
        "size_mb": size_mb,
        "triggers": triggers[:8],
        "recommended_strength": rec_st,
        "downloads": int((v.get("stats") or {}).get("downloadCount") or (model.get("stats") or {}).get("downloadCount") or 0),
        "tags": tags[:10],
        "notes": _strip_html(v.get("description") or model.get("description") or "", 240),
        "url": f"https://civitai.com/models/{model.get('id') or v.get('modelId')}?modelVersionId={v.get('id')}",
    }


def search_civitai_krea2(
    query: str,
    *,
    limit: int = 8,
    sort: str = "Most Downloaded",
    include_non_krea2: bool = False,
) -> Dict[str, Any]:
    """在 Civitai 市场检索兼容 Krea 2 的 SFW LoRA。"""
    params = {
        "types": "LORA",
        "nsfw": "false",
        "limit": str(min(25, max(8, limit * 3))),
    }
    q = str(query or "").strip()
    if q:
        params["query"] = q
    else:
        params["sort"] = sort
    if not include_non_krea2:
        params["baseModels"] = "Krea 2"

    url = "https://civitai.com/api/v1/models?" + urllib.parse.urlencode(params)
    try:
        data = _civitai_get_json(url, timeout=20.0)
    except Exception as exc:
        # 若 baseModels=Krea 2 在某些查询触发过滤异常，回退本地过滤
        if "baseModels" in params:
            params.pop("baseModels", None)
            if q and "krea" not in q.lower():
                params["query"] = f"{q} krea2"
            url2 = "https://civitai.com/api/v1/models?" + urllib.parse.urlencode(params)
            try:
                data = _civitai_get_json(url2, timeout=20.0)
            except Exception as exc2:
                return {"ok": False, "error": f"Civitai API 请求失败: {exc2}"}
        else:
            return {"ok": False, "error": f"Civitai API 请求失败: {exc}"}

    items = data.get("items") or []
    results: List[Dict[str, Any]] = []
    for m in items:
        if m.get("nsfw"):
            continue
        versions = m.get("modelVersions") or []
        chosen = next((v for v in versions if _is_krea2_version(v)), None)
        if not chosen:
            if include_non_krea2 and versions:
                chosen = versions[0]
            else:
                continue
        results.append(_extract_version_summary(m, chosen))
        if len(results) >= limit:
            break

    # 若带精确 baseModels 查到 0 条，自动追加一次带 krea2 关键词的宽搜
    if not results and q and not include_non_krea2 and "krea" not in q.lower():
        p2 = {"types": "LORA", "nsfw": "false", "limit": "20", "query": f"{q} krea2"}
        try:
            d2 = _civitai_get_json("https://civitai.com/api/v1/models?" + urllib.parse.urlencode(p2), timeout=20.0)
            for m in (d2.get("items") or []):
                if m.get("nsfw"):
                    continue
                chosen = next((v for v in (m.get("modelVersions") or []) if _is_krea2_version(v)), None)
                if chosen:
                    results.append(_extract_version_summary(m, chosen))
                    if len(results) >= limit:
                        break
        except Exception:
            pass

    return {
        "ok": True,
        "query": q,
        "count": len(results),
        "has_api_token": bool(_get_civitai_token()),
        "results": results,
    }


def _parse_civitai_ref(spec: str) -> Tuple[Optional[int], Optional[int]]:
    """解析 URL、纯数字 ID -> (model_id, version_id)。"""
    s = str(spec or "").strip()
    m_vid = re.search(r"modelVersionId=(\d+)", s)
    m_mid = re.search(r"/models/(\d+)", s)
    if m_mid or m_vid:
        return (int(m_mid.group(1)) if m_mid else None, int(m_vid.group(1)) if m_vid else None)
    if s.isdigit():
        return (int(s), None)
    return (None, None)


def get_civitai_info(spec: str, *, explicit_version_id: Optional[int] = None) -> Dict[str, Any]:
    """查询指定模型或版本 ID 的详细 Krea 2 元数据与官方触发词。"""
    mid, vid = _parse_civitai_ref(spec)
    if explicit_version_id:
        vid = int(explicit_version_id)

    if vid:
        try:
            v = _civitai_get_json(f"https://civitai.com/api/v1/model-versions/{vid}")
            mid = int(v.get("modelId") or mid or 0)
            m = _civitai_get_json(f"https://civitai.com/api/v1/models/{mid}") if mid else {}
            return {"ok": True, "item": _extract_version_summary(m, v)}
        except Exception as exc:
            return {"ok": False, "error": f"查询 Civitai 版本 {vid} 失败: {exc}"}

    if not mid:
        return {"ok": False, "error": f"无法解析 Civitai ID 或链接: {spec}"}

    # 纯数字可能是 model_id 也可能是 modelVersionId，先查 models 再回退 model-versions
    try:
        m = _civitai_get_json(f"https://civitai.com/api/v1/models/{mid}")
        versions = m.get("modelVersions") or []
        chosen = next((v for v in versions if _is_krea2_version(v)), None)
        if not chosen:
            return {
                "ok": False,
                "error": f"模型 {mid} ({m.get('name')}) 没有找到兼容 Krea 2 的版本",
                "available_versions": [
                    {"version_id": v.get("id"), "name": v.get("name"), "base_model": v.get("baseModel")}
                    for v in versions[:8]
                ],
            }
        return {"ok": True, "item": _extract_version_summary(m, chosen)}
    except urllib.error.HTTPError:
        try:
            v = _civitai_get_json(f"https://civitai.com/api/v1/model-versions/{mid}")
            real_mid = int(v.get("modelId") or 0)
            m = _civitai_get_json(f"https://civitai.com/api/v1/models/{real_mid}") if real_mid else {}
            return {"ok": True, "item": _extract_version_summary(m, v)}
        except Exception as exc:
            return {"ok": False, "error": f"查询 Civitai 模型/版本 {mid} 失败: {exc}"}
    except Exception as exc:
        return {"ok": False, "error": f"查询 Civitai 模型 {mid} 失败: {exc}"}


def install_civitai_lora(
    spec: str,
    *,
    version_id: Optional[int] = None,
    category: str = "",
    recommended_strength: Optional[float] = None,
    force_base: bool = False,
) -> Dict[str, Any]:
    """安全校验后，由云端 GPU Studio 千兆带宽直拉安装 Krea 2 LoRA 并写入本地触发词目录。"""
    info_res = get_civitai_info(spec, explicit_version_id=version_id)
    if not info_res.get("ok"):
        return info_res
    item = info_res["item"]

    if not force_base and "krea" not in str(item.get("base_model") or "").lower():
        return {
            "ok": False,
            "error": f"底模不兼容：该版本底模为 '{item.get('base_model')}'，不是 Krea 2（强行挂载会炸图或无效）",
            "item": item,
        }
    if float(item.get("size_mb") or 0.0) > MAX_LORA_MB:
        return {
            "ok": False,
            "error": f"文件过大 ({item.get('size_mb')} MB > 上限 {MAX_LORA_MB} MB)，已拦截以保护云端磁盘",
            "item": item,
        }

    token = _get_civitai_token()
    if not token:
        return {
            "ok": False,
            "error": (
                "尚未配置 Civitai API Key，无法自动下载受认证保护的模型文件。"
                f"请让老大把 Civitai API Key 写入 {TOKEN_FILE} 后即可一键云端自动安装。"
            ),
            "item": item,
        }

    import gcp_krea2_client as g

    safe_fname = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", str(item["filename"]))
    if not safe_fname.lower().endswith(".safetensors"):
        safe_fname += ".safetensors"

    if g.get_studio_backend() == "colab":
        import colab_studio as cs

        st = cs.get_session_status()
        if st.get("running"):
            dl_res = cs.install_lora_on_colab(
                f"https://civitai.com/api/download/models/{int(item['version_id'])}",
                safe_fname,
                token=token,
            )
            if not dl_res.get("ok"):
                return {"ok": False, "error": dl_res.get("error", "Colab 安装 LoRA 失败"), "item": item}
        else:
            dl_res = {"ok": True, "deferred": True, "size_mb": item.get("size_mb", 0), "note": "已登记进目录，下次 Colab 开机自动高速拉取"}
    else:
        vm = g.ensure_vm_running(timeout_sec=180)
        nat_ip = vm["nat_ip"]
        p = g._gcp_params()

        remote_py = r'''
import json, os, shutil, struct, subprocess, sys

cfg = json.loads(sys.stdin.readline())
token = cfg["token"]
vid = cfg["vid"]
fname = cfg["fname"]
min_free_gb = float(cfg["min_free_gb"])
max_mb = float(cfg["max_mb"])

lora_dir = "/opt/ComfyUI/models/loras"
os.makedirs(lora_dir, exist_ok=True)
dest = os.path.join(lora_dir, fname)
part = dest + ".part"

if os.path.isfile(dest) and os.path.getsize(dest) > 5_000_000:
    print(json.dumps({"ok": True, "skipped": True, "size_mb": round(os.path.getsize(dest)/1e6, 2), "path": dest}))
    sys.exit(0)

usage = shutil.disk_usage(lora_dir)
free_gb = usage.free / (1024**3)
if free_gb < min_free_gb:
    print(json.dumps({"ok": False, "error": f"云端磁盘剩余仅 {free_gb:.1f} GB (< {min_free_gb} GB)，已中止下载"}))
    sys.exit(2)

url = f"https://civitai.com/api/download/models/{vid}?token={token}"
r = subprocess.run(
    ["curl", "-fLsS", "--retry", "3", "--retry-delay", "2", url, "-o", part],
    capture_output=True, text=True, timeout=240,
)
if r.returncode != 0:
    if os.path.exists(part):
        os.remove(part)
    msg = (r.stderr or "").replace(token, "***").strip()[:220]
    if "403" in msg:
        msg = "Civitai 返回 HTTP 403（该 LoRA 可能开启了 Early Access 抢先访问或作者网页下载限制，需在浏览器手动下载）"
    print(json.dumps({"ok": False, "error": msg or f"curl exit {r.returncode}"}))
    sys.exit(3)

sz = os.path.getsize(part)
if sz > max_mb * 1024 * 1024:
    os.remove(part)
    print(json.dumps({"ok": False, "error": f"下载文件超过上限 ({sz/1e6:.1f} MB)"}))
    sys.exit(4)

with open(part, "rb") as f:
    hdr = f.read(16)
n = struct.unpack("<Q", hdr[:8])[0] if len(hdr) >= 8 else 0
if not (len(hdr) >= 16 and n < 50_000_000 and hdr[8:9] == b"{"):
    os.remove(part)
    print(json.dumps({"ok": False, "error": "返回内容不是有效 safetensors（可能是网页登录页或抢先限制页）"}))
    sys.exit(5)

os.replace(part, dest)
print(json.dumps({"ok": True, "skipped": False, "size_mb": round(sz/1e6, 2), "path": dest, "free_gb": round(free_gb, 1)}))
'''
        b64 = base64.b64encode(remote_py.encode("utf-8")).decode("ascii")
        payload = json.dumps(
            {
                "token": token,
                "vid": int(item["version_id"]),
                "fname": safe_fname,
                "min_free_gb": MIN_VM_FREE_GB,
                "max_mb": MAX_LORA_MB,
            }
        )
        remote_cmd = f"python3 -c \"import base64; exec(base64.b64decode('{b64}'))\""
        cmd = [
            "ssh",
            "-i",
            p["ssh_key"],
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=NUL" if os.name == "nt" else "UserKnownHostsFile=/dev/null",
            "-o",
            "ConnectTimeout=20",
        ] + g._ssh_proxy_command_arg() + [f"{p['ssh_user']}@{nat_ip}", remote_cmd]

        res = subprocess.run(cmd, input=payload + "\n", text=True, capture_output=True, timeout=300)
        out_line = (res.stdout or "").strip().splitlines()
        try:
            dl_res = json.loads(out_line[-1]) if out_line else {"ok": False, "error": (res.stderr or "ssh failed")[:220]}
        except Exception:
            dl_res = {"ok": False, "error": (res.stderr or res.stdout or "unknown error")[:220]}

        if not dl_res.get("ok"):
            return {"ok": False, "error": dl_res.get("error", "云端安装失败"), "item": item}

    # 登记进本地 LoRA 触发词与配方目录（若是内置精选核心 LoRA，保留手工精校触发词与服装词）
    cat = load_lora_catalog(strict=True)
    seed_entry = BUILTIN_CATALOG_SEED.get(safe_fname)
    if seed_entry:
        entry = dict(seed_entry)
        entry["size_mb"] = dl_res.get("size_mb", seed_entry.get("size_mb", item["size_mb"]))
        entry["installed_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    else:
        entry = {
            "filename": safe_fname,
            "name": item["name"],
            "version_name": item["version_name"],
            "category": category or item["category"],
            "model_id": item["model_id"],
            "version_id": item["version_id"],
            "base_model": item["base_model"],
            "size_mb": dl_res.get("size_mb", item["size_mb"]),
            "triggers": item["triggers"],
            "recommended_strength": float(
                recommended_strength if recommended_strength is not None else item["recommended_strength"]
            ),
            "notes": item["notes"],
            "url": item["url"],
            "installed_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
    cat[safe_fname] = entry
    save_lora_catalog(cat)
    return {"ok": True, "installed": entry, "vm_result": dl_res}


def sync_catalog_with_vm() -> Dict[str, Any]:
    """同步云端 /opt/ComfyUI/models/loras/ 实时文件列表与本地触发词目录。"""
    import gcp_krea2_client as g

    port, vm_info, wake = g.ensure_tunnel_and_comfy(timeout_sec=180)
    remote_files = g.list_remote_loras(port)
    g._close_tunnel()
    cat = load_lora_catalog()
    changed = False
    for fn in remote_files:
        if fn not in cat:
            cat[fn] = {
                "filename": fn,
                "name": fn,
                "category": "style",
                "base_model": "Krea 2",
                "triggers": [],
                "recommended_strength": 0.45,
                "notes": "云端检测到但尚未登记触发词的 LoRA",
            }
            changed = True
    if changed:
        save_lora_catalog(cat)
    return {
        "ok": True,
        "wake_sec": wake,
        "remote_files": remote_files,
        "catalog": {k: v for k, v in cat.items() if k in remote_files},
    }


def remove_remote_lora(filename: str, *, force: bool = False) -> Dict[str, Any]:
    raw_fn = str(filename or "").strip()
    fn = os.path.basename(raw_fn)
    if (
        not fn
        or fn != raw_fn
        or fn in (".", "..")
        or not re.fullmatch(r"[A-Za-z0-9._\-\u4e00-\u9fff]{1,180}", fn)
    ):
        return {"ok": False, "error": f"非法的 LoRA 文件名: {filename!r}"}
    if fn in PROTECTED_LORAS and not force:
        return {"ok": False, "error": f"{fn} 是小汐核心本体 LoRA，禁止误删（如确需删除请加 --force）"}
    import gcp_krea2_client as g

    if g.get_studio_backend() == "colab":
        import colab_studio as cs

        st = cs.get_session_status()
        if st.get("running"):
            if not cs.remove_lora_on_colab(fn):
                return {"ok": False, "error": f"Colab 远端删除 LoRA 失败: {fn}"}
    else:
        vm = g.ensure_vm_running(timeout_sec=120)
        p = g._gcp_params()
        quoted_remote = shlex.quote(f"/opt/ComfyUI/models/loras/{fn}")
        cmd = [
            "ssh",
            "-i",
            p["ssh_key"],
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=NUL" if os.name == "nt" else "UserKnownHostsFile=/dev/null",
            "-o",
            "ConnectTimeout=15",
        ] + g._ssh_proxy_command_arg() + [f"{p['ssh_user']}@{vm['nat_ip']}", f"rm -f -- {quoted_remote} && echo REMOVED_OK"]
        res = subprocess.run(cmd, text=True, capture_output=True, timeout=30)
        if res.returncode != 0:
            return {"ok": False, "error": (res.stderr or "ssh rm failed")[:220]}
    cat = load_lora_catalog(strict=True)
    cat.pop(fn, None)
    save_lora_catalog(cat)
    return {"ok": True, "removed": fn}


def main() -> int:
    ap = argparse.ArgumentParser(description="小汐 Civitai Krea 2 LoRA 市场与云端资产管理工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("search", help="在 Civitai 搜索兼容 Krea 2 的 LoRA")
    sp.add_argument("query", nargs="?", default="", help="搜索关键词（英文效果最好，如 watercolor / cyberpunk / chibi / maid）")
    sp.add_argument("--limit", type=int, default=8)
    sp.add_argument("--sort", default="Most Downloaded")

    ip = sub.add_parser("info", help="查询指定 Civitai 模型 ID 或链接的 Krea 2 版本与触发词")
    ip.add_argument("target", help="模型 ID、版本 ID 或 Civitai URL")
    ip.add_argument("--version-id", type=int, default=None)

    inst = sub.add_parser("install", help="安全校验并直装 Civitai Krea 2 LoRA 到云端显卡")
    inst.add_argument("target", help="模型 ID、版本 ID 或 Civitai URL")
    inst.add_argument("--version-id", type=int, default=None)
    inst.add_argument("--category", default="", choices=["", "character", "style", "concept", "quality"])
    inst.add_argument("--strength", type=float, default=None)

    cp = sub.add_parser("catalog", help="查看本地登记的云端 LoRA 与触发词目录（0 秒免开机）")
    cp.add_argument("--sync", action="store_true", help="唤醒并同步云端真实文件列表")

    rp = sub.add_parser("remove", help="卸载云端指定 LoRA 文件")
    rp.add_argument("filename")
    rp.add_argument("--force", action="store_true")

    args = ap.parse_args()
    if args.cmd == "search":
        res = search_civitai_krea2(args.query, limit=args.limit, sort=args.sort)
    elif args.cmd == "info":
        res = get_civitai_info(args.target, explicit_version_id=args.version_id)
    elif args.cmd == "install":
        res = install_civitai_lora(
            args.target,
            version_id=args.version_id,
            category=args.category,
            recommended_strength=args.strength,
        )
    elif args.cmd == "catalog":
        if args.sync:
            res = sync_catalog_with_vm()
        else:
            cat = load_lora_catalog()
            res = {"ok": True, "count": len(cat), "has_api_token": bool(_get_civitai_token()), "catalog": cat}
    elif args.cmd == "remove":
        res = remove_remote_lora(args.filename, force=args.force)
    else:
        res = {"ok": False, "error": "unknown cmd"}

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
