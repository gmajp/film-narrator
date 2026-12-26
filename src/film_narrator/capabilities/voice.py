"""声音克隆 / 合成适配层：一家厂商一个 adapter，统一接口，便于扩展。

统一约定（失败一律抛 RuntimeError，调用方 try/except 转成 (ok, err)）：
  clone(key, ref_wav_path, name) -> voice_id        # 用参考音频注册一个可复用音色
  synth(key, voice_id, text)      -> mp3_bytes       # 用已注册音色合成一段语音

各厂商的默认端点/模型常量集中在 PROVIDERS 里，settings 与 editor 共用，避免重复实现。
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request


def _http(url, data=None, headers=None, method=None, timeout=120):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _multipart(fields, files):
    """fields: {name: str}; files: {name: (filename, bytes, content_type)} -> (body, boundary)"""
    boundary = f"----fncl{int(time.time() * 1000)}"
    out = bytearray()
    for k, v in fields.items():
        part = (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"'
                f'\r\n\r\n{v}\r\n')
        out += part.encode()
    for k, (fn, blob, ctype) in files.items():
        hdr = (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; '
               f'filename="{fn}"\r\nContent-Type: {ctype}\r\n\r\n')
        out += hdr.encode()
        out += blob + b"\r\n"
    out += (f"--{boundary}--\r\n").encode()
    return bytes(out), boundary


# ---- MOSS (api.mosi.cn) ----
def moss_clone(key, ref_wav_path, name, base="https://api.mosi.cn/v1", model=None):
    if not key:
        raise RuntimeError("未配置 MOSS API Key")
    with open(ref_wav_path, "rb") as f:
        blob = f.read()
    body, bd = _multipart({"name": name or "clone"},
                          {"audio_sample": (os.path.basename(ref_wav_path), blob, "audio/wav")})
    r = json.loads(_http(base + "/audio/voices", data=body, headers={
        "Authorization": "Bearer " + key,
        "Content-Type": "multipart/form-data; boundary=" + bd}))
    vid = r.get("id") or (r.get("voice") or {}).get("id") or r.get("voice_id")
    if not vid:
        raise RuntimeError(f"MOSS 未返回 voice_id：{str(r)[:160]}")
    return str(vid)


def moss_synth(key, voice_id, text, base="https://api.mosi.cn/v1",
               model="moss-tts-2.0-flash-preview"):
    if not key:
        raise RuntimeError("未配置 MOSS API Key")
    if not voice_id:
        raise RuntimeError("尚未克隆音色")
    bd = json.dumps({"model": model, "input": text, "voice_id": voice_id,
                     "response_format": "mp3", "delivery_method": "url"}).encode()
    r = json.loads(_http(base + "/audio/speech", data=bd, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"}))
    url = r.get("url") or (r.get("data") or {}).get("url")
    if not url:
        raise RuntimeError("MOSS 未返回音频 url")
    return _http(url, timeout=60)


# ---- MiniMax (upload -> voice_clone -> t2a) ----
def _minimax_key(key):
    return key or os.getenv("MINIMAX_API_KEY", "")


def minimax_clone(key, ref_wav_path, name, base="https://api.minimaxi.chat/v1", model=None):
    key = _minimax_key(key)
    if not key:
        raise RuntimeError("未配置 MiniMax API Key")
    with open(ref_wav_path, "rb") as f:
        blob = f.read()
    body, bd = _multipart({"purpose": "voice_clone"},
                          {"file": (os.path.basename(ref_wav_path), blob, "audio/wav")})
    up = json.loads(_http(base + "/files/upload", data=body, headers={
        "Authorization": "Bearer " + key,
        "Content-Type": "multipart/form-data; boundary=" + bd}))
    fid = (up.get("file") or {}).get("file_id") or up.get("id") or up.get("file_id")
    if not fid:
        raise RuntimeError(f"MiniMax 上传未返回 file_id：{str(up)[:160]}")
    vid = "fn" + str(int(time.time() * 1000))[-11:]
    cb = json.dumps({"file_id": fid, "voice_id": vid, "model": model or "speech-02-hd"}).encode()
    cr = json.loads(_http(base + "/voice_clone", data=cb, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"}))
    br = cr.get("base_resp") or {}
    if br.get("status_code") not in (0, None):
        raise RuntimeError(f"MiniMax 克隆失败：{str(cr)[:160]}")
    return vid


def minimax_synth(key, voice_id, text, base="https://api.minimaxi.chat/v1",
                  model="speech-02-hd"):
    key = _minimax_key(key)
    if not key:
        raise RuntimeError("未配置 MiniMax API Key")
    if not voice_id:
        raise RuntimeError("尚未克隆音色")
    bd = json.dumps({"model": model, "text": text, "stream": False,
                     "voice_setting": {"voice_id": voice_id, "speed": 1.0,
                                       "vol": 1.0, "pitch": 0}}).encode()
    r = json.loads(_http(base + "/t2a_v2", data=bd, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"}))
    br = r.get("base_resp") or {}
    if br.get("status_code") not in (0, None):
        raise RuntimeError("MiniMax 合成失败：%s" % (br.get("status_msg") or str(r)[:160]))
    audio = (r.get("data") or {}).get("audio")
    if not audio:
        raise RuntimeError(f"MiniMax 未返回音频：{str(r)[:160]}")
    try:
        return bytes.fromhex(audio)
    except Exception:
        import base64
        return base64.b64decode(audio)


# ---- ElevenLabs (instant voice clone) ----
def _el_key(key):
    return key or os.getenv("ELEVENLABS_API_KEY", "")


def elevenlabs_clone(key, ref_wav_path, name, base="https://api.elevenlabs.io/v1", model=None):
    key = _el_key(key)
    if not key:
        raise RuntimeError("未配置 ElevenLabs API Key")
    with open(ref_wav_path, "rb") as f:
        blob = f.read()
    body, bd = _multipart({"name": name or "clone", "description": "film-narrator clone"},
                          {"files": (os.path.basename(ref_wav_path), blob, "audio/wav")})
    r = json.loads(_http(base + "/voices/add", data=body, headers={
        "xi-api-key": key,
        "Content-Type": "multipart/form-data; boundary=" + bd}))
    vid = r.get("voice_id") or r.get("id")
    if not vid:
        raise RuntimeError(f"ElevenLabs 未返回 voice_id：{str(r)[:160]}")
    return str(vid)


def elevenlabs_synth(key, voice_id, text, base="https://api.elevenlabs.io/v1",
                     model_id="eleven_multilingual_v2"):
    key = _el_key(key)
    if not key:
        raise RuntimeError("未配置 ElevenLabs API Key")
    if not voice_id:
        raise RuntimeError("尚未克隆音色")
    bd = json.dumps({"text": text, "model_id": model_id}).encode()
    return _http(f"{base}/text-to-speech/{voice_id}?output_format=mp3_44100_128",
                 data=bd, headers={"xi-api-key": key, "Content-Type": "application/json"})


# 厂商（key 按厂商配）→ 该厂商可用的克隆/合成模型
PROVIDERS = {
    "moss":       {"name": "阿里云百炼", "clone": moss_clone, "synth": moss_synth,
                   "models": [{"id": "moss-tts-2.0-flash-preview",
                               "name": "moss-tts-2.0-flash-preview"}]},
    "minimax":    {"name": "MiniMax",    "clone": minimax_clone,    "synth": minimax_synth,
                   "models": [{"id": "speech-02-hd", "name": "speech-02-hd"},
                              {"id": "speech-02-turbo", "name": "speech-02-turbo"}]},
    "elevenlabs": {"name": "ElevenLabs", "clone": elevenlabs_clone, "synth": elevenlabs_synth,
                   "models": [{"id": "eleven_multilingual_v2", "name": "eleven_multilingual_v2"},
                              {"id": "eleven_turbo_v2_5", "name": "eleven_turbo_v2_5"}]},
}




# ══════════════════════════════════════════════════════════════
#  配音合成（TTS）厂商：只负责"用某音色合成一段语音"，不一定支持克隆。
#  synth(key, voice, text) -> mp3_bytes。失败抛 RuntimeError。
# ══════════════════════════════════════════════════════════════
def openai_synth(key, voice, text, base="https://api.openai.com/v1", model="gpt-4o-mini-tts"):
    if not key:
        raise RuntimeError("未配置 OpenAI API Key")
    bd = json.dumps({"model": model, "input": text, "voice": voice or "alloy"}).encode()
    return _http(base + "/audio/speech", data=bd, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"})


def siliconflow_synth(key, voice, text, base="https://api.siliconflow.cn/v1",
                      model="FunAudioLLM/CosyVoice2-0.5B"):
    if not key:
        raise RuntimeError("未配置硅基流动 API Key")
    bd = json.dumps({"model": model, "input": text, "voice": voice or model,
                     "response_format": "mp3"}).encode()
    return _http(base + "/audio/speech", data=bd, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"})


def azure_synth(key, voice, text, region="eastasia"):
    if not key:
        raise RuntimeError("未配置 Azure 语音 Key")
    if not region:
        raise RuntimeError("未配置 Azure 区域 Region")
    esc = (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    vname = voice or "zh-CN-XiaoxiaoNeural"
    ssml = (f"<speak version='1.0' xml:lang='zh-CN'>"
            f"<voice name='{vname}'>{esc}</voice></speak>")
    url = f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1"
    return _http(url, data=ssml.encode("utf-8"), headers={
        "Ocp-Apim-Subscription-Key": key, "Content-Type": "application/ssml+xml",
        "X-Microsoft-OutputFormat": "audio-24khz-48kbitrate-mono-mp3",
        "User-Agent": "film-narrator"})


def gtts_synth(key, voice, text, lang=None):
    import io

    from gtts import gTTS
    buf = io.BytesIO()
    gTTS(text=text or " ", lang=voice or lang or "zh").write_to_fp(buf)
    return buf.getvalue()


def doubao_synth(key, voice, text, app_id=None, cluster="volcengine_tts"):
    """火山方舟豆包语音合成：key 传 access_token，另需 app_id。"""
    if not (key and app_id):
        raise RuntimeError("未配置豆包语音 app_id / access_token")
    bd = json.dumps({
        "app": {"appid": app_id, "token": key, "cluster": cluster},
        "user": {"uid": "film-narrator"},
        "audio": {"voice": voice or "BV700_streaming", "encoding": "mp3",
                  "speed_ratio": 1.0},
        "request": {"reqid": f"fn{int(time.time() * 1000)}", "text": text,
                    "operation": "query"},
    }).encode()
    r = json.loads(_http("https://openspeech.bytedance.com/api/v1/tts", data=bd, headers={
        "Authorization": "Bearer; " + key, "Content-Type": "application/json"}))
    data = r.get("data")
    if not data:
        raise RuntimeError(f"豆包未返回音频：{str(r)[:160]}")
    import base64
    return base64.b64decode(data)


_EL_CAT = {"pretrained": "官方预置", "cloned": "我的克隆", "generated": "AI生成",
           "professional": "专业配音", "famous": "名人", "high_quality": "高质量"}
def elevenlabs_list_voices(key, base="https://api.elevenlabs.io/v1"):
    """ElevenLabs 全量音色（官方 /v1/voices，分页取完），按官方 category 分组。"""
    out, cursor = [], None
    for _ in range(20):
        url = base + "/voices?page_size=100" + (("&voice=" + cursor) if cursor else "")
        r = json.loads(_http(url, headers={"xi-api-key": key}))
        for v in r.get("voices", []):
            if not v.get("voice_id"):
                continue
            cat = _EL_CAT.get(v.get("category") or "", v.get("category") or "其他")
            labels = v.get("labels") or {}
            sub = " ".join(x for x in (labels.get("gender"), labels.get("use")) if x)
            name = v.get("name") or v["voice_id"]
            if sub:
                name += " · " + sub
            out.append({"id": v["voice_id"], "name": name, "cat": cat})
        cursor = r.get("next_page_token")
        if not cursor:
            break
    return out


_AZ_CAT = {"General": "通用", "Conversation": "对话", "Novel": "小说", "News": "新闻",
           "Cartoon": "卡通", "Sports": "体育", "Dialect": "方言", "Voicemail": "留言",
           "ChildrensStory": "儿童故事", "Multilingual": "多语言", "Movie": "电影解说",
           "CustomerService": "客服", "Podcast": "播客", "SocialMedia": "短视频"}
def azure_list_voices(key, region="eastasia"):
    """Azure 全量中文音色（官方列表接口），按官方 VoiceTag 场景分组。"""
    url = f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1/voices/list"
    r = json.loads(_http(url, headers={"Ocp-Apim-Subscription-Key": key}))
    out = []
    for v in r:
        if not (v.get("Locale") or "").lower().startswith("zh"):
            continue
        tag = (v.get("VoiceTag") or {}).get("ContentCategories") or []
        cat = next((_AZ_CAT[c] for c in tag if c in _AZ_CAT), "通用")
        nm = v.get("FriendlyName") or v.get("ShortName")
        out.append({"id": v.get("ShortName"), "name": nm, "cat": cat})
    return out


# 配音厂商注册表：name=官方名；free=无需 Key；voices=内置音色；
# list_voices=配 Key 后实时拉取；need=额外字段
# OpenAI 官方 TTS 全量音色（gpt-4o-mini-tts + 旗舰）；官方无列表接口，内置为准
_TTS_OPENAI = [
    ("alloy", "经典中性", "经典音色"),
    ("echo", "经典男声", "经典音色"),
    ("fable", "经典叙事", "经典音色"),
    ("onyx", "经典低音男声", "经典音色"),
    ("nova", "经典明亮女声", "经典音色"),
    ("shimmer", "经典空灵女声", "经典音色"),
    ("ash", "沉稳男声", "gpt-4o 新增"),
    ("coral", "温柔女声", "gpt-4o 新增"),
    ("sage", "干练女声", "gpt-4o 新增"),
    ("ballad", "清亮女声", "gpt-4o 新增"),
    ("verse", "多变男声", "gpt-4o 新增"),
    ("marin", "旗舰女声", "旗舰(最新)"),
    ("cedar", "旗舰男声", "旗舰(最新)"),
]
# 硅基流动 CosyVoice2 官方 8 预置音色（文档《语音合成-系统音色》）
_TTS_SILICON = [("FunAudioLLM/CosyVoice2-0.5B:alex","alex · 沉稳男声","男声"),
 ("FunAudioLLM/CosyVoice2-0.5B:benjamin","benjamin · 深沉男声","男声"),
 ("FunAudioLLM/CosyVoice2-0.5B:charles","charles · 磁性男声","男声"),
 ("FunAudioLLM/CosyVoice2-0.5B:david","david · 开朗男声","男声"),
 ("FunAudioLLM/CosyVoice2-0.5B:anna","anna · 沉稳女声","女声"),
 ("FunAudioLLM/CosyVoice2-0.5B:bella","bella · 热情女声","女声"),
 ("FunAudioLLM/CosyVoice2-0.5B:claire","claire · 温柔女声","女声"),
 ("FunAudioLLM/CosyVoice2-0.5B:diana","diana · 开朗女声","女声")]
# 火山引擎豆包官方音色全量清单（docs.volcengine.com《在线音色列表》1.0，8 大场景）
_TTS_DOUBAO = {
    "多情感": [
        ("zh_male_lengkugege_emo_v2_mars_bigtts","冷酷哥哥（多情感）"),
        ("zh_female_tianxinxiaomei_emo_v2_mars_bigtts","甜心小美（多情感）"),
        ("zh_male_guangzhoudege_emo_mars_bigtts","广州德哥（多情感）"),
        ("zh_male_jingqiangkanye_emo_mars_bigtts","京腔侃爷（多情感）"),
        ("zh_female_linjuayi_emo_v2_mars_bigtts","邻居阿姨（多情感）"),
        ("zh_male_yourougongzi_emo_v2_mars_bigtts","优柔公子（多情感）"),
        ("zh_male_ruyayichen_emo_v2_mars_bigtts","儒雅男友（多情感）"),
        ("zh_male_junlangnanyou_emo_v2_mars_bigtts","俊朗男友（多情感）"),
        ("zh_male_beijingxiaoye_emo_v2_mars_bigtts","北京小爷（多情感）"),
        ("zh_female_roumeinvyou_emo_v2_mars_bigtts","柔美女友（多情感）"),
        ("zh_male_yangguangqingnian_emo_v2_mars_bigtts","阳光青年（多情感）"),
        ("zh_female_meilinvyou_emo_v2_mars_bigtts","魅力女友（多情感）"),
        ("zh_female_shuangkuaisisi_emo_v2_mars_bigtts","爽快思思（多情感）"),
        ("zh_male_shenyeboke_emo_v2_mars_bigtts","深夜播客（多情感）"),
        ("en_female_candice_emo_v2_mars_bigtts","Candice"),
    ],
    "教育场景": [
        ("zh_female_yingyujiaoyu_mars_bigtts","Tina老师"),
    ],
    "通用场景": [
        ("zh_female_qinqienvsheng_moon_bigtts","亲切女声"),
        ("zh_male_qingyiyuxuan_mars_bigtts","阳光阿辰"),
        ("zh_male_xudong_conversation_wvae_bigtts","快乐小东"),
        ("en_male_jason_conversation_wvae_bigtts","开朗学长"),
        ("zh_female_tianmeitaozi_mars_bigtts","甜美桃子"),
        ("zh_female_qingxinnvsheng_mars_bigtts","清新女声"),
        ("zh_female_zhixingnvsheng_mars_bigtts","知性女声"),
        ("zh_male_qingshuangnanda_mars_bigtts","清爽男大"),
        ("zh_female_linjianvhai_moon_bigtts","邻家女孩"),
        ("zh_male_yuanboxiaoshu_moon_bigtts","渊博小叔"),
        ("zh_male_yangguangqingnian_moon_bigtts","阳光青年"),
        ("zh_female_tianmeixiaoyuan_moon_bigtts","甜美小源"),
        ("zh_female_qingchezizi_moon_bigtts","清澈梓梓"),
        ("zh_male_jieshuoxiaoming_moon_bigtts","解说小明"),
        ("zh_female_kailangjiejie_moon_bigtts","开朗姐姐"),
        ("zh_male_linjiananhai_moon_bigtts","邻家男孩"),
        ("zh_female_tianmeiyueyue_moon_bigtts","甜美悦悦"),
        ("zh_female_xinlingjitang_moon_bigtts","心灵鸡汤"),
        ("zh_male_wenrouxiaoge_mars_bigtts","温柔小哥"),
        ("zh_female_cancan_mars_bigtts","灿灿/Shiny"),
        ("zh_female_shuangkuaisisi_moon_bigtts","爽快思思/Skye"),
        ("zh_male_wennuanahu_moon_bigtts","温暖阿虎/Alvin"),
        ("zh_male_shaonianzixin_moon_bigtts","少年梓辛/Brayan"),
    ],
    "趣味口音": [
        ("zh_female_yueyunv_mars_bigtts","粤语小溏"),
        ("zh_male_yuzhouzixuan_moon_bigtts","豫州子轩"),
        ("zh_female_daimengchuanmei_moon_bigtts","呆萌川妹"),
        ("zh_male_guangxiyuanzhou_moon_bigtts","广西远舟"),
        ("zh_male_zhoujielun_emo_v2_mars_bigtts","双节棍小哥"),
        ("zh_female_wanwanxiaohe_moon_bigtts","湾湾小何"),
        ("zh_female_wanqudashu_moon_bigtts","湾区大叔"),
        ("zh_male_guozhoudege_moon_bigtts","广州德哥"),
        ("zh_male_haoyuxiaoge_moon_bigtts","浩宇小哥"),
        ("zh_male_beijingxiaoye_moon_bigtts","北京小爷"),
        ("zh_male_jingqiangkanye_moon_bigtts","京腔侃爷/Harmony"),
        ("zh_female_meituojieer_moon_bigtts","妹坨洁儿"),
    ],
    "角色扮演": [
        ("zh_male_naiqimengwa_mars_bigtts","奶气萌娃"),
        ("zh_female_popo_mars_bigtts","婆婆"),
        ("zh_female_gaolengyujie_moon_bigtts","高冷御姐"),
        ("zh_male_aojiaobazong_moon_bigtts","傲娇霸总"),
        ("zh_female_meilinvyou_moon_bigtts","魅力女友"),
        ("zh_male_shenyeboke_moon_bigtts","深夜播客"),
        ("zh_female_sajiaonvyou_moon_bigtts","柔美女友"),
        ("zh_female_yuanqinvyou_moon_bigtts","撒娇学妹"),
        ("zh_male_dongfanghaoran_moon_bigtts","东方浩然"),
    ],
    "外语音色": [
        ("zh_male_M100_conversation_wvae_bigtts","Lucas"),
        ("en_male_adam_mars_bigtts","Adam"),
        ("en_female_amanda_mars_bigtts","Amanda"),
        ("en_male_jackson_mars_bigtts","Jackson"),
        ("zh_male_xudong_conversation_wvae_bigtts","Daniel"),
        ("en_male_smith_mars_bigtts","Smith"),
        ("en_female_anna_mars_bigtts","Anna"),
        ("en_female_sarah_mars_bigtts","Sarah"),
        ("en_male_dryw_mars_bigtts","Dryw"),
        ("multi_female_maomao_conversation_wvae_bigtts","Diana"),
        ("multi_male_M100_conversation_wvae_bigtts","Lucía"),
        ("multi_female_sophie_conversation_wvae_bigtts","Sofía"),
        ("multi_male_xudong_conversation_wvae_bigtts","Daníel"),
        ("multi_zh_male_youyoujunzi_moon_bigtts","ひかる（光）"),
        ("multi_female_gaolengyujie_moon_bigtts","あけみ（朱美）"),
        ("multi_male_jingqiangkanye_moon_bigtts","かずね（和音）/JavierorÁlvaro"),
        ("multi_female_shuangkuaisisi_moon_bigtts","はるこ（晴子）/Esmeralda"),
        ("multi_male_wanqudashu_moon_bigtts","ひろし（広志）/Roberto"),
    ],
    "视频配音": [
        ("zh_male_M100_conversation_wvae_bigtts","悠悠君子"),
        ("zh_female_maomao_conversation_wvae_bigtts","文静毛毛"),
        ("zh_female_wenrouxiaoya_moon_bigtts","温柔小雅"),
        ("zh_male_tiancaitongsheng_mars_bigtts","天才童声"),
        ("zh_male_sunwukong_mars_bigtts","猴哥"),
        ("zh_male_xionger_mars_bigtts","熊二"),
        ("zh_female_peiqi_mars_bigtts","佩奇猪"),
        ("zh_female_wuzetian_mars_bigtts","武则天"),
        ("zh_female_gujie_mars_bigtts","顾姐"),
        ("zh_female_yingtaowanzi_mars_bigtts","樱桃丸子"),
        ("zh_male_chunhui_mars_bigtts","广告解说"),
        ("zh_female_shaoergushi_mars_bigtts","少儿故事"),
        ("zh_male_silang_mars_bigtts","四郎"),
        ("zh_female_qiaopinvsheng_mars_bigtts","俏皮女声"),
        ("zh_male_lanxiaoyang_mars_bigtts","懒音绵宝"),
        ("zh_male_dongmanhaimian_mars_bigtts","亮嗓萌仔"),
        ("zh_female_jitangmeimei_mars_bigtts","鸡汤妹妹/Hope"),
        ("zh_female_tiexinnvsheng_mars_bigtts","贴心女声/Candy"),
        ("zh_female_mengyatou_mars_bigtts","萌丫头/Cutey"),
    ],
    "有声阅读": [
        ("zh_male_changtianyi_mars_bigtts","悬疑解说"),
        ("zh_male_ruyaqingnian_mars_bigtts","儒雅青年"),
        ("zh_male_baqiqingshu_mars_bigtts","霸气青叔"),
        ("zh_male_qingcang_mars_bigtts","擎苍"),
        ("zh_male_yangguangqingnian_mars_bigtts","活力小哥"),
        ("zh_female_gufengshaoyu_mars_bigtts","古风少御"),
        ("zh_female_wenroushunv_mars_bigtts","温柔淑女"),
        ("zh_male_fanjuanqingnian_mars_bigtts","反卷青年"),
    ],
}
TTS_PROVIDERS = {
    "openai": {"name": "OpenAI", "synth": openai_synth,
               "voices": [{"id": i, "name": n, "cat": c} for i, n, c in _TTS_OPENAI]},
    "siliconflow": {"name": "硅基流动", "synth": siliconflow_synth,
                    "voices": [{"id": i, "name": n, "cat": c} for i, n, c in _TTS_SILICON]},
    "azure": {"name": "Azure 语音", "synth": azure_synth, "need": "region",
              "list_voices": azure_list_voices,
              "voices": [{"id": "zh-CN-XiaoxiaoNeural", "name": "晓晓 · 温柔女声"},
                         {"id": "zh-CN-XiaoyiNeural", "name": "晓伊 · 甜美女声"},
                         {"id": "zh-CN-YunxiNeural", "name": "云希 · 阳光男声"},
                         {"id": "zh-CN-YunyangNeural", "name": "云扬 · 播报男声"}]},
    "gtts": {"name": "Google gTTS", "synth": gtts_synth, "free": True,
             "voices": [{"id": "zh", "name": "中文"}, {"id": "en", "name": "English"},
                        {"id": "ja", "name": "日本語"}, {"id": "ko", "name": "한국어"}]},
    "doubao": {"name": "火山方舟（豆包语音）", "synth": doubao_synth, "need": "app_id",
               "voices": [{"id": vid, "name": nm, "cat": sc}
                          for sc, vs in _TTS_DOUBAO.items() for vid, nm in vs]},
    "elevenlabs": {"name": "ElevenLabs", "synth": elevenlabs_synth,
                   "list_voices": elevenlabs_list_voices, "voices": []},
}

def clone(provider, key, ref_wav_path, name, model=None):
    p = PROVIDERS.get(provider)
    if not p:
        raise RuntimeError("未知克隆厂商: " + provider)
    return p["clone"](key, ref_wav_path, name, model=model)


def synth(provider, key, voice_id, text, model=None):
    p = PROVIDERS.get(provider)
    if not p:
        raise RuntimeError("未知配音厂商: " + provider)
    if model:
        return p["synth"](key, voice_id, text, model=model)
    return p["synth"](key, voice_id, text)
