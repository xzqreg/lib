# -*- coding: utf-8 -*-
"""
@header({
  searchable: 1,
  filterable: 1,
  quickSearch: 1,
  title: '4K影视',
  lang: 'hipy'
})
"""
"""
4K影视 (com.kqkd.sgjm.az) TVBox / hipy 源

transport v3 协议自实现：
  P-256 ECDH 握手 -> HKDF 派生会话密钥 -> AES-GCM 加密业务 protobuf

依赖：requests, pycryptodome（hipy 环境一般自带）

安卓 4.x APK 适配（FongMi 套壳 / Chaquopy，CPython 3.8）：
  - class Spider 继承 base.spider.Spider，ImportError 时用同签名空壳兜底
  - 补 getDependence() / searchContentPage() / destroy()
  - extend 兼容 JSON 字符串（安卓传 str，桌面传 dict）
  - ids 兼容 JSON 字符串 / 逗号分隔串
  - 会话缓存多候选目录（安卓 tempfile 目录常不可写）
  - Crypto 两档兜底（Crypto -> Cryptodome），全缺时给明确报错而不是 NoneType
  - 只用 Python 3.8 语法与内置包（APK 没有 cryptography / pyquery / jsonpath 等）
"""
import sys
import os
import json
import time
import zlib
import hmac
import uuid
import tempfile
import hashlib
import random

try:
    import secrets                      # 3.6+，握手私钥优先用它
except Exception:                       # pragma: no cover
    secrets = None

try:
    import requests
except Exception:                       # pragma: no cover - 安卓 APK 正常走上面
    requests = None

# 安卓 4.x APK 只烧进 pycryptodome（import Crypto），桌面环境有的装的是 Cryptodome。
try:
    from Crypto.Cipher import AES
except Exception:  # pragma: no cover
    try:
        from Cryptodome.Cipher import AES
    except Exception:
        AES = None


def _need_aes():
    """拿不到 AES-GCM 时给一句能看懂的话，别让它变成 NoneType has no attribute。"""
    if AES is None:
        raise Exception("缺少 pycryptodome：需要 Crypto.Cipher.AES（安卓4 APK 已内置）")
    return AES


# --------------------------------------------------------------------------- 常量
HOST = "103.236.60.72"
PORT = 19981                                   # 2026-11 起服务端从 19987 换到 19981
PORT_CANDIDATES = (19981, 19987)               # 端口会轮换：握手时依次尝试，成功的写进会话缓存
BASE = "/app/bn"
KEY_IDS = "83e093e7caf460c8de4bd75f1faf22d77383f62165d48ed2011eaf227f59e06e"
CLIENT_VERSION = "6.0.6"
DEVICE_ID = "d1d4721f28a0b5ee"          # 16 字符；服务端用 sha256(它) 校验
ACCOUNT = "3574628454"
PASSWORD = "Qqboy@362421"

# 模块 / 动作
M_USER, M_VOD = 2, 3
A_LOGIN = 30
A_USER_INFO = 32   # 用户信息（field 27 = 会员到期时间，epoch 秒）
A_AD_REWARD = 40   # 看激励广告领会员（UserAdRewardRequest）
A_LIST = 61        # 列表/搜索
A_DETAIL = 62      # 详情
A_PLAY = 69        # 播放地址

VIP_SECONDS = 12 * 3600   # 一次广告奖励的会员时长（服务端下发 43200 秒）

CHANNELS = [
    ("电视剧", "1"),
    ("动漫", "2"),
    ("电影", "3"),
    ("综艺", "4"),
    ("直播", "5"),
]

SORTS = [
    ("热播榜", "vod_hits_week"),
    ("最新", "time"),
    ("高分", "vod_score"),
]

# 服务端线路代号 -> 安卓端显示名（按详情里 f75 的顺序）
LINE_NAMES = {
    "BBA": "AG蓝光",
    "co": "KF蓝光",
    "zijianm3u8": "臻彩4K",
    "SH4K": "臻享4K",
    "shvip": "SH蓝光",
    "vod_1080": "CK蓝光",
    "zy1080_01": "CK1蓝光",
    "zy1080_02": "CK2蓝光",
    "youku": "YK蓝光",
}

def _cache_dirs():
    """安卓上 tempfile.gettempdir() 常常指向 APK assets 里的只读目录，多列几个候选。"""
    out = []
    for k in ("TMPDIR", "TEMP", "TMP", "HOME", "USERPROFILE"):
        v = os.environ.get(k)
        if v and v not in out:
            out.append(v)
    for p in ("/data/local/tmp", "/sdcard/Android/data", "/sdcard", os.getcwd()):
        if p and p not in out:
            out.append(p)
    try:
        td = tempfile.gettempdir()
        if td and td not in out:
            out.append(td)
    except Exception:
        pass
    return out


CACHE_CANDIDATES = [os.path.join(d, "4kys_session.json") for d in _cache_dirs()]
CACHE_FILE = CACHE_CANDIDATES[0]


# --------------------------------------------------------------------------- P-256
class P256:
    P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
    A = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFC
    B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
    N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
    GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
    GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5

    @classmethod
    def _add(cls, p, q):
        if p is None:
            return q
        if q is None:
            return p
        x1, y1 = p
        x2, y2 = q
        if x1 == x2 and (y1 + y2) % cls.P == 0:
            return None
        if p == q:
            lam = (3 * x1 * x1 + cls.A) * pow(2 * y1, cls.P - 2, cls.P) % cls.P
        else:
            lam = (y2 - y1) * pow(x2 - x1, cls.P - 2, cls.P) % cls.P
        x3 = (lam * lam - x1 - x2) % cls.P
        y3 = (lam * (x1 - x3) - y1) % cls.P
        return (x3, y3)

    @classmethod
    def _mul(cls, k, p):
        r = None
        while k:
            if k & 1:
                r = cls._add(r, p)
            p = cls._add(p, p)
            k >>= 1
        return r

    @classmethod
    def gen(cls):
        if secrets is not None:
            d = secrets.randbelow(cls.N - 1) + 1
        else:                                   # pragma: no cover
            d = random.randrange(1, cls.N)
        pub = cls._mul(d, (cls.GX, cls.GY))
        raw = b"\x04" + pub[0].to_bytes(32, "big") + pub[1].to_bytes(32, "big")
        return d, raw

    @classmethod
    def shared_x(cls, d, peer_raw):
        if not peer_raw or len(peer_raw) != 65 or peer_raw[0] != 0x04:
            raise Exception("handshake peer key invalid")
        px = int.from_bytes(peer_raw[1:33], "big")
        py = int.from_bytes(peer_raw[33:65], "big")
        s = cls._mul(d, (px, py))
        return s[0].to_bytes(32, "big")


# --------------------------------------------------------------------------- protobuf
def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _tag(no, wt):
    return _varint((no << 3) | wt)


def f_var(no, val):
    return _tag(no, 0) + _varint(val)


def f_bytes(no, data):
    return _tag(no, 2) + _varint(len(data)) + data


def _read_varint(b, i):
    v = 0
    sh = 0
    while i < len(b):
        x = b[i]
        i += 1
        v |= (x & 0x7F) << sh
        sh += 7
        if not (x & 0x80):
            return v, i
    return None, i


def pb_parse(b):
    """返回 [(field_no, wire_type, value)]，value 对 varint 是 int，对 2 是 bytes"""
    out = []
    i = 0
    while i < len(b):
        tag, i = _read_varint(b, i)
        if tag is None or tag == 0:
            break
        wt, fn = tag & 7, tag >> 3
        if wt == 0:
            v, i = _read_varint(b, i)
            if v is None:
                break
            out.append((fn, 0, v))
        elif wt == 2:
            ln, i = _read_varint(b, i)
            if ln is None or i + ln > len(b):
                break
            out.append((fn, 2, b[i:i + ln]))
            i += ln
        elif wt == 5:
            out.append((fn, 5, b[i:i + 4]))
            i += 4
        elif wt == 1:
            out.append((fn, 1, b[i:i + 8]))
            i += 8
        else:
            break
    return out


def pb_get(b, no, default=None):
    for fn, wt, v in pb_parse(b):
        if fn == no:
            return v
    return default


def pb_all(b, no):
    return [v for fn, wt, v in pb_parse(b) if fn == no]


def _txt(v):
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except Exception:
            return ""
    return str(v)


# --------------------------------------------------------------------------- 传输
class Transport(object):
    def __init__(self):
        if requests is None:
            raise Exception("缺少 requests（安卓4 APK 已内置，请检查引擎包）")
        _need_aes()
        self.s = requests.Session()
        self.s.trust_env = False          # 忽略环境里的 HTTP_PROXY 等变量
        self.s.headers.update({
            "User-Agent": "okhttp/3.12.13",
            "Content-Type": "application/x-protobuf",
            "Accept-Encoding": "identity",
            "X-Transport-Key-Ids": KEY_IDS,
        })
        self.device_hdr = hashlib.sha256(DEVICE_ID.encode()).hexdigest()
        self.seq = 0
        self.session_id = None
        self.master = None
        self.user_token = None
        self.vip_until = 0
        self._logging_in = False
        if not self._load_cache():          # 复用会话，省掉握手+登录（TVBox 每次请求可能新起进程）
            self.handshake()

    # 会话缓存：TVBox 每次调用常常是独立进程，缓存可把首屏耗时从数秒降到一次 RPC
    def _load_cache(self):
        global CACHE_FILE
        for path in CACHE_CANDIDATES:
            try:
                raw = open(path, "r", encoding="utf-8").read()
            except Exception:
                continue
            try:
                obj = json.loads(raw)
                if time.time() - obj.get("ts", 0) > 12 * 3600:
                    continue
                if obj.get("dev") != DEVICE_ID:
                    continue
                master = bytes.fromhex(obj["master"])
                if len(master) != 32:
                    continue
                self.session_id = obj["sid"]
                self.master = master
                self.user_token = obj.get("tok")
                self.vip_until = obj.get("vip") or 0
                if obj.get("port"):
                    globals()["PORT"] = int(obj["port"])   # 复用上次握手成功的端口
                CACHE_FILE = path                            # 写回同一份，别到处开花
                return True
            except Exception:
                continue
        return False

    def _save_cache(self):
        global CACHE_FILE
        blob = {"sid": self.session_id, "master": self.master.hex(),
                "tok": self.user_token, "vip": self.vip_until,
                "port": PORT,
                "ts": time.time(), "dev": DEVICE_ID}
        # 依次尝试候选目录，第一个写成功的就固定下来（安卓上大部分目录只读）
        for path in [CACHE_FILE] + [p for p in CACHE_CANDIDATES if p != CACHE_FILE]:
            try:
                f = open(path, "w", encoding="utf-8")
                try:
                    json.dump(blob, f)
                finally:
                    f.close()
                CACHE_FILE = path
                return
            except Exception:
                continue

    def _url(self, path):
        return "http://%s:%d%s%s" % (HOST, PORT, BASE, path)

    def handshake(self):
        d, pub = P256.gen()
        caps = f_var(1, 1) + f_var(3, 1)
        req = f_bytes(1, pub) + f_bytes(2, CLIENT_VERSION.encode()) + f_bytes(3, caps)
        last = None
        body = None
        for port in PORT_CANDIDATES:
            globals()["PORT"] = port
            for attempt in range(4):
                try:
                    r = self.s.post(self._url("/v3/handshake"), data=req,
                                    headers={"X-Transport-Device": self.device_hdr}, timeout=20)
                except Exception as e:
                    last = str(e)[:60]
                    break
                if r.status_code == 200:
                    body = r.content
                    break
                last = r.status_code
                if r.status_code == 429:
                    # 握手有限流：短退避（引擎 15s 超时，不能睡太久）
                    time.sleep(1 + attempt)
                    continue
                break
            if body is not None:
                break
        if body is None:
            raise Exception("handshake HTTP %s" % (last if last is not None else "timeout"))
        sid = pb_get(body, 1)
        spub = pb_get(body, 2)
        if not sid or not spub or len(spub) != 65:
            raise Exception("handshake response invalid")
        self.session_id = _txt(sid)
        shared = P256.shared_x(d, spub)
        prk = hmac.new(sid, shared, hashlib.sha256).digest()
        self.master = hmac.new(prk, b"v3-session" + b"\x01", hashlib.sha256).digest()
        self._save_cache()

    def _deflate(self, data):
        co = zlib.compressobj(6, zlib.DEFLATED, -15)
        return co.compress(data) + co.flush()

    def _inflate(self, data):
        for wbits in (-15, 15, 47):
            try:
                return zlib.decompress(data, wbits)
            except Exception:
                pass
        return data

    def _gcm_enc(self, plain):
        iv = bytes(random.getrandbits(8) for _ in range(12))
        c = _need_aes().new(self.master, _need_aes().MODE_GCM, nonce=iv)
        c.update(b"v3-request")
        ct, tag = c.encrypt_and_digest(plain)
        return iv + ct + tag

    def _gcm_dec(self, blob):
        if not blob or len(blob) < 28:
            raise Exception("rpc response body invalid")
        iv, ct, tag = blob[:12], blob[12:-16], blob[-16:]
        c = _need_aes().new(self.master, _need_aes().MODE_GCM, nonce=iv)
        c.update(b"v3-response")
        return c.decrypt_and_verify(ct, tag)

    def login(self, account=None, password=None):
        account = account or ACCOUNT
        password = password or PASSWORD
        pl = f_bytes(1, account.encode()) + f_bytes(2, password.encode())
        self._logging_in = True
        try:
            resp = self._rpc_once(M_USER, A_LOGIN, pl)
        finally:
            self._logging_in = False
        payload = pb_get(resp, 4) or b""
        tok = pb_get(payload, 2)
        self.user_token = _txt(tok) if tok else None
        self._save_cache()
        return self.user_token

    def vip_expire(self):
        """服务端会员到期时间（epoch 秒），0 表示没有会员。"""
        resp = self.rpc(M_USER, A_USER_INFO, b"")
        info = pb_get(pb_get(resp, 4) or b"", 1) or b""
        exp = pb_get(info, 27)
        return exp if isinstance(exp, int) else 0

    def claim_vip(self):
        """绕过手机版 15 秒激励广告：用一条伪造的“广告已看完”上报领会员。

        手机版流程 = 播 15s 激励视频 -> 上报 UserAdRewardRequest(交易号, isReward)
        -> 服务端给 43200 秒会员。实测服务端只校验「交易号非空 + isReward=1」，
        不校验广告是否真的播过（记录里 delivery=local，完全信客户端上报）。

        安全起见先向服务端查真实到期时间，只有真过期才上报一次，绝不叠加：
        每次播放被拦才查一次，正常一天最多领 1~2 次。

        ponytail: 服务端一旦改成校验广告平台回执（trans_id 真实性），这里就失效，
                  届时升级为复用真实广告回执。
        """
        if not self.user_token:
            self.login()
        try:
            exp = self.vip_expire()
        except Exception:
            self.login()            # 缓存的 token 失效：重登一次再查
            exp = self.vip_expire()
        if exp > time.time() + 120:
            self.vip_until = exp    # 还有会员，什么都不用做
            self._save_cache()
            return True
        # LogAdData { 6: orderNo(交易号), 7: isReward }
        log = f_bytes(6, uuid.uuid4().hex.encode()) + f_var(7, 1)
        resp = self.rpc(M_USER, A_AD_REWARD, f_bytes(5, log))
        info = pb_get(pb_get(resp, 4) or b"", 1) or b""
        new_exp = pb_get(info, 27)
        self.vip_until = new_exp if isinstance(new_exp, int) and new_exp > exp else exp + VIP_SECONDS
        self._save_cache()
        return self.vip_until > time.time()

    def rpc(self, module, action, payload=b""):
        try:
            return self._rpc_once(module, action, payload)
        except Exception as e:
            msg = str(e)
            # 只有会话失效/网络类错误才值得重新握手；业务错误直接抛出
            if not any(k in msg for k in ("session", "transport", "rpc HTTP", "Connection",
                                          "timed out", "Max retries", "unnel")):
                raise
            self.user_token = None
            self.handshake()
            try:
                self.login()
            except Exception:
                pass
            return self._rpc_once(module, action, payload)

    def _rpc_once(self, module, action, payload=b""):
        # 不在这里自动登录：首页/分类/详情/搜索/播放都不需要用户态，
        # 少一次往返，避免触发引擎 15s 超时
        self.seq += 1
        rid = int(time.time() * 1000) * 1000 + self.seq
        core = (f_var(1, rid) + f_var(2, module) + f_var(3, action)
                + f_bytes(4, DEVICE_ID.encode()))
        if self.user_token:
            core += f_bytes(5, self.user_token.encode())
        if payload:
            core += f_bytes(6, payload)
        core += f_var(7, int(time.time() * 1000))

        cipher = self._gcm_enc(self._deflate(core))
        frame = f_var(1, rid) + f_bytes(2, cipher)
        r = self.s.post(self._url("/v3"), data=frame,
                        headers={"X-Session-Id": self.session_id,
                                 "X-Transport-Device": self.device_hdr}, timeout=20)
        if r.status_code != 200:
            raise Exception("rpc HTTP %d" % r.status_code)
        body = r.content
        blob = None
        for fn, wt, v in pb_parse(body):
            if fn == 2 and wt == 2:
                blob = v
        if blob is None:
            # 服务端明文错误
            st = pb_get(body, 3)
            raise Exception("rpc error: %s" % (_txt(st) if st else body[:80]))
        plain = self._inflate(self._gcm_dec(blob))
        st = pb_get(plain, 3)
        if st and _txt(st) != "ok":
            raise Exception("api: %s" % _txt(st))
        return plain


# --------------------------------------------------------------------------- 解析
def parse_items(payload):
    """列表 payload -> [{...}]"""
    out = []
    for raw in pb_all(payload, 1):
        if not isinstance(raw, bytes):
            continue
        item = {
            "vod_id": str(pb_get(raw, 1) or ""),
            "vod_name": _txt(pb_get(raw, 3) or b""),
            "vod_pic": _txt(pb_get(raw, 13) or pb_get(raw, 6) or pb_get(raw, 7) or b""),
            "vod_remarks": _txt(pb_get(raw, 11) or pb_get(raw, 9) or b""),
            "vod_year": _txt(pb_get(raw, 18) or b"")[:4] or str(pb_get(raw, 2) or ""),
            "vod_area": _txt(pb_get(raw, 16) or pb_get(raw, 28) or b""),
            "vod_content": _txt(pb_get(raw, 20) or pb_get(raw, 21) or b""),
            "vod_actor": ",".join(_txt(x) for x in pb_all(raw, 14) if x),
            "vod_director": _txt(pb_get(raw, 15) or b""),
        }
        if item["vod_name"]:
            out.append(item)
    return out


def parse_detail(payload):
    d = {
        "id": pb_get(payload, 1),
        "name": _txt(pb_get(payload, 5) or b""),
        "pic": _txt(pb_get(payload, 13) or pb_get(payload, 6) or b""),
        "desc": _txt(pb_get(payload, 21) or pb_get(payload, 71) or b""),
        "remarks": _txt(pb_get(payload, 22) or b""),
        "area": _txt(pb_get(payload, 28) or pb_get(payload, 16) or b""),
        "year": _txt(pb_get(payload, 30) or pb_get(payload, 2) or b""),
        "director": _txt(pb_get(payload, 18) or b""),
        "actors": ",".join(_txt(x) for x in pb_all(payload, 17) if x and b":" not in x),
        "groups": [],
    }
    # f75: 线路组 {f1: 线路名, f2: repeated {f3: token, f4: 集号}}
    for grp in pb_all(payload, 75):
        if not isinstance(grp, bytes):
            continue
        gname = _txt(pb_get(grp, 1) or b"") or "线路"
        eps = []
        for ep in pb_all(grp, 2):
            if not isinstance(ep, bytes):
                continue
            tok = pb_get(ep, 3)
            if not tok:
                continue
            eps.append({
                "name": _txt(pb_get(ep, 4) or b"") or _txt(tok),
                "token": _txt(tok),
                "idx": pb_get(ep, 1) or 0,
            })
        if eps:
            d["groups"].append({"name": gname, "episodes": eps})
    return d


# --------------------------------------------------------------------------- Spider
_TP = None

REGIONS = ["全部", "中国", "中国香港", "中国台湾", "美国", "韩国", "日本", "泰国", "英国", "新加坡"]
LANGS = ["全部", "国语", "粤语", "英语", "日语", "韩语", "闽南语", "其它"]
YEARS = ["全部"] + [str(y) for y in range(2026, 2009, -1)] + ["更早"]
GENRES = ["全部", "剧情", "古装", "战争", "青春偶像", "喜剧", "家庭", "犯罪", "动作", "奇幻",
          "历史", "悬疑", "爱情", "都市", "武侠", "科幻", "恐怖", "惊悚", "冒险", "动画",
          "热血", "玄幻", "真人秀", "综艺", "音乐", "纪录片", "运动", "儿童", "教育", "军事"]


def _opts(names):
    out = [{"n": "全部", "v": ""}]
    for n in names:
        if n != "全部":
            out.append({"n": n, "v": n})
    return out


# 安卓 4.x FongMi 引擎要求源提供 class Spider，且宿主会先调 getDependence()。
# 桌面 hipy / DSPlayer 没有 base.spider 模块，用同签名空壳兜底，两边都能加载。
try:
    _HERE = os.path.dirname(os.path.abspath(__file__))
except Exception:  # pragma: no cover
    _HERE = os.getcwd()
for _p in (_HERE, os.path.join(_HERE, "..")):
    if _p and _p not in sys.path:
        sys.path.append(_p)

try:
    from base.spider import Spider as _BaseSpider
    _HOST_ENGINE = "base.spider"
except Exception:
    class _BaseSpider(object):
        def getDependence(self):
            return []

        def searchContentPage(self, key, pg="1"):
            return self.searchContent(key, False, pg)

        def destroy(self):
            return None

    _HOST_ENGINE = "standalone"


def _ext_dict(extend):
    """安卓引擎把 extend 传成 JSON 字符串，桌面传 dict，两种都要认。"""
    if isinstance(extend, dict):
        return extend
    if isinstance(extend, str):
        s = extend.strip()
        if s.startswith("{"):
            try:
                v = json.loads(s)
                if isinstance(v, dict):
                    return v
            except Exception:
                return {}
    return {}


def _first_id(ids):
    """ids 在安卓端可能是 JSON 数组串 / 逗号串 / 单值，统一取出第一个。"""
    if isinstance(ids, (list, tuple)):
        return str(ids[0]) if ids else ""
    s = str(ids or "").strip()
    if s.startswith("["):
        try:
            v = json.loads(s)
            if isinstance(v, list) and v:
                return str(v[0])
        except Exception:
            pass
    return s.split(",")[0].strip()


class Spider(_BaseSpider):
    def __init__(self, query_params=None, t4_api=None):
        self.t = None
        self.extend = ""

    def getName(self):
        return "4K影视"

    # ---------------- 安卓 4.x base.Spider 契约 ----------------
    def getDependence(self):
        """APK 已烧进 requests + pycryptodome，不需要下载额外依赖。"""
        return []

    def searchContentPage(self, *args, **kwargs):
        """安卓 base.Spider 的搜索分页入口。

        不同壳子调用参数个数不一致：有的是 (key, pg)，有的是 (key, quick, pg)，
        这里两种都接，统一归一成 searchContent(key, quick, pg)。
        """
        key = args[0] if len(args) > 0 else kwargs.get("key", "")
        quick = False
        pg = "1"
        if len(args) >= 3:
            quick, pg = args[1], args[2]
        elif len(args) == 2:
            # 第二个参数到底是 quick 还是 pg，按类型判断：数字/数字串当页码
            a1 = args[1]
            if isinstance(a1, bool):
                quick = a1
            elif isinstance(a1, int) or (isinstance(a1, str) and a1.strip().isdigit()):
                pg = a1
            else:
                quick = bool(a1)
        else:
            quick = kwargs.get("quick", False)
            pg = kwargs.get("pg", kwargs.get("page", "1"))
        return self.searchContent(key, quick, pg)

    def destroy(self):
        self.t = None
        return None

    def init(self, extend=""):
        self.extend = extend or ""
        return None

    def _tp(self):
        global _TP
        if _TP is not None:
            return _TP
        if self.t is None:
            self.t = Transport()
            _TP = self.t
        return self.t

    def _cat(self, channel, page, sort_key="time", area="", lang="", year="", genre="", keyword=b""):
        f5 = f_bytes(3, channel.encode())          # 1电视剧 2动漫 3电影 4综艺 5直播
        if genre:
            f5 += f_bytes(8, genre.encode())       # 类型
        if area:
            f5 += f_bytes(6, area.encode())
        if lang:
            f5 += f_bytes(7, lang.encode())
        if year:
            f5 += f_bytes(9, year.encode())
        f5 += f_var(17, 30) + f_bytes(18, sort_key.encode()) + f_var(19, 1)
        pl = f_bytes(1, keyword) + f_var(2, page) + f_var(3, 30) + f_bytes(5, f5)
        resp = self._tp().rpc(M_VOD, A_LIST, pl)
        return parse_items(pb_get(resp, 4) or b"")

    # ---------------- TVBox / hipy 接口（返回 dict）
    def homeContent(self, filter=False):
        cats = [{"type_name": name, "type_id": tid} for name, tid in CHANNELS]
        filters = {}
        for _, tid in CHANNELS:
            if tid == "5":
                continue
            filters[tid] = [
                {"key": "sort", "name": "排序", "value": [{"n": n, "v": v} for n, v in SORTS]},
                {"key": "genre", "name": "类型", "value": _opts(GENRES)},
                {"key": "area", "name": "地区", "value": _opts(REGIONS)},
                {"key": "year", "name": "年份", "value": _opts(YEARS)},
                {"key": "lang", "name": "语言", "value": _opts(LANGS)},
            ]
        result = {"class": cats, "filters": filters}
        try:
            result["list"] = self._cat(CHANNELS[0][1], 1)
        except Exception as e:
            result["list"] = []
            result["msg"] = str(e)
        return result

    def homeVideoContent(self):
        try:
            return {"list": self._cat(CHANNELS[0][1], 1)}
        except Exception:
            return {"list": []}

    def categoryContent(self, tid, pg, filter, extend):
        try:
            page = int(pg)
        except Exception:
            page = 1
        channel = tid if tid in [c for _, c in CHANNELS] else CHANNELS[0][1]
        ext = _ext_dict(extend)          # 安卓传 JSON 字符串，桌面传 dict
        try:
            vlist = self._cat(channel, page,
                              sort_key=ext.get("sort") or "time",
                              genre=ext.get("genre") or "",
                              area=ext.get("area") or "",
                              lang=ext.get("lang") or "",
                              year=ext.get("year") or "")
        except Exception:
            vlist = []
        return {"list": vlist, "page": page, "pagecount": 9999,
                "limit": 30, "total": 999999}

    def detailContent(self, ids):
        vod_id = _first_id(ids)
        resp = self._tp().rpc(M_VOD, A_DETAIL, f_var(1, int(vod_id)))
        d = parse_detail(pb_get(resp, 4) or b"")

        froms, urls = [], []
        for gi, g in enumerate(d["groups"]):
            code = g["name"] or ""
            gname = LINE_NAMES.get(code) or code or ("线路%d" % (gi + 1))
            if gname in froms:
                gname = "%s-%d" % (gname, gi + 1)
            froms.append(gname)
            urls.append("#".join("%s$%s" % (e["name"], e["token"]) for e in g["episodes"]))

        vod = {
            "vod_id": vod_id,
            "vod_name": d["name"],
            "vod_pic": d["pic"],
            "vod_year": d["year"],
            "vod_area": d["area"],
            "vod_remarks": d["remarks"],
            "vod_actor": d["actors"],
            "vod_director": d["director"],
            "vod_content": d["desc"],
            "vod_play_from": "$$$".join(froms) if froms else "默认",
            "vod_play_url": "$$$".join(urls) if urls else "",
        }
        return {"list": [vod]}

    def searchContent(self, key, quick, pg=1):
        try:
            page = int(pg)
        except Exception:
            page = 1
        pl = (f_bytes(1, key.encode()) + f_var(2, page) + f_var(3, 30)
              + f_bytes(5, f_var(17, 30) + f_bytes(18, b"vod_hits_week") + f_var(19, 1)))
        try:
            resp = self._tp().rpc(M_VOD, A_LIST, pl)
            vlist = parse_items(pb_get(resp, 4) or b"")
        except Exception:
            vlist = []
        return {"list": vlist}

    def playerContent(self, flag, pid, vipFlags=None):
        pid = str(pid or "").strip()
        header = {"User-Agent": "okhttp/3.12.13"}
        # f1 是源/清晰度序号，每条线路不一样，逐个重试；直播频道（zb-xxx）固定 7
        order = (7, 1, 2, 3, 4, 5, 6, 8) if pid.startswith("zb-") else (2, 1, 3, 4, 5, 6, 7, 8, 0)
        for attempt in (0, 1):
            blocked = False
            for q in order:
                try:
                    resp = self._tp().rpc(M_VOD, A_PLAY, f_var(1, q) + f_bytes(2, pid.encode()))
                    payload = pb_get(resp, 4) or b""
                    url = _txt(pb_get(payload, 2) or b"")
                    if url:
                        return {"parse": 0, "playUrl": "", "url": url, "header": header}
                except Exception as e:
                    msg = str(e)
                    # 手机版现在是「先登录 + 会员才能播」，未登录/未领会员时自动补
                    if "会员" in msg or "登录" in msg:
                        blocked = True
                        break
                    continue
            if blocked and attempt == 0:
                try:
                    self._tp().claim_vip()      # 免看广告领会员
                except Exception:
                    pass
                continue
            break
        # 接口没给地址、但本身是网页链接（如 youku）时，交给外部解析
        if pid.startswith("http://") or pid.startswith("https://"):
            return {"parse": 1, "playUrl": "", "url": pid, "header": header}
        return {"parse": 0, "playUrl": "", "url": "", "header": header}

    def localProxy(self, params):
        return [404, "text/plain", ""]

    def isVideoFormat(self, url):
        return False

    def manualVideoCheck(self):
        return False


if __name__ == "__main__":
    # 自检：首页 -> 分类 -> 详情 -> 搜索，全程不领会员、不改账号状态
    sp = Spider()
    sp.init("")
    print("engine:", _HOST_ENGINE, "| aes:", AES is not None, "| requests:", requests is not None)

    h = sp.homeContent()
    print("class:", len(h.get("class", [])), "home list:", len(h.get("list", [])), h.get("msg", ""))

    # 安卓端 extend 是 JSON 字符串，这里按字符串传一遍验证兼容
    c = sp.categoryContent("1", "1", False, json.dumps({"area": "中国"}))
    print("cat:", len(c["list"]))
    assert c["list"], "categoryContent 无数据"

    vod = sp.detailContent([c["list"][0]["vod_id"]])["list"][0]
    froms = vod["vod_play_from"].split("$$$")
    eps = vod["vod_play_url"].split("$$$")[0].split("#")
    print("detail:", vod["vod_name"], "| lines:", len(froms), "| eps:", len(eps))
    assert froms and eps, "detailContent 缺线路或剧集"

    # ids 传 JSON 串（安卓写法）也要能解析
    assert _first_id(json.dumps([c["list"][0]["vod_id"]])) == str(c["list"][0]["vod_id"])
    print("search:", len(sp.searchContentPage(vod["vod_name"][:2], False, "1")["list"]))
    print("selfcheck OK")
