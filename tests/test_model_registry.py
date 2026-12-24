"""模型登记层：档案与 config.toml 的双向一致性。"""

import json

import pytest

from film_narrator.core import config as cfg
from film_narrator.studio import model_registry as reg
from film_narrator.studio import model_settings as ms

DASH = "https://dashscope.aliyuncs.com/compatible-mode/v1"
ARK = "https://ark.cn-beijing.volces.com/api/v3"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """档案与 config 都落在 tmp_path，互不污染真实用户目录。"""
    home = tmp_path / ".film-narrator"
    home.mkdir()
    monkeypatch.setattr(ms, "HOME", home)
    monkeypatch.setattr(cfg, "CONFIG_PATH", home / "config.toml")
    cfg._cache.update(sig=None, data={}, error="")
    return home


def _write_cfg(home, text):
    (home / "config.toml").write_text(text, encoding="utf-8")
    cfg._cache.update(sig=None, data={}, error="")


def _seed(task, rows, active=""):
    """直接落盘档案，等价于 model_settings.ensure 的首次生成：
    save(add) 强制要求 key，而真实档案里空 key（由 [providers.*] 现取）是常态。"""
    import hashlib

    def pid(model, base):
        return hashlib.sha1(f"{model}\n{base}".encode()).hexdigest()[:8]

    profiles = [{"id": pid(r["model"], r["base"]), "label": r.get("label", r["model"]),
                 "model": r["model"], "base": r["base"], "key": r.get("key", "")} for r in rows]
    data = {"v": 1, "active": active or (profiles[0]["id"] if profiles else ""),
            "profiles": profiles}
    ms.HOME.mkdir(parents=True, exist_ok=True)
    ms.path(task).write_text(json.dumps(data), encoding="utf-8")


def _block(home, task):
    lines = (home / "config.toml").read_text(encoding="utf-8").splitlines()
    i = lines.index(f"[{task}]")
    return "\n".join(lines[i:])


def test_select_by_id_updates_both_sides(env):
    """档案 id 是原契约，切换后 config 必须同步。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[narration]\n'
                    '    provider = "dashscope"\nmodel = "a"\nalternatives = ["b"]\n')
    _seed("narration", [{"model": "a", "base": DASH, "key": "sk-dummy"},
                        {"model": "b", "base": DASH, "key": "sk-dummy"}])
    rows = reg.listing("narration")
    assert rows == ["a", "b"]
    pid = next(r["id"] for r in ms.options("narration")[1] if r["model"] == "b")

    out = reg.select("narration", pid)
    assert out["ok"] and out["created"] is False
    assert reg.active("narration") == "b"
    assert 'model = "b"' in _block(env, "narration")
    assert '"b"' not in _block(env, "narration").split("alternatives")[1].splitlines()[0]


def test_select_by_name_matches_existing_profile(env):
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n')
    _seed("narration", [{"model": "kimi", "base": DASH, "key": "sk-dummy"},
                        {"model": "deepseek", "base": DASH, "key": "sk-dummy"}])
    assert reg.select("narration", "deepseek")["ok"] is True
    assert reg.active("narration") == "deepseek"


def test_unknown_model_is_rejected_not_invented(env):
    """未登记的模型名必须拒绝——否则拼错的名字会静默建档并被当成有效配置。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n')
    _seed("narration", [{"model": "a", "base": DASH, "key": "sk-dummy"}])
    with pytest.raises(ValueError):
        reg.select("narration", "totally-made-up")
    assert reg.listing("narration") == ["a"]
    assert reg.active("narration") == "a"


def test_declared_model_gets_profile_on_select(env):
    """设置页登记过但还没建档的模型：选中时应补建，而不是报"不在档案里"。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[narration]\n'
                    '    provider = "dashscope"\nmodel = "a"\n'
                    'alternatives = ["a", "new-model"]\n')
    _seed("narration", [{"model": "a", "base": DASH, "key": "sk-dummy"}])
    out = reg.select("narration", "new-model")
    assert out["ok"] and out["created"] is True
    assert reg.active("narration") == "new-model"


def test_adopt_adds_declared_models_but_keeps_active(env):
    """补齐候选不得顺手改掉用户正在用的模型。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[narration]\n'
                    '    provider = "dashscope"\nmodel = "keepme"\n'
                    'alternatives = ["keepme", "extra"]\n')
    _seed("narration", [{"model": "keepme", "base": DASH, "key": "sk-dummy"}])
    out = reg.adopt("narration")
    assert out["added"] == 1
    assert "extra" in reg.listing("narration")
    assert reg.active("narration") == "keepme"


def test_mirror_keeps_cross_provider_profiles_out_of_block(env):
    """config 的 [task] 块只能表达一个端点：跨厂商模型留在档案里，不写进块。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n'
                    '[providers.ark]\napi_key = "ark-dummy"\n')
    _seed("narration", [{"model": "qwen", "base": DASH, "key": "sk-dummy"},
                        {"model": "doubao-seed-1", "base": ARK, "key": "ark-dummy"}])
    reg.select("narration", "qwen")
    blk = _block(env, "narration")
    assert 'model = "qwen"' in blk and "doubao-seed-1" not in blk
    assert "doubao-seed-1" in reg.listing("narration")      # 档案侧仍在，生成可用


def test_sync_all_is_idempotent(env):
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[match]\n'
                    '    provider = "dashscope"\nmodel = "qwen-plus"\nalternatives = []\n')
    _seed("match", [{"model": "qwen-plus", "base": DASH, "key": "sk-dummy"}])
    first = json.loads(ms.path("match").read_text(encoding="utf-8"))
    reg.sync_all()
    reg.sync_all()
    second = json.loads(ms.path("match").read_text(encoding="utf-8"))
    assert first["active"] == second["active"]
    assert [r["model"] for r in second["profiles"]] == [r["model"] for r in first["profiles"]]


def test_created_profile_does_not_duplicate_secret(env):
    """端点已在 [providers.*] 登记时，档案 key 必须留空——密钥只存一处。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-secret-aaa"\n\n[narration]\n'
                    '    provider = "dashscope"\nmodel = "a"\n'
                    'alternatives = ["a", "brand-new"]\n')
    _seed("narration", [{"model": "a", "base": DASH, "key": ""}])
    reg.select("narration", "brand-new")
    stored = json.loads(ms.path("narration").read_text(encoding="utf-8"))
    row = next(r for r in stored["profiles"] if r["model"] == "brand-new")
    assert row["key"] == ""
    assert "sk-secret-aaa" not in (ms.path("narration").read_text(encoding="utf-8"))


def test_custom_endpoint_keeps_its_own_key(env):
    """未登记的自定义端点没有别的存放处，key 必须留在档案里，否则无法调用。"""
    custom = "https://my-gateway.example/v1"
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-secret-aaa"\n')
    _seed("narration", [{"model": "a", "base": custom, "key": "sk-own-bbb"}])
    assert reg.select("narration", "a")["ok"] is True
    stored = json.loads(ms.path("narration").read_text(encoding="utf-8"))
    assert stored["profiles"][0]["key"] == "sk-own-bbb"


def test_fresh_install_has_visible_default(env):
    """默认值应作为「初始已选中」出现（可见、可改），而不是运行期静默兜底。"""
    _write_cfg(env, "[providers.dashscope]\napi_key = \"sk-dummy\"\n")
    assert not ms.path("match").exists()
    model, base, key = reg.target("match")
    assert model and base and key
    assert ms.path("match").exists()                 # 首次读取才落盘
    assert reg.active("match") == model


def test_sync_all_does_not_precreate_profiles(env):
    """启动对齐不得抢在用户 config 生效前建档，否则模板值会被烤死。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n')
    reg.sync_all()
    for task in reg.TEXT_TASKS:
        assert not ms.path(task).exists(), task


def test_default_can_be_changed_and_persists(env):
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[match]\n'
                    '    provider = "dashscope"\nmodel = "x"\nalternatives = ["x", "y"]\n')
    _seed("match", [{"model": "x", "base": DASH, "key": "sk-dummy"},
                    {"model": "y", "base": DASH, "key": "sk-dummy"}])
    assert reg.active("match") == "x"
    reg.select("match", "y")
    assert reg.active("match") == "y"
    assert 'model = "y"' in _block(env, "match")


def test_declare_is_the_only_settings_write_path(env):
    """设置页提交模型列表：首个成为生效项，其余进备选，档案同步补齐。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[narration]\n'
                    '    provider = "dashscope"\nmodel = "old"\nalternatives = []\n')
    _seed("narration", [{"model": "old", "base": DASH, "key": "sk-dummy"}])
    out = reg.declare("dashscope", ["qwen-plus", "qwen3.7-flash"])
    assert out["ok"] and "narration" in out["tasks"]
    assert reg.active("narration") == "qwen-plus"
    assert set(reg.listing("narration")) >= {"qwen-plus", "qwen3.7-flash"}
    blk = _block(env, "narration")
    assert 'model = "qwen-plus"' in blk and '"qwen3.7-flash"' in blk


def test_declare_untouched_when_provider_mismatched(env):
    """块绑的是别的厂商时不得被改写。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n'
                    '[providers.ark]\napi_key = "ark-x"\n\n[narration]\n'
                    '    provider = "ark"\nmodel = "doubao-seed-2.1-pro"\nalternatives = []\n')
    _seed("narration", [{"model": "doubao-seed-2.1-pro", "base": ARK, "key": "ark-x"}])
    reg.declare("dashscope", ["qwen-plus"])
    assert 'model = "doubao-seed-2.1-pro"' in _block(env, "narration")


def test_concurrent_selects_keep_consistency(env):
    """多线程服务下并发切换，最终状态必须是某个合法档案，且 config 可解析。"""
    import threading

    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[narration]\n'
                    '    provider = "dashscope"\nmodel = "a"\nalternatives = ["a", "b", "c"]\n')
    _seed("narration", [{"model": "a", "base": DASH, "key": "sk-dummy"},
                        {"model": "b", "base": DASH, "key": "sk-dummy"},
                        {"model": "c", "base": DASH, "key": "sk-dummy"}])
    errs = []

    def worker(name):
        try:
            for _ in range(6):
                reg.select("narration", name)
        except Exception as exc:            # pragma: no cover - 失败时便于定位
            errs.append(str(exc))

    ts = [threading.Thread(target=worker, args=(n,)) for n in ("a", "b", "c")]
    [x.start() for x in ts]
    [x.join() for x in ts]
    assert not errs
    assert reg.active("narration") in {"a", "b", "c"}
    # config 没被写坏，且没有残留临时文件
    assert cfg.load().get("narration")
    assert not list(env.glob("*.tmp"))


def test_select_mirrors_active_into_config(env):
    """工序页选了模型，config 必须跟着变——两侧不能各说各话。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[match]\n'
                    '    provider = "dashscope"\nmodel = "x"\nalternatives = ["x", "y"]\n')
    _seed("match", [{"model": "x", "base": DASH, "key": "sk-dummy"},
                    {"model": "y", "base": DASH, "key": "sk-dummy"}])
    reg.select("match", "y")
    assert cfg.block("match").get("model") == "y"


def test_display_and_execution_share_one_resolution(env):
    """「所见即所跑」的机器可验证形式：显示用的 active 与执行用的 target 必须同源。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[cast]\n'
                    '    provider = "dashscope"\nmodel = "a"\nalternatives = ["a", "b"]\n')
    _seed("cast", [{"model": "a", "base": DASH, "key": "sk-dummy"},
                   {"model": "b", "base": DASH, "key": "sk-dummy"}])
    for _ in range(3):
        assert reg.active("cast") == reg.target("cast")[0]
        reg.select("cast", "b")
        assert reg.active("cast") == reg.target("cast")[0] == "b"
        reg.select("cast", "a")


def test_unusable_key_makes_configured_false(env):
    """没密钥时 target 的 key 为空——界面 configured 与执行放行条件同口径。"""
    _write_cfg(env, "[providers.dashscope]\napi_key = \"\"\n")
    model, base, key = reg.target("match")
    assert not key
    assert not (model and key)


def test_declare_prunes_removed_models(env):
    """删掉模型再保存必须真的生效：档案不裁剪的话，mirror 会把删掉的又写回 config。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[cast]\n'
                    '    provider = "dashscope"\nmodel = "a"\n'
                    'alternatives = ["a", "b", "c"]\n')
    _seed("cast", [{"model": "a", "base": DASH, "key": "sk-dummy"},
                   {"model": "b", "base": DASH, "key": "sk-dummy"},
                   {"model": "c", "base": DASH, "key": "sk-dummy"}])
    out = reg.declare("dashscope", ["a", "b"])
    assert out["ok"] and out["removed"] >= 1
    assert "c" not in reg.listing("cast")                 # 档案里没了
    assert '"c"' not in _block(env, "cast")               # config 里也没被写回来


def test_declare_keeps_other_vendors_profiles(env):
    """裁剪只针对该厂商端点，别家已配置的模型不能被连带删掉。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n'
                    '[providers.ark]\napi_key = "ark-x"\n\n[narration]\n'
                    '    provider = "dashscope"\nmodel = "kimi"\n'
                    'alternatives = ["kimi", "deepseek"]\n')
    _seed("narration", [{"model": "kimi", "base": DASH, "key": "sk-dummy"},
                        {"model": "deepseek", "base": DASH, "key": "sk-dummy"},
                        {"model": "doubao-seed-2.1-pro", "base": ARK, "key": "ark-x"}])
    reg.declare("dashscope", ["kimi"])
    assert "deepseek" not in reg.listing("narration")
    assert "doubao-seed-2.1-pro" in reg.listing("narration")   # 方舟的保留


def test_declare_can_remove_the_currently_active_model(env):
    """删掉正在用的那个模型也必须生效——以前会跳过裁剪，mirror 又把它写回来。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[cast]\n'
                    '    provider = "dashscope"\nmodel = "kimi"\n'
                    'alternatives = ["kimi", "qwen"]\n')
    _seed("cast", [{"model": "kimi", "base": DASH, "key": "sk-dummy"},
                   {"model": "qwen", "base": DASH, "key": "sk-dummy"}])
    assert reg.active("cast") == "kimi"

    out = reg.declare("dashscope", ["qwen"])          # 把当前生效的 kimi 删掉
    assert out["ok"]
    assert reg.active("cast") == "qwen"
    assert "kimi" not in reg.listing("cast")          # 档案里没了
    blk = _block(env, "cast")
    assert 'model = "qwen"' in blk
    assert "kimi" not in blk                          # 也没被 mirror 写回备选


def test_declare_repeated_save_is_stable(env):
    """同样的列表连存两次，结果不应变化（幂等）。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[match]\n'
                    '    provider = "dashscope"\nmodel = "a"\n'
                    'alternatives = ["a", "b", "c"]\n')
    _seed("match", [{"model": "a", "base": DASH, "key": "sk-dummy"},
                    {"model": "b", "base": DASH, "key": "sk-dummy"},
                    {"model": "c", "base": DASH, "key": "sk-dummy"}])
    reg.declare("dashscope", ["b", "c"])
    first = sorted(reg.listing("match"))
    reg.declare("dashscope", ["b", "c"])
    assert sorted(reg.listing("match")) == first == ["b", "c"]


def test_declare_with_empty_list_clears_the_task(env):
    """全删是有效输入：任务应回到"未选择"，而不是被当成"没改"忽略掉。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[match]\n'
                    '    provider = "dashscope"\nmodel = "a"\n'
                    'alternatives = ["a", "b"]\n')
    _seed("match", [{"model": "a", "base": DASH, "key": "sk-dummy"},
                    {"model": "b", "base": DASH, "key": "sk-dummy"}])
    out = reg.declare("dashscope", [])
    assert out["ok"] and out["removed"] >= 1
    assert reg.active("match") == ""
    assert reg.listing("match") == []
    assert "model" in _block(env, "match")            # 声明被清空而非保留旧值


def test_env_only_key_is_usable_everywhere(env, monkeypatch):
    """密钥只放环境变量时，"能否选用"与"能否调用"必须给同一个答案。

    曾经 select()/adopt() 只查 config，而 target() 先查环境变量，
    于是同一个模型一边报"未登记"、一边被判定为可用。
    """
    from film_narrator.core import secrets as sec
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-from-env")
    _write_cfg(env, "[providers.dashscope]\napi_key = \"\"\n")
    _seed("cast", [{"model": "a", "base": DASH, "key": ""}])

    assert sec.key_for_base(DASH) == "sk-from-env"
    out = reg.select("cast", "a")                 # 不再报"未登记"
    assert out["ok"] is True
    model, base, key = reg.target("cast")
    assert (model, key) == ("a", "sk-from-env")   # 两处口径一致


def test_declare_keeps_a_selection_that_is_still_available(env):
    """设置页改某厂商的模型列表，不该重置环节已经选好的模型。"""
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[cast]\n'
                    '    provider = "dashscope"\nmodel = "b"\n'
                    'alternatives = ["a", "b", "c"]\n')
    _seed("cast", [{"model": "a", "base": DASH, "key": "sk-dummy"},
                   {"model": "b", "base": DASH, "key": "sk-dummy"},
                   {"model": "c", "base": DASH, "key": "sk-dummy"}])
    reg.select("cast", "b")                       # 用户已选 b
    assert reg.active("cast") == "b"
    reg.declare("dashscope", ["a", "b"])          # 删掉 c，b 仍在
    assert reg.active("cast") == "b"              # 保留用户的选择
    assert "c" not in reg.listing("cast")


def test_declare_falls_back_only_when_active_removed(env):
    _write_cfg(env, '[providers.dashscope]\napi_key = "sk-dummy"\n\n[cast]\n'
                    '    provider = "dashscope"\nmodel = "a"\n'
                    'alternatives = ["a", "b"]\n')
    _seed("cast", [{"model": "a", "base": DASH, "key": "sk-dummy"},
                   {"model": "b", "base": DASH, "key": "sk-dummy"}])
    reg.declare("dashscope", ["b"])               # 生效项被删，才回落
    assert reg.active("cast") == "b"
    assert "a" not in reg.listing("cast")
