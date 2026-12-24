"""core.config 的单测：能力块 schema（providers 注册表 + plot/cast/narration/match/tavily/tts）。"""
import os
import pathlib

import pytest

from film_narrator.core import config


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """把 CONFIG_PATH 指到临时文件，返回写配置的函数。"""
    def _write(text):
        p = tmp_path / "config.toml"
        p.write_text(text, encoding="utf-8")
        monkeypatch.setattr(config, "CONFIG_PATH", p)
        config._cache.update(sig=None, data={}, error="")
        return p
    return _write


def test_missing_file_is_quiet(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "absent.toml")
    config._cache.update(sig=None, data={}, error="")
    assert config.exists() is False
    assert config.load() == {}
    assert config.error() == ""


def test_syntax_error_not_fatal(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    p.write_text("[plot\nbroken", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", p)
    config._cache.update(sig=None, data={}, error="")
    assert config.load() == {}
    assert config.error()                    # 供 doctor 报告
    assert "toml" in config.error().lower() or "Toml" in config.error()


def test_capability_blocks_active_and_alts(cfg):
    cfg('''
[providers.dashscope]
api_key = "sk-ds"

[narration]
provider = "dashscope"
model = "kimi-k3.1-pro"
alternatives = ["qwen4-max", "kimi-k3.1-pro"]

[cast]
base_url = "https://api.deepseek.com/v1"
api_key = "sk-dp"
model = "deepseek-chat"
''')
    m = config.capability_blocks()
    # 去重：active 在前，重复模型名只留一份
    assert [p["model"] for p in m["narration"]["profiles"]] == ["kimi-k3.1-pro", "qwen4-max"]
    assert m["narration"]["active"] == "kimi-k3.1-pro"
    # 行内 base_url+api_key 的匿名端点也要进 base_for，key 解析得到
    assert m["cast"]["profiles"][0]["base"] == "https://api.deepseek.com/v1"
    assert config.key_for_base_url("https://api.deepseek.com/v1") == "sk-dp"
    assert config.key_for_base_url("https://dashscope.aliyuncs.com/compatible-mode/v1") == "sk-ds"


def test_provider_name_routes_base(cfg):
    cfg('''
[providers.zhipu]
base_url = "https://open.bigmodel.cn/api/paas/v4"
api_key = "sk-zp"

[match]
provider = "zhipu"
model = "glm-4.7"
''')
    prof = config.capability_blocks()["match"]["profiles"][0]
    assert prof["base"] == "https://open.bigmodel.cn/api/paas/v4"
    assert config.key_for_base_url("https://open.bigmodel.cn/api/paas/v4") == "sk-zp"


def test_plot_key_shortname_wins(cfg, monkeypatch):
    monkeypatch.delenv("SCRIPT_API_KEY", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    cfg('''
[providers.dashscope]
api_key = "sk-ds"

[plot]
provider = "dashscope"
api_key = "sk-omni"
''')
    assert config.keys()["SCRIPT_API_KEY"] == "sk-omni"
    assert config.keys()["DASHSCOPE_API_KEY"] == "sk-ds"


def test_keys_flatten_from_registry_and_inline(cfg, monkeypatch):
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    cfg('''
[providers.dashscope]
api_key = "sk-ds"
[providers.ark]
api_key = "sk-ark"
''')
    env = config.keys()
    assert env["DASHSCOPE_API_KEY"] == "sk-ds"
    assert env["ARK_API_KEY"] == "sk-ark"


def test_tavily_key_and_depth(cfg, monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_SEARCH_DEPTH", raising=False)
    cfg('[tavily]\napi_key = "tvly-x"\ndepth = "advanced"\n')
    assert config.keys()["TAVILY_API_KEY"] == "tvly-x"
    assert config.advanced()["TAVILY_SEARCH_DEPTH"] == "advanced"


def test_tts_engine_and_keys(cfg, monkeypatch):
    for n in ("MOSS_API_KEY", "BAIDU_API_KEY", "BAIDU_SECRET_KEY"):
        monkeypatch.delenv(n, raising=False)
    cfg('''
[tts]
engine = "moss"
api_key = "sk-moss"
baidu_api_key = "ak"
baidu_secret_key = "sk"
''')
    assert config.tts_engine() == "moss"
    env = config.keys()
    assert env["MOSS_API_KEY"] == "sk-moss"
    assert env["BAIDU_API_KEY"] == "ak" and env["BAIDU_SECRET_KEY"] == "sk"


def test_plot_params(cfg):
    cfg('''
[plot]
model = "qwen3.8-omni-flash"
thinking = "budget"
thinking_budget = 6000
frames = 150
units = 90
max_output_tokens = 30000
concurrency = 5
''')
    p = config.plot_params()
    assert p == {"thinking": "budget", "budget": 6000, "frames": 150,
                 "units": 90, "output": 30000, "concurrency": 5}


def test_plot_model_locked(cfg):
    cfg('[plot]\nmodel = "some-other-vision"\n')
    assert any("固定" in w for w in config.warnings())


def test_plot_bad_thinking_warns(cfg):
    cfg('[plot]\nthinking = "superb"\n')
    assert any("thinking" in w for w in config.warnings())


def test_inline_base_url_without_key(cfg):
    cfg('[cast]\nbase_url = "https://x.example/v1"\nmodel = "m"\n')
    assert any("api_key" in w for w in config.warnings())


def test_provider_missing_base(cfg):
    cfg('[providers.x]\napi_key = "k"\n')
    assert any("providers.x" in w for w in config.warnings())


def test_provider_unused(cfg):
    cfg('''
[providers.zhipu]
base_url = "https://open.bigmodel.cn/api/paas/v4"
api_key = "k"

[narration]
model = "kimi-k3.1-pro"
''')
    assert any("未被引用" in w for w in config.warnings())


def test_unknown_section_and_key(cfg):
    cfg('''
[keys]
dashscope = "legacy"

[plot]
color = "red"
''')
    ws = config.warnings()
    assert any("[keys]" in w for w in ws)
    assert any("plot.color" in w for w in ws)


def test_empty_value_means_unset(cfg):
    cfg('[providers.dashscope]\napi_key = "   "\n')
    assert config.keys() == {}


def test_secrets_key_precedence(monkeypatch, tmp_path):
    # env 优先于 config；config 是兜底
    from film_narrator.core import secrets
    cfgp = tmp_path / "config.toml"
    cfgp.write_text('[providers.dashscope]\napi_key = "cfg-val"\n', encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", cfgp)
    config._cache.update(sig=None, data={}, error="")
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    assert secrets.key("DASHSCOPE_API_KEY") == "cfg-val"
    monkeypatch.setenv("DASHSCOPE_API_KEY", "env-wins")
    assert secrets.key("DASHSCOPE_API_KEY") == "env-wins"


def test_template_self_validates(tmp_path, monkeypatch):
    """仓库里的 config.example.toml 必须能被新解析器读懂且无告警。"""
    import shutil
    src = pathlib.Path(__file__).resolve().parents[1] / "config.example.toml"
    dst = tmp_path / "config.toml"          # tmp_path 跨平台，Windows CI 上没有 /tmp
    shutil.copy(src, dst)
    monkeypatch.setattr(config, "CONFIG_PATH", dst)
    config._cache.update(sig=None, data={}, error="")
    assert config.error() == ""
    assert config.warnings() == []
    blocks = config.capability_blocks()
    assert blocks["plot"]["active"] == "qwen3.8-omni-flash"
    assert config.providers()["dashscope"]["api_key"] == ""
    assert config.tts_engine() == "edge"


# ── 写入侧护栏：界面上的引号不得把整份配置写坏 ──────────────────────────
def test_safe_scalar_blocks_toml_breakers():
    for bad in ('a"b', "a\\b", "a\nb", 'sk-x"; evil = "y'):
        with pytest.raises(ValueError):
            config.safe_scalar(bad, "API Key")
    assert config.safe_scalar("qwen3.8-omni-flash") == "qwen3.8-omni-flash"
    assert config.safe_scalar("deepseek-ai/DeepSeek-V3") == "deepseek-ai/DeepSeek-V3"


def test_save_text_refuses_invalid_toml_and_keeps_file(cfg):
    p = cfg('[providers.dashscope]\napi_key = "keepme"\n')
    before = p.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        config.save_text('[providers.dashscope]\napi_key = "x"; evil = "y"\n')
    assert p.read_text(encoding="utf-8") == before      # 原内容一字未动
    assert config.providers()["dashscope"]["api_key"] == "keepme"


def test_save_text_writes_valid_toml_and_clears_cache(cfg):
    p = cfg("[providers.dashscope]\napi_key = \"old\"\n")
    config.save_text('[providers.dashscope]\napi_key = "new"\n')
    assert config.providers()["dashscope"]["api_key"] == "new"
    assert not list(p.parent.glob("*.tmp"))             # 不留临时文件


def test_save_text_is_private_when_secrets_written(cfg):
    p = cfg("[providers.dashscope]\napi_key = \"x\"\n")
    p.chmod(0o644)
    config.save_text('[providers.dashscope]\napi_key = "secret"\n')
    # Windows 不实现 POSIX 权限位（恒为 0o666），与仓库其它用例同样跳过该断言
    if os.name != "nt":
        assert p.stat().st_mode & 0o077 == 0        # 含密钥，不能全局可读
    assert not list(p.parent.glob("*.tmp"))
