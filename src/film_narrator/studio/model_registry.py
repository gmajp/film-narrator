"""模型登记层：模型配置的唯一读取解析与唯一写入通道。

职责边界
    真源    ~/.film-narrator/<task>.json —— 生成时实际读取的档案，可表达跨厂商列表
    镜像    config.toml 的 [task] 块 —— 声明，供设置页展示与 doctor 校验；
            一个块只能表达一个端点（core.config._block_rows 整块共用 base），
            所以它表达不了跨厂商列表，只回写它能表达的那部分
    凭据    config.toml 的 [providers.*] —— 密钥唯一存放处，档案不复制一份

读取只有一个解析器
    target(task) -> (model, base, key)
    active() 与 listing() 都是它的派生视图。界面与生成执行必须调同一个入口，
    否则会出现"界面显示一个模型、实际调用另一个"。

写入只有三个入口，且都在同一把锁内串行
    select(task, model)      切换生效模型，必要时按已登记厂商建档
    declare(provider, names) 设置页提交某厂商的模型列表（含删除）
    adopt(task)              把 config 声明补进档案

mirror() 只由上面三者内部调用：档案是事实，声明是投影，方向不能反。
"""

import os
import tempfile
import threading

from film_narrator.core import config as _cfg
from film_narrator.studio import model_settings as _ms

TEXT_TASKS = _ms.TEXT_TASKS

# 可重入锁：select() 内部会再调 mirror()，用 RLock 避免自锁。
# 创作台是多线程 HTTP 服务，config 与档案都是「读-改-写」，不串行化会丢更新。
_LOCK = threading.RLock()


def _locked(fn):
    """公开入口统一串行化：config 与档案都是读-改-写，并发下会互相覆盖。"""
    import functools

    @functools.wraps(fn)
    def inner(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)
    return inner


# ── 读 ────────────────────────────────────────────────────────────────
def _ensure(task):
    """首次读取按默认表播种，使"初始默认选中"真实存在。

    这不是运行时兜底：播种之后档案文件就是唯一事实，界面显示它、生成用它，
    绝不在调用时刻再偷偷替换成别的模型。
    """
    try:
        _ms.ensure(task, _ms.seed(task, _key_for_base))
    except Exception as exc:
        # 不抛：播种失败时调用方会拿到空档案并给出「未选择」提示；
        # 但也不能完全静默，否则配置写坏了没人知道原因。
        print("[model-registry] 播种 %s 档案失败: %s" % (task, str(exc)[:120]))


def _key_for_base(base):
    """按端点取密钥，统一走 core.secrets：先环境变量，再 config [providers]。

    这里不再接受宿主注入的解析函数——那会让同一份档案在不同调用顺序下得出
    不同的"是否可用"结论。
    """
    try:
        from film_narrator.core import secrets as _sec
        return _sec.key_for_base(base)
    except Exception:
        return ""


def _rows(task):
    """该任务的模型档案行（不含密钥）。

    注意 model_settings 两个 API 的返回顺序不一致：
    options() -> (active, rows)，entries() -> (rows, active)。
    这里统一封装，调用方不再手工解包。
    """
    return _ms.options(task)[1]


def _cur(task):
    """该任务当前生效档案的 id。"""
    return _ms.options(task)[0]


@_locked
def active(task):
    """该任务当前生效的模型名（target 的派生视图）。"""
    return target(task)[0]


@_locked
def listing(task):
    """该任务档案里全部模型名（含未生效的备选）。"""
    _ensure(task)
    return [str(r.get("model") or "") for r in _rows(task) if r.get("model")]


def provider_of_base(base):
    """按端点反查已登记的厂商名。"""
    want = (base or "").strip().rstrip("/")
    if not want:
        return ""
    for name, p in _cfg.providers().items():
        if (p.get("base_url") or "").rstrip("/") == want:
            return name
    return ""


def _provider_base(name):
    return (_cfg.providers().get(name) or {}).get("base_url") or ""


# ── config.toml 写入 ───────────────────────────────────────────────────
def _set_block_fields(task, fields):
    """就地更新 [task] 块里的若干键，保留原有缩进与注释。

    块不存在时在文件末尾补一个：删过块也要能记录选择，否则镜像会静默失效。
    调用方需持有 _LOCK。
    """
    from film_narrator.core.config import CONFIG_PATH

    if not CONFIG_PATH.exists():
        return
    lines = CONFIG_PATH.read_text(encoding="utf-8").splitlines()
    head = "[%s]" % task
    try:
        start = next(i for i, ln in enumerate(lines) if ln.strip() == head)
    except StopIteration:
        # 块被删掉也要能记录选择，否则镜像会静默失效
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(head)
        start = len(lines) - 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("[")),
               len(lines))
    for key, val in fields.items():
        if isinstance(val, list):
            for x in val:
                _cfg.safe_scalar(x, "模型名")
            rendered = "[" + ", ".join('"%s"' % x for x in val) + "]"
        else:
            _cfg.safe_scalar(val, "模型名")
            rendered = '"%s"' % val
        idx = None
        for i in range(start + 1, end):
            st = lines[i].strip()
            if st.startswith("#") or not st:
                continue
            if st.split("=", 1)[0].strip() == key:
                idx = i
                break
        if idx is None:
            lines.insert(end, "%s = %s" % (key, rendered))
            end += 1
        else:
            indent = lines[idx][: len(lines[idx]) - len(lines[idx].lstrip())]
            lines[idx] = "%s%s = %s" % (indent, key, rendered)
    _cfg.save_text("\n".join(lines) + "\n")


def _clear_cfg_cache():
    """让 core.config 的 mtime 缓存失效，下次读取拿到新内容。"""
    try:
        _cfg._cache.update(sig=None, data={}, error="")
    except Exception:
        pass


# ── 变更 ───────────────────────────────────────────────────────────────
def _find(rows, name):
    for r in rows:
        if name in (r.get("model"), r.get("label")):
            return r
    return {}


def _declared(model):
    """该模型是否已在 config 的某个能力块里登记（设置页登记的模型即在此）。

    只认显式登记，不按名字猜端点：否则任意拼错的模型名都会被建档，
    「未知模型一律拒绝」的契约就形同虚设。
    """
    try:
        blocks = _cfg.capability_blocks()
    except Exception:
        return "", ""
    for blk in blocks.values():
        for row in blk.get("profiles") or []:
            if str(row.get("model") or "").strip() == model:
                base = (row.get("base") or "").rstrip("/")
                if base:
                    return base, (row.get("key") or _key_for_base(base))
    return "", ""


def _dedup_key(task, pid):
    """档案 key 若能由 [providers.*] 推出就清空，避免同一把密钥多落一份磁盘文件。

    约定：config.toml 是密钥的唯一存放处；档案里的空 key 由读取侧按 base 现取
    （见 studio_server._text_profile）。
    """
    raw = _ms._raw(task)
    changed = False
    for row in raw.get("profiles") or []:
        if row.get("id") != pid or not row.get("key"):
            continue
        if provider_of_base(row.get("base") or ""):
            row["key"] = ""
            changed = True
    if changed:
        _ms._write(_ms.path(task), raw)
        _clear_cfg_cache()
    return changed


@_locked
def select(task, model, provider=""):
    """把 task 的生效模型切到 model；档案里没有则按已登记厂商补建档。

    成功返回 {"ok": True, ...}；失败抛 ValueError，由调用方转成界面文案。
    """
    if task not in TEXT_TASKS:
        raise ValueError("未知任务: %s" % task)
    _ensure(task)
    name = (model or "").strip()
    if not name:
        raise ValueError("模型名不能为空")

    rows, cur = _rows(task), _cur(task)
    hit = next((r for r in rows if name in (r.get("id"), r.get("model"), r.get("label"))), {})
    created = False
    if not hit:
        # 建档只在两种情况下允许：config 登记过该模型，或调用方显式指定了厂商
        if provider:
            base = _provider_base(provider)
            key = _key_for_base(base) if base else ""
        else:
            base, key = _declared(name)
        if not base or not key:
            raise ValueError("模型 %s 未登记，请先在「设置 · 大模型设置」为对应厂商填好 API Key" % name)
        _ms.save({"task": task, "action": "add", "model": name,
                  "base": base, "key": key, "label": name})
        rows, cur = _rows(task), _cur(task)
        hit = _find(rows, name)
        if not hit:
            raise ValueError("模型 %s 建档失败" % name)
        _dedup_key(task, hit["id"])
        created = True

    if hit["id"] != cur:
        _ms.save({"task": task, "action": "select", "id": hit["id"]})
    mirror(task)
    return {"ok": True, "task": task, "model": name, "id": hit["id"], "created": created}


@_locked
def adopt(task):
    """把 config [task] 声明的模型并入档案（设置页登记了新模型时用）。

    档案是真源，所以这里只补齐缺失候选，不改 active；随后刷新镜像，使
    「config 声明了但没建成档案」的项变成可用。
    """
    if task not in TEXT_TASKS:
        return {"ok": False, "err": "未知任务: %s" % task}
    if not _ms.path(task).exists():
        # 还没建档：不要在这里抢先落盘。首次播种由读取路径(_ensure)按当时的 config 决定，
        # 否则启动时读到的是模板值，之后用户改 config 就再也传不进档案了。
        return {"ok": True, "task": task, "added": 0, "deferred": True}
    rows = _rows(task)
    have = {r.get("model") for r in rows}
    declared = _cfg.capability_blocks().get(task) or {}
    # model_settings 的 add 动作会把 active 指向新建档案，这里先记下原值再还原，
    # 否则"补齐候选"会顺手改掉用户正在用的模型。
    before = _cur(task)
    added = 0
    for row in declared.get("profiles") or []:
        m = str(row.get("model") or "").strip()
        base = (row.get("base") or "").rstrip("/")
        if not m or m in have or not base:
            continue
        key = row.get("key") or _key_for_base(base)
        if not key:
            continue
        try:
            _ms.save({"task": task, "action": "add", "model": m,
                      "base": base, "key": key, "label": m})
            new = next((r for r in _rows(task) if r.get("model") == m), None)
            if new:
                _dedup_key(task, new["id"])
            added += 1
            have.add(m)
        except Exception:
            continue
    if added and before and _cur(task) != before:
        try:
            _ms.save({"task": task, "action": "select", "id": before})
        except Exception:
            pass
    mirror(task)
    return {"ok": True, "task": task, "added": added}


@_locked
def mirror(task):
    """档案 -> config [task]：写 provider / model / 同端点的 alternatives 子集。"""
    if task not in TEXT_TASKS:
        return {"ok": False, "err": "未知任务: %s" % task}
    prof = _ms.read(task) or {}
    model = str(prof.get("model") or "")
    if not model:
        return {"ok": False, "err": "该任务还没有可用模型档案"}
    base = (prof.get("base") or "").rstrip("/")
    pname = provider_of_base(base)
    rows = _rows(task)
    alts = [r.get("model") for r in rows
            if r.get("model") and r.get("model") != model
            and (r.get("base") or "").rstrip("/") == base]
    fields = {"model": model, "alternatives": alts[: _ms.MAX_PROFILES]}
    if pname:
        fields["provider"] = pname
    _set_block_fields(task, fields)
    return {"ok": True, "task": task, "model": model, "alternatives": alts}


@_locked
def target(task, prefer=""):
    """该任务实际会调用的 (model, base, key)。

    prefer 用于项目级覆盖（如剪辑台的 matching_model.json）：命中档案则用它，
    命中不到就原样返回模型名、端点留空，由调用方报错——不按名字猜端点。
    """
    _ensure(task)
    # 必须走 entries()（含 key）：options() 是对外脱敏列表，档案自带的自定义密钥会被丢掉。
    # 注意两者返回顺序相反：entries() -> (rows, active)，options() -> (active, rows)。
    rows, cur = _ms.entries(task)
    want = (prefer or "").strip()
    if want:
        hit = next((r for r in rows if want in (r.get("model"), r.get("label"))), None)
        if hit is None:
            return want, "", ""
    else:
        hit = next((r for r in rows if r.get("id") == cur), None)
        if hit is None:
            return "", "", ""
    base = (hit.get("base") or "").rstrip("/")
    key = hit.get("key") or _key_for_base(base)
    return hit["model"], base, key


@_locked
def _block_provider(task):
    try:
        return str(_cfg.block(task).get("provider") or "").strip()
    except Exception:
        return ""


@_locked
def declare(provider, names):
    """设置页提交某厂商的模型列表：首个为生效项，其余为备选。

    这是「设置页改模型」的唯一入口——先写声明，再采纳进档案，最后把档案
    镜像回 config，使两侧收敛；调用方不得自己改 config 的 [task] 块。
    """
    # 厂商名的合法性由调用方（设置页接口）校验，这里不重复维护一份名单
    picked = [str(x).strip() for x in (names or []) if str(x).strip()]
    base = (_provider_base(provider) or "").rstrip("/")
    keep = set(picked)
    touched, added, removed = [], 0, 0
    for task in TEXT_TASKS:
        if _block_provider(task) != provider:
            continue
        if not picked:
            # 全删：清掉该厂商端点下的档案与声明，任务回到"未选择"，
            # 生成入口随即被拦住——这才符合"界面显示什么就是什么"。
            for row in _rows(task):
                if (row.get("base") or "").rstrip("/") == base:
                    try:
                        _ms.save({"task": task, "action": "remove", "id": row["id"]})
                        removed += 1
                    except Exception:
                        continue
            _set_block_fields(task, {"model": "", "alternatives": []})
            touched.append(task)
            continue
        _set_block_fields(task, {"model": picked[0], "alternatives": picked[1:]})
        out = adopt(task)
        added += out.get("added", 0) or 0
        # 提交某厂商的模型列表改变的是「可选集合」，不该顺手重置各环节已选好的模型：
        # 原生效项仍在新列表里就保留，只有它被删掉了才回落到列表首项。
        cur = active(task)
        want = cur if cur in keep else picked[0]
        if want != cur:
            # 顺序很关键：先把 active 切进新列表再裁剪；反过来会让被删的旧生效
            # 模型留在档案里，随后 mirror() 又把它写回 alternatives。
            try:
                select(task, want)
            except ValueError:
                pass
        if base:
            for row in _rows(task):
                mdl = row.get("model")
                if not mdl or mdl in keep:
                    continue
                if (row.get("base") or "").rstrip("/") != base:
                    continue
                if mdl == active(task):
                    continue                 # 切换失败的兜底，避免把任务清空
                try:
                    _ms.save({"task": task, "action": "remove", "id": row["id"]})
                    removed += 1
                except Exception:
                    continue
            mirror(task)                     # 裁剪后重新回写声明
        touched.append(task)
    return {"ok": True, "tasks": touched, "added": added, "removed": removed}


def sync_all():
    """启动/自检时把三个文本任务全部对齐：先采纳声明，再刷新镜像。"""
    out = {}
    for task in TEXT_TASKS:
        try:
            if not _ms.path(task).exists():
                out[task] = {"deferred": True}      # 未建档：留给首次读取按当时的 config 播种
                continue
            adopt(task)
            out[task] = {"active": active(task), "models": listing(task)}
        except Exception as exc:
            out[task] = {"err": str(exc)[:120]}
    return out
