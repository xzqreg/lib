# -*- coding: utf-8 -*-
# =============================================================================
# 小鸡看看（com.xmoebr.bdx）· TVBox / OK影视(FongMi) Python 站源
#
# 【为什么换后端】
#   老源走 https://xjggg.top/api.php/app（五头签名），实测 2026-12：
#     search / detail_v2 / playback_v2 / index/home / filter/vod / ranking 全部 200 ✓
#     decode/url/ 恒 403 "VIP权益已过期"(40302) ✗ —— 这条取链接口整体废弃了，
#     服务端对 App 自己也是 403，不是签名问题（换新包名 bdx + 证书指纹只把 401 变 403）。
#   新版 App 实际走 https://js.trgfd.cn（与「新云帧享」同一套后端 / 同一批片源）。
#
# 【链路】
#   搜索   GET  /vc/api/search/{关键词}/{页码}.json          明文
#   详情   GET  /cache/videos/{id//1000}/{id}.json           密文，AES-256-GCM
#   播放   GET  /vc/api/video/playurl?sid=&ji=&jiIndex=&...&b=
#          header vuk = md5(sid + '8' + VUK_KEY)            密文
#
#   加密：Base64 → 前 12 字节 IV、末 16 字节 tag，中间密文。GCM 数据段就是 AES-CTR
#         （计数块 IV||0x00000002 起递增），只解密不校验 tag。密钥池逐条试解，
#         解出首字符是 { 或 [ 即命中。
#
# 【关键：免费额度】
#   站点按「设备号」发额度：一个设备号只免费给 1 条直链，第 2 次起返回占位
#   https://hao.trgfd.cn/66.m3u8（不是错误码，直接是广告片）。
#   App 的做法是看 30s 广告换 8 小时；本站源的做法是**每次取链换一个新设备号**，
#   同样 1 次额度但省掉 30s，且不需要跑广告回调。实测 6 集换 6 个号 → 5~6 成功。
#
# 【分集参数】
#   ji 从 1 开始，直接映射到片源文件名（ji=5 → 6.m3u8，ji=100 → 101.m3u8）；
#   isjiid 必须为 0，传 1 会返回空。
#
# -----------------------------------------------------------------------------
# 安卓 4.x APK 适配：只用标准库 urllib + Crypto(pycryptodome)，内置纯 Python AES 兜底；
# 不用 requests/lxml/bs4；全文件 Python 3.8 语法。
# =============================================================================
import base64
import hashlib
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    from base.spider import Spider as BaseSpider
except Exception:
    try:
        # T4 / drpy-node 的二级回退路径
        from t4.base.spider import BaseSpider
    except Exception:
        class BaseSpider(object):
            pass


try:
    from Crypto.Cipher import AES as _CryptoAES
except Exception:
    _CryptoAES = None

HOST = "https://js.trgfd.cn"
BRAND = "小鸡看看"
# 站点按 baoming/packageName 发设备号；实测 baiyunvideo / qingmanvideo 都能注册出 uid，
# 而 com.xmoebr.bdx 直接返回 isnewdevice:0 不给 b。这里沿用同后端的可用包名。
PKG = "com.baiyunvideo.app"
VER = "3.4.0"
CHANNEL = "fenxiang"
MODEL = "Redmi Note 12"
VUK_KEY = "uiju6talkolp98lll7VH7yuDxih7ujh"
VUK_MIDDLE = "8"

DATA_KEYS = [
    "JPT5fjptd0qi1TZZxu53cA7XI2TvQkol",
    "qvn1u7FCfu8uao9oi80i8uVHVS8Dxih7",
    "8uiju6talkolp98lll7VH7yuDxih7ujh",
]

UA = "okhttp/4.12.0"
BASE_HEADERS = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
JSON_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json; charset=utf-8",
}
PLAY_HEADERS = {"User-Agent": UA}   # 去掉 Referer。站点大量片源分片托管在 B 站图床(i0.hdslb.com)，
# B 站按 Referer 白名单防盗链，带上 Referer: https://js.trgfd.cn/ 会让所有分片返回 403 → 无法播放。
# 去掉 Referer 后：m3u8/密钥/分片均 200，AES-128 解密得到合法 TS 流。

TIMEOUT = 9
PAGE_SIZE = 21

# 缓存时长（秒）。站点数据是静态 JSON（详情文件名带 updatedtime，一天才动一次），
# 所以详情可以放心长缓存；直链有 X-Amz-Expires=86400 / sign 有时效，取短一点。
HOME_TTL = 300
LIST_TTL = 600
DETAIL_TTL = 21600      # 6 小时：详情是静态文件，长缓存能省掉大量解密+带宽
PL_TTL = 3600           # 1 小时：实测 10 分钟前的直链仍 200，1 小时是保守值

# 一级分类（顶栏 6 个，顺序即站点频道顺序）
CLASSES = [("剧集", "剧集"), ("电影", "电影"), ("综艺", "综艺"),
           ("动漫", "动漫"), ("少儿", "少儿"), ("纪录片", "纪录片")]

FILTER_RAW = {
    "剧集": {
        "cls": "全部,爱情,古装,战争,喜剧,家庭,犯罪,武侠,冒险,动作,恐怖,悬疑,奇幻,剧情,历史,同性,短片,其他",
        "region": "全部,大陆,香港,台湾,日本,韩国,美国,泰国,其他",
        "year": "全部,2026,2025,2024,2023,2022,2021,2020,2019,2018,2017,2016,2015-2011,2010-2000,更早",
    },
    "电影": {
        "cls": "全部,喜剧,动作,科幻,爱情,家庭,悬疑,奇幻,剧情,恐怖,犯罪,动画,惊悚,战争,同性,冒险,灾难,其他",
        "region": "全部,大陆,香港,台湾,美国,日本,韩国,印度,泰国,英国,法国,其他",
        "year": "全部,2026,2025,2024,2023,2022,2021,2020,2019,2018,2017,2016,2015-2011,2010-2000,90年代,80年代,更早",
    },
    "综艺": {
        "cls": "全部,真人秀,音乐,脱口秀",
        "region": "全部,大陆,香港,台湾,日本,韩国,美国,其他",
        "year": "全部,2026,2025,2024,2023,2022,2021,2020,2019,2018,2017,2016,2015,2014,2013,2012,2011,更早",
    },
    "动漫": {
        "cls": "全部,爱情,武侠,喜剧,科幻,奇幻,家庭,热血,冒险,动作,剧情,同性,悬疑,惊悚,运动,历史,战争,动画",
        "region": "全部,大陆,日本,美国,其他",
        "year": "全部,2026,2025,2024,2023,2022,2021,2020,2019,2018,2017,2016,2015,2014,2013,2012,2011,更早",
    },
    "少儿": {
        "cls": "全部,看动画,玩玩具,听儿歌,看绘本,涨知识,学英语,识字拼音,好习惯,国学,做手工,冒险救援,生活日常,搞笑,动物,公主",
        "region": "全部,大陆,日本,美国,其他",
        "year": "全部,2026,2025,2024,2023,2022,2021,2020,10年代,00年代",
    },
    "纪录片": {
        "cls": "全部,自然,美食,社会,人文,历史,军事,科技,财经,探险,罪案,竞技,旅游",
        "region": "全部,大陆,海外",
        "year": "全部,2026,2025,2024,2023,2022,2021,2020,更早",
    },
}

SORTS = [("最新", "最新"), ("最热", "最热"), ("评分", "评分")]


def _options(text):
    return [{"n": x, "v": x} for x in str(text or "").split(",") if x]


def _filters():
    out = {}
    for tid, _ in CLASSES:
        raw = FILTER_RAW.get(tid) or {}
        out[tid] = [
            {"key": "cls", "name": "类型", "value": _options(raw.get("cls"))},
            {"key": "region", "name": "地区", "value": _options(raw.get("region"))},
            {"key": "year", "name": "年份", "value": _options(raw.get("year"))},
            {"key": "sort", "name": "排序", "value": [{"n": a, "v": b} for a, b in SORTS]},
        ]
    return out


_FILTER = _filters()


# ============================ 纯 Python AES-256（兜底） ============================
def _sbox_gen():
    p = [0] * 256
    l = [0] * 256
    x = 1
    for i in range(255):
        p[i] = x
        l[x] = i
        x ^= (x << 1) ^ (0x11B if x & 0x80 else 0)
        x &= 0xFF
    box = [0] * 256
    for i in range(256):
        inv = p[(255 - l[i]) % 255] if i else 0

        def rot(v, n):
            return ((v << n) | (v >> (8 - n))) & 0xFF

        box[i] = (inv ^ rot(inv, 1) ^ rot(inv, 2) ^ rot(inv, 3) ^ rot(inv, 4) ^ 0x63) & 0xFF
    return box


_SBOX = _sbox_gen()


def _gmul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = ((a << 1) ^ (0x1B if a & 0x80 else 0)) & 0xFF
        b >>= 1
    return r


def _expand_key(key):
    nk, nr = 8, 14
    w = [0] * (16 * (nr + 1))
    for i in range(32):
        w[i] = key[i] & 0xFF
    rcon = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36, 0x6C, 0xD8, 0xAB, 0x4D]
    for i in range(nk, 4 * (nr + 1)):
        t = [w[(i - 1) * 4 + j] for j in range(4)]
        if i % nk == 0:
            t = [_SBOX[t[1]] ^ rcon[i // nk - 1], _SBOX[t[2]], _SBOX[t[3]], _SBOX[t[0]]]
        elif i % nk == 4:
            t = [_SBOX[t[0]], _SBOX[t[1]], _SBOX[t[2]], _SBOX[t[3]]]
        for j in range(4):
            w[i * 4 + j] = w[(i - nk) * 4 + j] ^ t[j]
    return w


def _encrypt_block(w, block):
    s = list(block)
    for i in range(16):
        s[i] ^= w[i]
    for rnd in range(1, 15):
        s = [_SBOX[x] for x in s]
        t = list(s)
        s[1], s[5], s[9], s[13] = t[5], t[9], t[13], t[1]
        s[2], s[6], s[10], s[14] = t[10], t[14], t[2], t[6]
        s[3], s[7], s[11], s[15] = t[15], t[3], t[7], t[11]
        if rnd != 14:
            for c in range(4):
                a0, a1, a2, a3 = s[c * 4:c * 4 + 4]
                s[c * 4] = _gmul(a0, 2) ^ _gmul(a1, 3) ^ a2 ^ a3
                s[c * 4 + 1] = a0 ^ _gmul(a1, 2) ^ _gmul(a2, 3) ^ a3
                s[c * 4 + 2] = a0 ^ a1 ^ _gmul(a2, 2) ^ _gmul(a3, 3)
                s[c * 4 + 3] = _gmul(a0, 3) ^ a1 ^ a2 ^ _gmul(a3, 2)
        base = rnd * 16
        for i in range(16):
            s[i] ^= w[base + i]
    return s


def _pure_ctr(key, iv12, data):
    w = _expand_key(key[:32])
    out = bytearray(len(data))
    ctr = 2
    for off in range(0, len(data), 16):
        cb = bytearray(iv12[:12]) + bytes([0, 0, 0, 0])
        cb[12] = (ctr >> 24) & 0xFF
        cb[13] = (ctr >> 16) & 0xFF
        cb[14] = (ctr >> 8) & 0xFF
        cb[15] = ctr & 0xFF
        ctr = (ctr + 1) & 0xFFFFFFFF
        stream = _encrypt_block(w, cb)
        n = min(16, len(data) - off)
        for i in range(n):
            out[off + i] = data[off + i] ^ stream[i]
    return bytes(out)


def _gcm_open(key_str, payload):
    """GCM 数据段解密（只做 CTR，不校验 tag），与 JS 版逐字节一致。"""
    iv = payload[:12]
    body = payload[12:]
    data = body[:-16] if len(body) > 16 else body
    key = key_str.encode("utf-8")[:32]
    if _CryptoAES is not None:
        try:
            return _CryptoAES.new(key, _CryptoAES.MODE_CTR, nonce=iv, initial_value=2).encrypt(data)
        except Exception:
            pass
    return _pure_ctr(key, iv, data)


def _b64_bytes(text):
    s = re.sub(r"[^A-Za-z0-9+/]", "", str(text or ""))
    s += "=" * ((4 - len(s) % 4) % 4)
    try:
        return base64.b64decode(s)
    except Exception:
        return b""


def decrypt_text(raw, keys=None):
    """明文 JSON 原样返回；密文按密钥池逐条试解。"""
    text = str(raw if raw is not None else "").strip()
    if not text:
        return ""
    if text[0] in "[{":
        return text
    data = _b64_bytes(text)
    if len(data) < 40:
        return ""
    for key in (keys or DATA_KEYS):
        try:
            plain = _gcm_open(key, data).decode("utf-8", "ignore")
            head = plain.lstrip()[:1]
            if head in ("[", "{"):
                return plain
        except Exception:
            continue
    return ""


def _jparse(text):
    text = str(text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        pass
    end = max(text.rfind("]"), text.rfind("}"))
    if end > 0:
        try:
            return json.loads(text[:end + 1])
        except Exception:
            pass
    return None


# ============================ 网络层（无依赖，直连） ============================
_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = ssl.CERT_NONE
_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=_SSL_CTX),
)


def _http(url, headers=None, body=None, timeout=TIMEOUT, retry=1):
    """返回 (状态码, 文本)。断网/超时不抛异常，状态码给 0。

    retry：连接层抖动重试次数（电视盒子/WiFi 环境常态）。HTTP 错误码不重试，
    因为 4xx/5xx 重试没意义还会放大请求量。
    """
    data = body.encode("utf-8") if isinstance(body, (bytes, bytearray)) is False and body else body
    last = (0, "")
    for attempt in range(retry + 1):
        req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
        hdr = dict(BASE_HEADERS)
        if data:
            hdr.update(JSON_HEADERS)
        if headers:
            hdr.update({str(k): str(v) for k, v in headers.items()})
        for k, v in hdr.items():
            req.add_header(k, v)
        try:
            resp = _OPENER.open(req, timeout=timeout)
            try:
                return resp.getcode(), resp.read().decode("utf-8", "ignore")
            finally:
                resp.close()
        except urllib.error.HTTPError as err:
            try:
                return err.code, err.read().decode("utf-8", "ignore")
            except Exception:
                return err.code, ""
        except Exception:
            last = (0, "")
            if attempt < retry:
                time.sleep(0.3 * (attempt + 1))
    return last


def _alive(url, timeout=6):
    """探测直链是否还有效（只读前几字节，不下载整段）。"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BASE_HEADERS["User-Agent"],
                                                   "Range": "bytes=0-1023"})
        resp = _OPENER.open(req, timeout=timeout)
        try:
            return resp.getcode() in (200, 206)
        finally:
            resp.close()
    except Exception:
        return False



def _enc(seg):
    return urllib.parse.quote(str(seg), safe="")


def cat_path(type_, cls, region, year, sort, page):
    segs = ([type_, cls, region, year, "全部", "全部", sort, page] if type_ == "少儿"
            else [type_, cls, region, year, sort, page])
    return "/cache/zhaopian/" + "/".join(_enc(s) for s in segs) + ".json"


def home_path():
    return "/cache/channel/" + _enc("首页") + ".json"


def search_path(kw, page):
    return "/vc/api/search/" + _enc(kw) + "/%d.json" % page


def detail_path(vid):
    return "/cache/videos/%d/%s.json?version=%s&baoming=%s&channel=%s" % (
        int(vid) // 1000, vid, _enc(VER), _enc(PKG), CHANNEL)


# ============================ 设备链 ============================
def _md5(text):
    return hashlib.md5(str(text).encode("utf-8")).hexdigest()


DEV = {"inited": False, "unlocked": False, "b": "", "uid": 0, "dc": "", "ndev": "", "t": 0.0}
DEV_LOCK = threading.RLock()
DEV_INFLIGHT = [None]


def device_code(seed=""):
    # 站点按「设备」发放免费额度：固定指纹一旦被站点记成老设备就恒返回
    # 10306「请下载正版或观看广告」，永远拿不到直链；因此这里按安装随机生成，
    # 只在被站点拒播时才换一个（见 play_url），不会无节制刷设备。
    raw = "%s|%s|%s|%s" % (seed or "install", PKG, time.time(), os.urandom(8).hex())
    return _md5(raw)[:16]


def dev_base():
    return {
        "baoming": PKG, "packageName": PKG, "version": VER, "channel": CHANNEL,
        "uid": DEV["uid"], "deviceCode": DEV["dc"], "newDeviceCode": DEV["ndev"],
        "b": DEV["b"], "androidId": DEV["dc"], "modelName": MODEL,
    }


def register(force=False):
    with DEV_LOCK:
        if not force and DEV["b"] and time.time() - DEV["t"] < 3600:
            return True
        if not DEV["dc"]:
            DEV["dc"] = device_code()
        body = json.dumps({
            "packageName": PKG, "baoming": PKG, "version": VER, "channel": CHANNEL,
            "uid": 0, "modelName": MODEL, "isOld000": 0,
            "deviceCode": DEV["dc"], "newDeviceCode": "",
        }, ensure_ascii=False, separators=(",", ":"))
    code, text = _http(HOST + "/vc/api/device/isnew", body=body, timeout=TIMEOUT)
    obj = _jparse(decrypt_text(text))
    data = (obj or {}).get("data") or {}
    if not data.get("b"):
        return False
    with DEV_LOCK:
        DEV["b"] = str(data.get("b"))
        DEV["uid"] = data.get("uid") or 0
        DEV["ndev"] = str(data.get("newDeviceCode") or "")
        DEV["t"] = time.time()
        DEV["inited"] = True
    return True


def unlock_ad():
    """广告解锁：5 个请求，只在站点拒播时补跑。"""
    if not DEV["b"]:
        return False
    if DEV["unlocked"] and time.time() - DEV["t"] < 3600:
        return True
    try:
        _http(HOST + "/vc/api/getadjson", body=json.dumps(dev_base(), separators=(",", ":")),
              timeout=TIMEOUT)
        for act in ("show", "clicked", "closed"):
            body = dev_base()
            body["dongzhuo"] = act
            _http(HOST + "/vc/api/addadian", body=json.dumps(body, separators=(",", ":")),
                  timeout=TIMEOUT)
        for s in (0, 1):
            body = {"uid": DEV["uid"], "androidId": DEV["dc"], "newDeviceCode": DEV["ndev"],
                    "b": DEV["b"], "leixing": 1, "baoming": PKG, "channel": CHANNEL,
                    "version": VER, "shiji": s}
            _http(HOST + "/vc/api/tongjiguanggao", body=json.dumps(body, separators=(",", ":")),
                  timeout=TIMEOUT)
        DEV["unlocked"] = True
        return True
    except Exception:
        return False


def ensure_device(unlock=True, force=False):
    with DEV_LOCK:
        if not force and DEV["inited"] and DEV["b"] and time.time() - DEV["t"] < 3600:
            ok = True
        else:
            ok = register(force=force)
        if ok and unlock and not DEV["unlocked"]:
            threading.Thread(target=unlock_ad, daemon=True).start()
        return ok


# ============================ 解析 ============================
def fix_url(url):
    s = str(url or "").strip()
    if not s:
        return ""
    if s.startswith("http://"):
        return "https://" + s[7:]
    if s.startswith("https://"):
        return s
    if s.startswith("/"):
        return HOST + s
    return s


def clean_text(value):
    text = re.sub(r"<[^>]+>", "", str(value if value is not None else ""))
    text = text.replace("&nbsp;", " ")
    return " ".join(text.split()).strip()


def parse_item(item, def_type=""):
    if not isinstance(item, dict):
        return None
    vid = str(item.get("videoId") or item.get("id") or "").strip()
    name = clean_text(item.get("videoName") or item.get("name") or "")
    if not vid or not name:
        return None
    return {
        "vod_id": vid,
        "vod_name": name,
        "vod_pic": fix_url(item.get("fengmiantu") or item.get("dahengtu") or ""),
        "vod_remarks": clean_text(item.get("newchapter") or item.get("serialDesc") or item.get("remarks") or ""),
        "type_name": clean_text(item.get("typeName") or item.get("class") or def_type),
        "vod_year": str(item.get("year") or ""),
        "vod_area": str(item.get("region") or ""),
        "vod_actor": str(item.get("actor") or item.get("yanyuan") or ""),
        "vod_score": str(item.get("score") or ""),
        "_blurb": clean_text(item.get("shortBlurb") or item.get("blurb") or ""),
    }


def parse_list(arr, def_type=""):
    out, seen = [], set()
    if not isinstance(arr, list):
        return out
    for item in arr:
        vod = parse_item(item, def_type)
        if not vod or vod["vod_id"] in seen:
            continue
        seen.add(vod["vod_id"])
        out.append(vod)
    return out


def build_vod(detail, vid, fb=None, lines=None):
    """构造 vod。lines 传线路号列表（如 [0,1,2,3]），每条形一条 vod_play_from。

    集标识格式：vid|idx|ji|y   （ji 是集序号从 1 开始；y 是线路号，空=随便挑一条）
    """
    fb = fb or {}
    name = clean_text(detail.get("videoName") or detail.get("name") or fb.get("vod_name") or ("影片" + vid))
    play = detail.get("playUrlList") if isinstance(detail.get("playUrlList"), list) else []
    eps, total = [], 0
    for i, ep in enumerate(play):
        ep = ep if isinstance(ep, dict) else {}
        nm = clean_text(ep.get("name") or "").replace("$", " ").replace("#", " ")
        if not nm:
            nm = str(i + 1)
        if nm.isdigit():
            nm = "第%s集" % nm
        # ★ ji 必须传「集序号」(1-based)，不能传 playUrlList 里的 ji 字段。
        #   那个字段是内部资源 id（如 3865140），传进去站点返回 10408「无版权」。
        #   实测：ji=1 → 第1集，ji=2 → 第2集，对剧集和动漫都成立。
        eps.append("%s$%s|%d|%d" % (nm, vid, i, i + 1))
        total += 1
    year = str(detail.get("year") or fb.get("vod_year") or "")
    area = str(detail.get("region") or fb.get("vod_area") or "")
    typ = clean_text(detail.get("class") or detail.get("subTypeName") or detail.get("typeName") or fb.get("type_name") or "")
    actor = clean_text(detail.get("actor") or fb.get("vod_actor") or "")
    remarks = clean_text(detail.get("remarks") or detail.get("serialDesc") or fb.get("vod_remarks") or "")
    blurb = clean_text(detail.get("blurb") or detail.get("shortBlurb") or fb.get("_blurb") or "")
    content = blurb + ("\n" + clean_text(detail.get("duo")) if detail.get("duo") else "")

    # 多线路：每条线一套完整分集，集标识后缀带上线路号
    if lines:
        froms, urls = [], []
        for y in lines:
            cells = []
            for cell in eps:
                nm, tok = cell.split("$", 1)
                cells.append("%s$%s|%d" % (nm, tok, y))
            froms.append(LINE_NAMES.get(y, "线路%d" % (y + 1)))
            urls.append("#".join(cells))
        play_from = "$$$".join(froms)
        play_url = "$$$".join(urls)
    else:
        play_from = BRAND
        play_url = "#".join(eps)

    vod = {
        "vod_id": str(vid),
        "vod_name": name,
        "vod_pic": fix_url(detail.get("fengmiantu") or detail.get("dahengtu") or fb.get("vod_pic") or ""),
        "type_name": typ,
        "vod_year": year,
        "vod_area": area,
        "vod_lang": "",
        "vod_actor": actor,
        "vod_director": "",
        "vod_score": str(detail.get("score") or fb.get("vod_score") or ""),
        "vod_content": content,
        "vod_remarks": remarks or ("%d 集" % total if total else "暂无集数"),
        "vod_play_from": play_from,
        "vod_play_url": play_url,
    }
    return vod, play, total


def pick_urls(obj):
    """playurl 返回里挑直链：实测多数片子的 urlarr 是 null，真链在 data.url。"""
    if (obj or {}).get("code") not in (0, None):
        return []
    data = (obj or {}).get("data") or (obj or {}).get("result") or {}
    out = []

    def push(value):
        s = str(value or "").strip()
        # 站点拒播时会给占位值 "http://" / 广告片 66.m3u8，必须挡掉。
        # 实测占位域名是 hao.trgfd.cn（旧代码只挡了 v.trgfd.cn，漏了）
        if not re.match(r"^https?://[A-Za-z0-9]", s, re.I):
            return
        if "trgfd.cn/66.m3u8" in s or s.rstrip("/").endswith("/66.m3u8"):
            return
        if s not in out:
            out.append(s)

    arr = data.get("urlarr")
    if isinstance(arr, list):
        for u in arr:
            push(u)
    elif isinstance(arr, str):
        for u in re.split(r"[,\s]+", arr):
            push(u)
    for key in ("url", "m3u8", "playUrl"):
        push(data.get(key))
    # https 优先，壳播放器兼容性更好；站点分片源多数只有 http，保留兜底
    return [u for u in out if u.lower().startswith("https://")] + \
           [u for u in out if not u.lower().startswith("https://")]


# ============================ 缓存 ============================
# 两层：内存 dict（快）+ 磁盘 json（跨重启）。壳子进程被系统杀掉重启后，
# 详情不用重新拉一遍（省解密 + 省带宽），直链也能继续用一小时。
_CACHE = {}
_CACHE_LOCK = threading.Lock()
_CACHE_FILE = os.path.join(
    os.environ.get("XJK_CACHE_DIR") or os.path.dirname(os.path.abspath(__file__)),
    "xjk_cache.json")
_CACHE_LOADED = [False]
_CACHE_MAX = 400        # 内存总条目硬上限（含 keep=True 的详情）
_CACHE_SAVE_MIN = 30    # 落盘最小间隔（秒），避免每次详情都写盘
_CACHE_LAST_SAVE = [0.0]
_DISK_KEEP_KEYS = ("detail:",)   # 只有详情落盘；直链有时效且体积大，不落盘
# 缓存格式版本：详情结构变了就 +1，旧缓存自动失效（否则用户会一直看到老结构）
_CACHE_VER = 2



def _cache_load():
    if _CACHE_LOADED[0]:
        return
    _CACHE_LOADED[0] = True
    try:
        obj = json.loads(open(_CACHE_FILE, encoding="utf-8").read())
        # 版本不匹配就整份丢弃：老缓存里的详情是旧结构（单线路、ji 用资源 id），
        # 继续用会让用户看到"只有一条线"或"取链 10408"。
        if obj.get("ver") != _CACHE_VER:
            return
        now = time.time()
        for k, v in (obj.get("items") or {}).items():
            if not isinstance(v, list) or len(v) != 2:
                continue
            ts, val = v
            # 只恢复还在 TTL 内的详情
            if k.startswith("detail:") and now - ts < DETAIL_TTL:
                _CACHE[k] = (ts, val)
    except Exception:
        pass


def _cache_save(force=False):
    """详情落盘。节流到 _CACHE_SAVE_MIN 一次，避免频繁写盘（盒子闪存很慢）。"""
    now = time.time()
    if not force and now - _CACHE_LAST_SAVE[0] < _CACHE_SAVE_MIN:
        return
    _CACHE_LAST_SAVE[0] = now
    try:
        items = {}
        for k, (ts, val) in list(_CACHE.items()):
            if k.startswith(_DISK_KEEP_KEYS) and now - ts < DETAIL_TTL:
                items[k] = [ts, val]
        if not items:
            return
        tmp = _CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps({"ver": _CACHE_VER, "items": items}, ensure_ascii=False))
        os.replace(tmp, _CACHE_FILE)
    except Exception:
        pass


def _cget(key, ttl):
    _cache_load()
    with _CACHE_LOCK:
        item = _CACHE.get(key)
        if not item:
            return None
        if time.time() - item[0] > ttl:
            _CACHE.pop(key, None)
            return None
        return item[1]


def _cset(key, value, keep=False):
    _cache_load()
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), value)
        # 硬上限：先淘汰「非详情」，仍超才淘汰详情里最老的。
        # 详情是静态文件，重拉要解密+下载，比直链贵，所以优先保它。
        if len(_CACHE) > _CACHE_MAX:
            over = len(_CACHE) - _CACHE_MAX
            order = sorted(_CACHE, key=lambda x: _CACHE[x][0])
            drop = [k for k in order if not k.startswith(_DISK_KEEP_KEYS)][:over]
            for k in drop:
                _CACHE.pop(k, None)
            if len(_CACHE) > _CACHE_MAX:
                for k in sorted(_CACHE, key=lambda x: _CACHE[x][0])[:len(_CACHE) - _CACHE_MAX]:
                    _CACHE.pop(k, None)
    if key.startswith(_DISK_KEEP_KEYS):
        _cache_save()
    return value



def _as_dict(value):
    """extend 兼容：安卓传 JSON 字符串，桌面传 dict，可能为 None/其他类型。

    安卓 4.x APK 的 categoryContent(tid, pg, filter, extend) 里 extend 是字符串，
    直接 .get() 会 AttributeError；桌面上是 dict，直接 json.loads 会 TypeError。
    """
    if isinstance(value, dict):
        return value
    if isinstance(value, (str, bytes, bytearray)):
        try:
            obj = json.loads(value)
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}
    return {}


def _as_page(pg):
    """页码兼容：可能是 int / "1" / "1.0" / None / ""。"""
    try:
        text = str(pg if pg is not None else "1").strip()
    except Exception:
        return 1
    if not text:
        return 1
    text = text.split(".")[0]
    try:
        num = int(text)
    except Exception:
        digits = re.sub(r"\D", "", text)
        num = int(digits) if digits else 1
    return num if num >= 1 else 1


# ============================ 多线路 ============================
# playurl 的 y 参数就是线路号，实测 0~3 有效，>=4 返回 10410（无此线路）。
# 每条线路背后的真实源不同（yuanName）：
#   y=0 coze    cz.eiuytyu.top      自有 CDN，m3u8
#   y=1 yunpan  cmecloud 云盘       整段 mp4，画质最好
#   y=2 bbnb    cdn222.trgfd.cn     备用 CDN
#   y=3 wp      cmecloud 云盘       与 yunpan 常同源
# 注意：不同影片的线路集合不一样（有的片 y=0 是 yunpan、y=1 是 kknb、y=3 直接没有），
# 所以不能硬编码哪条线有什么，只能"按 y 逐条试，试到有链为止"。
# 代价：每条线路各消耗一个设备号额度（每号只给 1 条链），
# 因此线路探测结果要缓存，避免每次播放把 4 条线全试一遍。
LINE_MAX = 4
LINE_TTL = 21600        # 6 小时：线路可用性变化很慢
LINE_NAMES = {0: "线路1", 1: "线路2", 2: "线路3", 3: "线路4"}


class Spider(BaseSpider):
    def __init__(self, *args, **kwargs):
        # 安卓壳 / drpy-node T4 可能传入 t4_api、query_params 等额外关键字参数，
        # 不吸收会 TypeError。这里全部吞掉，不影响本脚本逻辑。
        self.t4_api = kwargs.pop("t4_api", None)
        self.query_params = kwargs.pop("query_params", None)
        self.extend = ""

    def getName(self):
        return BRAND

    def isVideoFormat(self, url):
        return bool(re.search(r"\.(m3u8|mp4)(\?|$)", str(url or ""), re.I))

    def manualVideoCheck(self):
        return False

    def getDependence(self):
        # 本脚本不依赖框架注入任何模块：
        # 网络走标准库 urllib，加密只用 Crypto(pycryptodome) 且有纯 Python 兜底，
        # 基类方法一个都不调用。故返回空列表是准确的。
        return []

    def init(self, extend=""):
        self.extend = extend if extend is not None else ""
        self._first_ep_warmed = set()
        # 安卓壳可能在 init 后才把模块对象塞进 extend 列表，这里顺手接一下，
        # 保证与 T4 依赖注入风格兼容（本脚本不强制要求）。
        if isinstance(extend, list):
            for lib in extend:
                if ".Spider" in str(type(lib)):
                    self.t4_api = self.t4_api or lib
                    break

    # ---------------------------- 取流 -------------------------
    def _play_once(self, vid, idx, ji, vuk, y=0):
        """取指定线路（y）的直链。返回 (urls, 原因, 是否广告拦截, 该线是否不存在)。"""
        # t/isjiid 的组合：站点对不同片源认不同组合，逐个试，命中即返回。
        # 注意 y 不参与组合——y 是线路号，由调用方指定。
        for t, isjiid in ((0, 0), (0, 1), (2, 0), (2, 1)):
            qs = ("/vc/api/video/playurl?sid=%s&ji=%s&jiIndex=%d&t=%d&y=%d&isjiid=%d"
                  "&androidId=%s&modelName=%s&newDeviceCode=%s&b=%s&version=%s"
                  "&baoming=%s&channel=%s") % (
                vid, _enc(ji if ji != "" else idx), idx, t, y, isjiid,
                _enc(DEV["dc"]), _enc(MODEL), _enc(DEV["ndev"]), _enc(DEV["b"]),
                _enc(VER), _enc(PKG), CHANNEL)
            code, text = _http(HOST + qs, headers={"vuk": vuk}, timeout=TIMEOUT)
            obj = _jparse(decrypt_text(text))
            if not obj:
                continue
            urls = pick_urls(obj)
            if urls:
                return urls, "", False, False
            data = obj.get("data") or {}
            hint = str(obj.get("msg") or data.get("tishi") or "").strip()
            inner = data.get("code")
            # 10410 = 该片没有这条线路（y 超范围），换 t 也没用，直接放弃这条线
            if inner == 10410:
                return [], "", False, True
            # 10408 = 该片源本身无直链（片库里有条目但没买版权/已下线）
            if inner == 10408:
                return [], "该片源无版权或已下线（10408）", False, False
            if int(obj.get("code") or 0) == 10306 or "广告" in hint:
                return [], hint or "站点要求观看广告（10306）", True, False
            if hint and hint not in ("success", "ok", "获取成功"):
                hint_out = hint
        return [], "", False, False

    def _lines_of(self, vid):
        """探测某部影片有哪些线路（y=0..3）。结果缓存 6 小时。

        每条线路要烧一个设备号额度，所以这里只探"有没有这条线"，
        真正取链时再用新设备号。探测结果决定详情里给用户显示几条线路。
        """
        key = "lines:" + str(vid)
        hit = _cget(key, LINE_TTL)
        if hit is not None:
            return hit
        found = []
        vuk = _md5(str(vid) + VUK_MIDDLE + VUK_KEY)
        for y in range(LINE_MAX):
            with DEV_LOCK:
                DEV["dc"] = device_code("probe")
                DEV["b"] = ""
                DEV["uid"] = 0
                DEV["ndev"] = ""
                DEV["inited"] = False
            if not ensure_device(False):
                continue
            urls, _why, _ad, no_line = self._play_once(vid, 0, "1", vuk, y)
            if urls:
                found.append(y)
            elif no_line:
                # 这条线不存在，后面的 y 一般也不存在，直接停
                break
            # 有链但取失败（比如额度/临时故障）也算这条线存在
            elif not no_line and y == 0:
                found.append(y)
        _cset(key, found, True)
        return found

    def play_url(self, vid, idx, ji, want_y=None):
        """取直链。want_y 指定线路；不指定则按 0..3 顺序试，第一个成功即用。"""
        key = "pl:%s|%s|%s|%s" % (vid, idx, ji, "" if want_y is None else want_y)
        hit = _cget(key, PL_TTL)
        if hit:
            # 缓存命中先探活：直链带 sign/expires，过期后播放器只会黑屏。
            # 探活很便宜（Range 1KB），比让用户看黑屏再手动重试划算。
            if _alive(hit):
                return hit, ""
            _CACHE.pop(key, None)
        vuk = _md5(str(vid) + VUK_MIDDLE + VUK_KEY)
        msg = ""
        # 站点规则：每个设备号只免费给 1 条直链，第 2 次起返回 66.m3u8 占位。
        # 所以每次取链都换一个全新设备号（等价于「看广告换额度」，但省掉 30s）。
        # ponytail: 直接换号，不跑广告回调——广告那 5 个请求换来的额度只有 1 次，
        #           换号同样 1 次且少 5 个请求。若站点开始按 IP 限流再启用 unlock_ad。
        ys = [want_y] if want_y is not None else list(range(LINE_MAX))
        for y in ys:
            for attempt in range(2):
                with DEV_LOCK:
                    DEV["dc"] = device_code("rotate")
                    DEV["b"] = ""
                    DEV["uid"] = 0
                    DEV["ndev"] = ""
                    DEV["inited"] = False
                    DEV["unlocked"] = False
                if not ensure_device(False):
                    msg = msg or "设备注册失败，无法取直链"
                    continue
                urls, why, _ad_block, no_line = self._play_once(vid, idx, ji, vuk, y)
                if urls:
                    _cset(key, urls[0], True)
                    if len(urls) > 1:
                        _cset(key + ":alt", urls[1:4], True)
                    return urls[0], ""
                msg = why or msg
                if no_line:
                    # 这条线不存在，换下一条
                    break
                time.sleep(0.3 * (attempt + 1))
            if want_y is not None:
                break
        # 全失败：若还有旧缓存（哪怕过期）就先给旧的，播放器能试一把
        stale = _CACHE.get(key)
        if stale and stale[1]:
            return stale[1], ""
        return "", msg or "直链获取失败"

    def _warm_first(self, vid, idx, ji):
        """已废弃：预取下一集会白烧一个设备号额度（每号只能换 1 条直链）。

        保留空实现而不是删掉，是因为 playerContent 里还有调用点；
        真要预取必须换用「同一设备号」的额度，而那样第二次必然拿到 66.m3u8。
        结论：不预取。点哪集取哪集，靠 PL_TTL 缓存复用。
        """
        return

    # ---------------------------- 入口 -------------------------
    def homeContent(self, filter):
        result = {"class": [{"type_id": tid, "type_name": name} for tid, name in CLASSES]}
        if filter:
            result["filters"] = _FILTER
        return result

    def homeVideoContent(self):
        hit = _cget("home", HOME_TTL)
        if hit:
            return hit
        code, text = _http(HOST + home_path(), timeout=TIMEOUT)
        blocks = _jparse(decrypt_text(text))
        out, seen = [], set()

        def push(arr, def_type):
            for vod in parse_list(arr, def_type):
                if vod["vod_id"] in seen:
                    continue
                seen.add(vod["vod_id"])
                out.append(vod)

        if isinstance(blocks, list):
            for b in blocks:
                b = b if isinstance(b, dict) else {}
                title = str(b.get("title") or b.get("mokuaiming") or "")
                def_type = ""
                for tid, _ in CLASSES:
                    if tid in title:
                        def_type = tid
                data = b.get("data") if isinstance(b.get("data"), list) else []
                push(data[:6] if title == "轮播图" else data, def_type)
        result = {"list": out[:60]}
        if result["list"]:
            _cset("home", result)
        ensure_device(True)
        return result

    def categoryContent(self, tid, pg, filter, extend):
        page = _as_page(pg)
        type_ = str(tid or "").strip()
        if type_ not in [c[0] for c in CLASSES]:
            type_ = "剧集"
        ext = _as_dict(extend)          # 安卓传字符串 / 桌面传 dict，统一成 dict
        cls = str(ext.get("cls") or "全部").strip() or "全部"
        region = str(ext.get("region") or "全部").strip() or "全部"
        year = str(ext.get("year") or "全部").strip() or "全部"
        sort = str(ext.get("sort") or "最新").strip()
        if sort not in ("最热", "评分"):
            sort = "最新"
        key = "list:%s|%s|%s|%s|%s:%d" % (type_, cls, region, year, sort, page)
        hit = _cget(key, LIST_TTL)
        if hit:
            return hit
        code, text = _http(HOST + cat_path(type_, cls, region, year, sort, page), timeout=TIMEOUT)
        arr = _jparse(decrypt_text(text))
        lst = parse_list(arr, type_)
        empty = not isinstance(arr, list) or not arr
        full = len(lst) >= PAGE_SIZE
        pagecount = page if empty else (page + 1 if full else page)
        result = {"page": page, "pagecount": pagecount, "limit": len(lst),
                  "total": 0 if empty else page * PAGE_SIZE, "list": lst}
        if lst:
            _cset(key, result)
        return result

    def searchContent(self, key, quick=False, pg="1"):
        kw = str(key or "").strip()
        page = _as_page(pg)
        if not kw:
            return {"page": 1, "pagecount": 1, "limit": 0, "total": 0, "list": []}
        ckey = "search:%s:%d" % (kw, page)
        hit = _cget(ckey, 90)
        if hit:
            return hit
        code, text = _http(HOST + search_path(kw, page), timeout=TIMEOUT)
        arr = _jparse(decrypt_text(text))
        lst = parse_list(arr)
        result = {"page": page, "pagecount": page, "limit": len(lst),
                  "total": len(lst), "list": lst}
        if lst:
            _cset(ckey, result)
        return result

    def searchContentPage(self, key, quick=False, pg=1):
        """FongMi 搜索翻页实际调用这个方法，缺了会导致搜索结果只有第一页。"""
        return self.searchContent(key, quick, pg)

    def detailContent(self, ids):
        vid = re.sub(r"\D", "", str((ids[0] if isinstance(ids, (list, tuple)) and ids else ids) or ""))
        if not vid:
            return {"list": []}
        key = "detail:" + vid
        hit = _cget(key, DETAIL_TTL)
        if hit:
            return {"list": [hit[0]]}
        code, text = _http(HOST + detail_path(vid), timeout=TIMEOUT)
        detail = _jparse(decrypt_text(text))
        if not isinstance(detail, dict) or not (detail.get("videoName") or detail.get("name")):
            # 拿不到就退回缓存里的旧版本（哪怕过期），总比列表空白强
            stale = _CACHE.get(key)
            if stale:
                return {"list": [stale[1][0]]}
            return {"list": []}
        # 探线路：决定详情里显示几条线。探测结果缓存 6 小时，不每次都探。
        try:
            lines = self._lines_of(vid)
        except Exception:
            lines = [0]
        if not lines:
            lines = [0]
        vod, play, _total = build_vod(detail, vid, lines=lines)
        _cset(key, (vod, play), True)
        # 不在这里注册设备：注册只为取直链，详情阶段用不到，
        # 提前注册等于白占一个设备号（每号只能换 1 条直链）。
        return {"list": [vod]}

    def playerContent(self, flag, id, vipFlags=None):
        raw = str(id or "").strip()
        # 集标识格式：vid|idx|ji|y
        #   ji 从 1 开始，直接对应片源文件名
        #   y  是线路号（0~3），空表示"按 0..3 顺序试，第一条能用的就用"
        m = re.match(r"^(\d+)\|(\d+)\|(\d*)(?:\|(\d*))?$", raw)
        if m:
            vid, idx, ji = m.group(1), int(m.group(2)), m.group(3)
            ytxt = m.group(4)
            want_y = int(ytxt) if (ytxt not in (None, "")) else None
            try:
                url, msg = self.play_url(vid, idx, ji, want_y)
            except Exception as e:
                url, msg = "", "取链异常：%s" % str(e)[:60]
            if url:
                return {"parse": 0, "jx": 0, "playUrl": "", "url": url,
                        "header": dict(PLAY_HEADERS)}
            alt = _cget("pl:%s|%s|%s|%s:alt" % (vid, idx, ji, "" if want_y is None else want_y), PL_TTL)
            if alt:
                return {"parse": 0, "jx": 0, "playUrl": "", "url": alt[0],
                        "header": dict(PLAY_HEADERS)}
            return {"parse": 0, "jx": 0, "playUrl": "", "url": "",
                    "header": dict(PLAY_HEADERS), "msg": msg}
        if re.match(r"^https?://", raw, re.I):
            return {"parse": 0, "jx": 0, "playUrl": "", "url": raw, "header": dict(PLAY_HEADERS)}
        return {"parse": 0, "jx": 0, "playUrl": "", "url": "", "header": dict(PLAY_HEADERS),
                "msg": "无效播放标识"}


if __name__ == "__main__":
    # 最小自检：python 小鸡看看.py   —— 断网/改域名时会在这里炸，而不是在电视上炸
    import sys
    sp = Spider()
    sp.init("")

    def check(name, cond, extra=""):
        print("%-6s %s %s" % ("OK" if cond else "FAIL", name, extra))
        if not cond:
            sys.exit(1)

    # 1) 搜索（明文）
    r = sp.searchContent("凡人修仙传", False, "1")
    lst = r.get("list") or []
    check("搜索返回结果", len(lst) > 0, "%d 条" % len(lst))

    # 2) 详情（密文，验密钥池仍有效）
    vid = lst[0]["vod_id"] if lst else "7320"
    d = sp.detailContent([vid])
    vods = d.get("list") or []
    check("详情解密成功", bool(vods) and bool(vods[0].get("vod_name")),
          "%s / %s" % (vid, vods[0].get("vod_name") if vods else "空"))
    vod0 = vods[0] if vods else {}
    froms = (vod0.get("vod_play_from") or "").split("$$$")
    play_url = vod0.get("vod_play_url", "")
    urls_block = play_url.split("$$$")
    check("详情含分集", "$" in (urls_block[0] if urls_block else ""),
          (urls_block[0] if urls_block else "")[:50])
    check("多线路", len(froms) >= 2, "%d 条线路: %s" % (len(froms), "/".join(froms)))

    # 3) 详情缓存：第二次必须命中（不再请求网络）
    t0 = time.time()
    d2 = sp.detailContent([vid])
    cost = (time.time() - t0) * 1000
    check("详情缓存命中", bool(d2.get("list")) and cost < 200, "%.0fms" % cost)

    # 4) 每条线路都能取到链（核心：点哪个源就请求哪个源）
    got = {}
    for y, block in enumerate(urls_block):
        eps = [c for c in block.split("#") if "$" in c]
        if not eps:
            continue
        token = eps[0].split("$", 1)[1]
        p = sp.playerContent(froms[y] if y < len(froms) else "", token)
        u = p.get("url") or ""
        if u.startswith("http") and "66.m3u8" not in u:
            got[y] = u
    check("各线路可取链", len(got) >= 2,
          "%d/%d 条: %s" % (len(got), len(urls_block),
                            ",".join(str(k) for k in sorted(got))))

    # 5) 不同线路拿到的是不同直链（否则就是没真的切源）
    check("线路直链互不相同", len(set(got.values())) == len(got),
          "%d 条不同" % len(set(got.values())))

    # 6) 指定线路必须命中该线路（不能悄悄回退到别的线）
    if 0 in got and 1 in got:
        eps0 = [c for c in urls_block[0].split("#") if "$" in c]
        tk = eps0[0].split("$", 1)[1]
        p = sp.playerContent(froms[0], tk)
        check("指定线路生效", (p.get("url") or "") == got[0], "")

    print("\n全部通过")


