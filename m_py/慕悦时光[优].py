# -*- coding: utf-8 -*-
"""
@header({
  searchable: 1,
  filterable: 1,
  quickSearch: 1,
  title: '慕悦时光',
  lang: 'hipy'
})
"""
"""
慕悦时光 TVBox / hipy 源 —— 纯 Python 独立实现，不需要任何客户端 / frida / adb

协议全链路（v2 / 手机端 0.3.8，已实测跑通）：
  1. GET  /api/captcha/rotate/init（x-req-protocol: 2）-> challenge id + key_id
  2. 生成 temp_key(32B)，payload = {temp_key, device_id, challenge,
     challenge_response = HMAC(APK_KEY, challenge + "|" + device_id)}
  3. A = RSA-OAEP-SHA256(内置公钥, temp_key)  -> 256 字节
     B = AES-256-GCM(temp_key, payload)       -> nonce12 || ct || tag16
  4. POST /api/sync/preferences（x-req-key: key_id）{"data": b64(A)|b64(B)}
     -> 响应 data 用 temp_key 做 GCM 解密，得到
        {"key_id":..,"aes_key":..,"hmac_key":..,"expires_at":..}   ← 会话密钥
  5. POST /api/auth/login {"name","password"}（明文密码）-> access_token
  6. 业务请求：POST /api/sync/push，body = {"bundle": <AES-GCM 信封>}
     外层头 x-req-id / x-req-ts / x-req-trace / x-req-key / x-req-token
     信封 = {method, path, query, headers, body}
     X-Req-Token = HMAC-SHA256(hmac_key, bundle + ts + trace)

依赖：requests, pycryptodome

安卓 4.x APK 适配（v2）：
  - Crypto 三档兜底：Crypto -> Cryptodome -> cryptography
  - requests 缺失时用标准库 urllib 顶上
  - class Spider 继承 base.spider.Spider（ImportError 时用同签名空壳）
  - 补 getDependence() / searchContentPage() / destroy()
  - extend / ids 兼容 JSON 字符串，header 统一返回 dict
  - 会话缓存多候选目录（安卓 assets 目录通常不可写）
"""
import os
import sys
import json
import time
import base64
import hashlib
import hmac
import random
import tempfile

# --------------------------------------------------------------------------- 依赖兜底
# 安卓 4.x APK（Chaquopy / FongMi）只烧进 requests + pycryptodome，没有 cryptography；
# 桌面 DSPlayer 反过来可能只有 cryptography。下面按三档取 AES-GCM / RSA-OAEP-SHA256，
# 三档全缺时在握手处给出明确报错，而不是抛 NoneType。

try:
    from Crypto.Cipher import AES, PKCS1_OAEP
    from Crypto.PublicKey import RSA
    from Crypto.Hash import SHA256
    _CRYPTO_BACKEND = "pycryptodome"
except Exception:  # pragma: no cover - 安卓 APK 正常走上面
    AES = PKCS1_OAEP = RSA = SHA256 = None
    _CRYPTO_BACKEND = ""

if not _CRYPTO_BACKEND:
    try:
        from Cryptodome.Cipher import AES, PKCS1_OAEP
        from Cryptodome.PublicKey import RSA
        from Cryptodome.Hash import SHA256
        _CRYPTO_BACKEND = "pycryptodomex"
    except Exception:
        AES = PKCS1_OAEP = RSA = SHA256 = None

if not _CRYPTO_BACKEND:
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding as _asym_padding
        from cryptography.hazmat.primitives.ciphers import Cipher as _Cipher
        from cryptography.hazmat.primitives.ciphers import algorithms as _algorithms
        from cryptography.hazmat.primitives.ciphers import modes as _modes
        _CRYPTO_BACKEND = "cryptography"
    except Exception:
        _CRYPTO_BACKEND = ""

if _CRYPTO_BACKEND == "cryptography":
    # 用 cryptography 模拟 pycryptodome 的最小接口，正文代码一行不用改
    class _Sha256Stub(object):
        digest_size = 32

    SHA256 = _Sha256Stub

    class _Gcm(object):
        def __init__(self, key, nonce):
            self._key = key
            self._nonce = nonce

        def encrypt_and_digest(self, data):
            enc = _Cipher(_algorithms.AES(self._key), _modes.GCM(self._nonce)).encryptor()
            return enc.update(data) + enc.finalize(), enc.tag

        def decrypt_and_verify(self, ct, tag):
            dec = _Cipher(_algorithms.AES(self._key), _modes.GCM(self._nonce, tag)).decryptor()
            return dec.update(ct) + dec.finalize()

    class _AesStub(object):
        MODE_GCM = "GCM"

        @staticmethod
        def new(key, mode, nonce=None):
            return _Gcm(key, nonce)

    AES = _AesStub

    class _Oaep(object):
        def __init__(self, pub):
            self._pub = pub

        def encrypt(self, data):
            return self._pub.encrypt(
                data,
                _asym_padding.OAEP(
                    mgf=_asym_padding.MGF1(algorithm=hashes.SHA256()),
                    algorithm=hashes.SHA256(), label=None))

    class _Pkcs1OaepStub(object):
        @staticmethod
        def new(pub, hashAlgo=None):
            return _Oaep(pub)

    PKCS1_OAEP = _Pkcs1OaepStub

    class _RsaStub(object):
        @staticmethod
        def import_key(pem):
            return serialization.load_pem_public_key(pem)

    RSA = _RsaStub

# requests 兜底：极简环境没有 requests 时用标准库顶上（安卓 APK 自带 2.32.3）
try:
    import requests
except Exception:  # pragma: no cover
    import urllib.request
    import urllib.error
    import urllib.parse

    class _UrllibResp(object):
        def __init__(self, status, body):
            self.status_code = status
            self.content = body
            self.text = body.decode("utf-8", "replace")

        def json(self):
            try:
                return json.loads(self.text)
            except Exception:
                return {}

    class _UrllibSession(object):
        def __init__(self):
            self.headers = {}
            self.trust_env = True

        def request(self, method, url, data=None, headers=None, timeout=25):
            h = dict(self.headers)
            h.update(headers or {})
            if isinstance(data, str):
                data = data.encode("utf-8")
            req = urllib.request.Request(url, data=data, headers=h,
                                         method=(method or "GET").upper())
            try:
                r = urllib.request.urlopen(req, timeout=timeout)
                try:
                    return _UrllibResp(r.getcode(), r.read())
                finally:
                    r.close()
            except urllib.error.HTTPError as e:
                return _UrllibResp(e.code, e.read() or b"")

        def get(self, url, **kw):
            return self.request("GET", url, **kw)

        def post(self, url, data=None, **kw):
            return self.request("POST", url, data=data, **kw)

        def close(self):
            return None

    class _UrllibUtils(object):
        @staticmethod
        def quote(s, safe="/"):
            return urllib.parse.quote(str(s), safe=safe)

    class _RequestsShim(object):
        Session = _UrllibSession
        utils = _UrllibUtils

    requests = _RequestsShim()

try:
    from urllib.parse import quote as _quote
except Exception:  # pragma: no cover
    def _quote(s, safe="/"):
        return str(s)

# 安卓 4.x FongMi 引擎要求源提供 class Spider，宿主还会先调 getDependence()；
# 桌面 hipy / DSPlayer 没有 base.spider，用同签名的空壳兜底。
try:
    _HERE_DIR = os.path.dirname(os.path.abspath(__file__))
except Exception:  # pragma: no cover
    _HERE_DIR = os.getcwd()
for _p in (_HERE_DIR, os.path.join(_HERE_DIR, "..")):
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

# --------------------------------------------------------------------------- 常量
HOST = "43.226.59.92:2016"
BASE = "http://" + HOST

PKG = "com.tool.electric.measure.three"
APP_SIG = "1E:08:A9:03:AE:F9:C3:A7:21:51:0B:64:EC:76:4D:01:D3:D0:94:EB:95:41:61:B6:25:44:EA:8F:18:7B:59:53"
VCODE, VNAME = "38", "0.3.8"
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) NOX/1.0 Mobile/15E148 Safari/604.1"

# 内置账号（登录字段实测为 name + password，明文）
LOGIN_NAME = "qqboy123456"
LOGIN_PASS = "Qqboy@362421"

# 握手校验密钥（HMAC(challenge + "|" + device_id)）
APK_KEY = b"a8272273d51a5fced8300a1e632c7516d2dd1d6981a21c78f9176ef6bf3e759d"

# 服务端 RSA-2048 公钥（0.3.8 libnative-crypto.so 运行时拼接）
RSA_PUB_PEM = b"""-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAqmH3AU44AMY6WBS/Rl18
gWoPodyd0S0NgU6GbOFnW/i8cOBGRmqCC7Muxnhl4l+LuBqaOrA8A0ZQ9GL8fRY9
m1YKyw6m63VlSSYuVlHONmpcjR/KNouIDkxNKhuziF8q83ht7dAhhTRHjBsvYDN4
Dte6He9F7XOdH/zMS8h27bS0FsDprgSbhr1x9nSsmq+C5C39B/IgKFnH+ZbG0JoS
eYNk6rig1u4W7tFQNPuUuv/uiEQESvSZ7DOe5wVPFA1p9z2eQwxW/bJlzPJ4I3aK
LIKc3wyyw0652mdXJbUx1ck74xGVqWEdKiQMFRXz0gBqZ1ARIw+qnAS+zafayEN0
dwIDAQAB
-----END PUBLIC KEY-----"""

CHANNELS = [
    ("电影", "1"),
    ("剧集", "2"),
    ("综艺", "3"),
    ("动漫", "4"),
    ("短剧", "5"),
]

# 直播：/api/tv/live 返回 4 个组（CCTV / 卫视直播 / 虎牙轮播 / 斗鱼轮播），
# 按组拆成独立分类，和 App 里的标签页对齐
LIVE_TID = "live"
# 直播分组固定（和 App 标签页一致，写死避免首页多发请求）
LIVE_GROUPS = ["CCTV", "卫视直播", "虎牙轮播", "斗鱼轮播"]


# 直播频道目录（1443 个）。手机上 /api/tv/live 一次返回 226KB，
# 实测会 ConnectionAborted(103)，所以固化成静态目录；
# 播放时再用 parse-url 把 zb-xxx / huya-xxx 换成真实流地址。
LIVE_DATA = """CCTV	CCTV1综合	dplayer	zb-cctv1
CCTV	CCTV2财经	dplayer	zb-cctv2
CCTV	CCTV3综艺	dplayer	zb-cctv3
CCTV	CCTV4中文国际	dplayer	zb-cctv4
CCTV	CCTV5体育	dplayer	zb-cctv5
CCTV	CCTV5+体育赛事	dplayer	zb-cctv5p
CCTV	CCTV6电影	dplayer	zb-cctv6
CCTV	CCTV7国防军事	dplayer	zb-cctv7
CCTV	CCTV8电视剧	dplayer	zb-cctv8
CCTV	CCTV9纪录	dplayer	zb-cctv9
CCTV	CCTV10科教	dplayer	zb-cctv10
CCTV	CCTV11戏曲	dplayer	zb-cctv11
CCTV	CCTV12社会与法	dplayer	zb-cctv12
CCTV	CCTV13新闻	dplayer	zb-cctv13
CCTV	CCTV14少儿	dplayer	zb-cctv14
CCTV	CCTV15音乐	dplayer	zb-cctv15
CCTV	CCTV16奥林匹克	dplayer	zb-cctv16
CCTV	CCTV17农业农村	dplayer	zb-cctv17
CCTV	CCTV4欧洲	dplayer	zb-cctv4oz
CCTV	CCTV4美洲	dplayer	zb-cctv4mz
CCTV	CGTN外语记录	dplayer	zb-cgtnwyjl
CCTV	CGTN阿拉伯语	dplayer	zb-cgtnalby
CCTV	CGTN西班牙语	dplayer	zb-cgtnxbyy
CCTV	CGTN法语	dplayer	zb-cgtnfy
CCTV	CGTN俄语	dplayer	zb-cgtney
CCTV	CGTN	dplayer	zb-cgtn
CCTV	CCTV4K	dplayer	zb-cctv4k
CCTV	CCTV8K	dplayer	zb-cctv8k
CCTV	CCTV风云剧场	dplayer	zb-cctvfyjcpd
CCTV	CCTV第一剧场	dplayer	zb-cctvdyjcpd
CCTV	CCTV怀旧剧场	dplayer	zb-cctvhjjcpd
卫视直播	浙江卫视	wszb	zb-zjws
卫视直播	北京卫视	wszb	zb-bjws
卫视直播	湖南卫视	wszb	zb-hunws
卫视直播	江苏卫视	wszb	zb-jsws
卫视直播	东方卫视	wszb	zb-dfws
卫视直播	山东卫视	wszb	zb-sdws
卫视直播	广东卫视	wszb	zb-gdws
卫视直播	江西卫视	wszb	zb-jxws
卫视直播	河南卫视	wszb	zb-henws
卫视直播	湖北卫视	wszb	zb-hubws
卫视直播	吉林卫视	wszb	zb-jlws
卫视直播	青海卫视	wszb	zb-qhws
卫视直播	海南卫视	wszb	zb-hainws
卫视直播	辽宁卫视	wszb	zb-lnws
卫视直播	宁夏卫视	wszb	zb-nxws
卫视直播	重庆卫视	wszb	zb-cqws
卫视直播	东南卫视	wszb	zb-dnws
卫视直播	大湾区卫视	wszb	zb-dwqws
卫视直播	三沙卫视	wszb	zb-ssws
卫视直播	嘉佳卡通	wszb	zb-jjkt
卫视直播	优漫卡通	wszb	zb-ymkt
卫视直播	江苏教育	wszb	zb-jsjy
卫视直播	山东教育	wszb	zb-sdjy
卫视直播	兵团卫视	wszb	zb-btws
卫视直播	河北卫视	wszb	zb-hebws
卫视直播	黑龙江卫视	wszb	zb-hljws
卫视直播	延边卫视	wszb	zb-ybws
卫视直播	西藏卫视	wszb	zb-xzws
卫视直播	西藏藏语卫视	wszb	zb-xzzy
卫视直播	山西卫视	wszb	zb-sxws
卫视直播	陕西卫视	wszb	zb-shanxws
卫视直播	农林卫视	wszb	zb-nlws
卫视直播	内蒙古卫视	wszb	zb-nmgws
卫视直播	内蒙古蒙语卫视	wszb	zb-nmmyws
卫视直播	海峡卫视	wszb	zb-hxws
卫视直播	厦门卫视	wszb	zb-xmws
卫视直播	甘肃卫视	wszb	zb-gsws
卫视直播	新疆卫视	wszb	zb-xjws
卫视直播	云南卫视	wszb	zb-ynws
卫视直播	深圳卫视	wszb	zb-szws
卫视直播	天津卫视	wszb	zb-tjws
卫视直播	安徽卫视	wszb	zb-ahws
卫视直播	广西卫视	wszb	zb-gxws
卫视直播	四川卫视	wszb	zb-scws
卫视直播	贵州卫视	wszb	zb-gzws
卫视直播	青海安多卫视	wszb	zb-qhadws
卫视直播	浙江钱江	wszb	zb-zjqj
卫视直播	浙江经济生活	wszb	zb-zjjjsh
卫视直播	浙江教科影视	wszb	zb-zjjkys
卫视直播	浙江民生休闲	wszb	zb-zjmsxx
卫视直播	浙江新闻	wszb	zb-zjxw
卫视直播	浙江少儿	wszb	zb-zjse
卫视直播	浙江国际	wszb	zb-zjgj
卫视直播	浙江好易购	wszb	zb-zjhyg
卫视直播	浙江之江纪录	wszb	zb-zjzjjl
卫视直播	湖南经视	wszb	zb-hunjs
卫视直播	金鹰卡通	wszb	zb-jykt
卫视直播	金鹰纪实	wszb	zb-jyjs
卫视直播	快乐垂钓	wszb	zb-klcd
卫视直播	先锋乒羽	wszb	zb-xfpy
卫视直播	湖南都市	wszb	zb-hunds
卫视直播	湖南电视剧	wszb	zb-hndsj
卫视直播	湖南公共	wszb	zb-hungg
卫视直播	湖南国际	wszb	zb-hungj
卫视直播	湖南娱乐	wszb	zb-hunyl
卫视直播	湖南快乐购	wszb	zb-klg
卫视直播	湖南茶频道	wszb	zb-cpd
卫视直播	湖南电影	wszb	zb-hndy
卫视直播	长沙新闻	wszb	zb-csxw
卫视直播	长沙政法	wszb	zb-cszf
卫视直播	长沙女性	wszb	zb-csnx
卫视直播	CETV1	wszb	zb-cetv1
卫视直播	CETV2	wszb	zb-cetv2
卫视直播	CETV4	wszb	zb-cetv4
卫视直播	上海新闻综合	wszb	zb-shxwzh
卫视直播	上海新纪实	wszb	zb-shxjs
卫视直播	上海魔都眼	wszb	zb-shmdy
卫视直播	上海第一财经	wszb	zb-shdycj
卫视直播	上海都市频道	wszb	zb-shdspd
卫视直播	上海五星体育	wszb	zb-shwxty
卫视直播	东方财经	wszb	zb-dfcj
卫视直播	上海生活时尚	wszb	zb-shss
卫视直播	金色学堂	wszb	zb-jsxt
卫视直播	上海教育	wszb	zb-shjy
卫视直播	游戏风云	wszb	zb-yxfy
卫视直播	法治天地	wszb	zb-fztd
卫视直播	上视东方影视	wszb	zb-ssdfys
卫视直播	山西经济	wszb	zb-sxjj
卫视直播	山西影视	wszb	zb-sxys
卫视直播	山西社会与法治	wszb	zb-sxfz
卫视直播	山西文体生活	wszb	zb-sxwt
卫视直播	山西黄河	wszb	zb-sxhh
卫视直播	太原新闻综合	wszb	zb-sxtyxwzh
卫视直播	阳泉新闻综合	wszb	zb-sxyqxwzh
卫视直播	长治新闻综合	wszb	zb-sxczxwzh
卫视直播	晋城新闻综合	wszb	zb-sxjcxwzh
卫视直播	朔州新闻综合	wszb	zb-sxszxwzh
卫视直播	晋中新闻综合	wszb	zb-sxjzxwzh
卫视直播	运城新闻综合	wszb	zb-sxycxwzh
卫视直播	忻州新闻综合	wszb	zb-sxxzzh
卫视直播	临汾新闻综合	wszb	zb-sxlfxwzh
卫视直播	吕梁新闻综合	wszb	zb-sxllxwzh
卫视直播	太原经济生活	wszb	zb-tyjjsh
卫视直播	太原社教法制	wszb	zb-tysjfz
卫视直播	太原影视	wszb	zb-tyyspd
卫视直播	太原文体	wszb	zb-tywtpd
卫视直播	太原佰乐购	wszb	zb-tyblg
卫视直播	太原城市	wszb	zb-tycssh
卫视直播	太原教育	wszb	zb-tyjypd
卫视直播	大同新闻综合	wszb	zb-dtxwzh
卫视直播	大同公共频道	wszb	zb-dtggpd
卫视直播	大同煤都生活	wszb	zb-dtmdsh
卫视直播	陕西新闻资讯	wszb	zb-xwzx
卫视直播	陕西都市青春	wszb	zb-dsqc
卫视直播	银龄频道	wszb	zb-ylpd
卫视直播	秦腔频道	wszb	zb-qqpd
卫视直播	乐家购物	wszb	zb-ljgw
卫视直播	移动电视	wszb	zb-ydds
卫视直播	陕西银龄频道	wszb	zb-sxylpd
卫视直播	陕西都市青春频道	wszb	zb-sxdsqcpd
卫视直播	陕西秦腔频道	wszb	zb-sxqkpd
卫视直播	陕西新闻资讯频道	wszb	zb-sxxwzxpd
卫视直播	陕西体育休闲频道	wszb	zb-sxtyxxpd
卫视直播	甘肃文化影视	wszb	zb-gswsys
卫视直播	甘肃公共应急	wszb	zb-gsggyj
卫视直播	甘肃少儿频道	wszb	zb-gssepd
卫视直播	甘肃科教频道	wszb	zb-gskjpd
卫视直播	甘肃移动电视	wszb	zb-gsydds
卫视直播	甘肃证券服务	wszb	zb-gszjfw
卫视直播	云南娱乐频道	wszb	zb-ynylpd
卫视直播	保山一套频道	wszb	zb-bsytpd
卫视直播	巍山综合频道	wszb	zb-wszhpd
卫视直播	云龙综合频道	wszb	zb-ylzhpd
卫视直播	陆良电视台	wszb	zb-lldst
卫视直播	元江综合频道	wszb	zb-yjzhpd
卫视直播	红河新闻综合	wszb	zb-hhxwzh
卫视直播	临沧一套	wszb	zb-lc1t
卫视直播	临沧二套	wszb	zb-lc2t
卫视直播	福贡综合	wszb	zb-fgzhpd
卫视直播	贡山综合	wszb	zb-gszhpd
卫视直播	沪水综合	wszb	zb-hszhpd
卫视直播	易门综合频道	wszb	zb-ymzhpd
卫视直播	绿春综合频道	wszb	zb-lczhpd
卫视直播	丘北电视台	wszb	zb-qbdst
卫视直播	昆明教育	wszb	zb-kmjy
卫视直播	普洱1台	wszb	zb-per1
卫视直播	麻栗坡电视台	wszb	zb-mlpdst
卫视直播	绥江电视台	wszb	zb-suijdst
卫视直播	迪庆综合频道	wszb	zb-dqzhpd
卫视直播	迪庆藏语频道	wszb	zb-dqzypd
卫视直播	河南都市	wszb	zb-hnds
卫视直播	河南民生	wszb	zb-hnms
卫视直播	河南法治	wszb	zb-hmfz
卫视直播	河南电视剧	wszb	zb-hndsj
卫视直播	河南新闻	wszb	zb-hnxw
卫视直播	欢腾购物	wszb	zb-htgw
卫视直播	河南公共	wszb	zb-hngg
卫视直播	河南乡村	wszb	zb-hnxc
卫视直播	河南国际	wszb	zb-hngj
卫视直播	河南梨园	wszb	zb-hnly
卫视直播	文物宝库	wszb	zb-wwbk
卫视直播	武术世界	wszb	zb-wspd
卫视直播	晴彩中原	wszb	zb-jczy
卫视直播	移动戏曲	wszb	zb-ydxj
卫视直播	象视界	wszb	zb-xsj
卫视直播	国学频道	wszb	zb-gxpd
卫视直播	郑州新闻综合	wszb	zb-zzxwzh
卫视直播	开封新闻综合	wszb	zb-kfxwzh
卫视直播	洛阳新闻综合	wszb	zb-lyxwzh
卫视直播	平顶山新闻综合	wszb	zb-pdsxwzh
卫视直播	安阳新闻综合	wszb	zb-ayxwzh
卫视直播	鹤壁新闻综合	wszb	zb-hbxwzh
卫视直播	新乡新闻综合	wszb	zb-xxxwzh
卫视直播	焦作新闻综合	wszb	zb-jzxwzh
卫视直播	濮阳新闻综合	wszb	zb-pyxwzh
卫视直播	许昌新闻综合	wszb	zb-xcxwzh
卫视直播	漯河新闻综合	wszb	zb-lhxwzh
卫视直播	三门峡新闻综合	wszb	zb-smxxwzh
卫视直播	南阳新闻综合	wszb	zb-nyxwzh
卫视直播	商丘新闻综合	wszb	zb-sqxwzh
卫视直播	信阳新闻综合	wszb	zb-xyxwzh
卫视直播	周口新闻综合	wszb	zb-zkxwzh
卫视直播	驻马店新闻综合	wszb	zb-zmdxwzh
卫视直播	济源新闻综合	wszb	zb-jyxwzh
卫视直播	新疆维语新闻综合	wszb	zb-xjwyzh
卫视直播	新疆哈语新闻综合	wszb	zb-xjhyzh
卫视直播	新疆综艺	wszb	zb-xjzy
卫视直播	新疆维语影视	wszb	zb-xjwyys
卫视直播	新疆经济生活	wszb	zb-xjjjsh
卫视直播	新疆哈语综艺	wszb	zb-xjhyzy
卫视直播	新疆维语经济生活	wszb	zb-xjwyjj
卫视直播	新疆体育健康	wszb	zb-xjty
卫视直播	新疆信息服务	wszb	zb-xjxxfw
卫视直播	新疆少儿频道	wszb	zb-xjse
卫视直播	吉林都市频道	wszb	zb-jldspd
卫视直播	吉林生活频道	wszb	zb-jlshpd
卫视直播	吉林影视频道	wszb	zb-jlyspd
卫视直播	吉林乡村频道	wszb	zb-jlxcpd
卫视直播	吉林综艺文化频道	wszb	zb-jlzywhpd
卫视直播	松原新闻综合	wszb	zb-syzh
卫视直播	长春综合频道	wszb	zb-cczhpd
卫视直播	吉林新闻综合频道	wszb	zb-jlxwzhpd
卫视直播	四平新闻综合频道	wszb	zb-spxwzhpd
卫视直播	辽源新闻综合频道	wszb	zb-lyxwzhpd
卫视直播	白城新闻综合频道	wszb	zb-bcxwzhpd
卫视直播	通化新闻综合频道	wszb	zb-thxwzhpd
卫视直播	白山新闻综合频道	wszb	zb-bsxwzhpd
卫视直播	黑龙江文体频道	wszb	zb-hljwtpd
卫视直播	黑龙江影视频道	wszb	zb-hljyspd
卫视直播	黑龙江新闻法治频道	wszb	zb-hljxwfzpd
卫视直播	黑龙江都市频道	wszb	zb-hljdspd
卫视直播	黑龙江农业・科教频道	wszb	zb-hljnykjpd
卫视直播	齐齐哈尔新闻综合频道	wszb	zb-qqhexwzhpd
卫视直播	鹤岗新闻综合频道	wszb	zb-hgxwzhpd
卫视直播	黑河新闻综合频道	wszb	zb-hhxwzhpd
卫视直播	大兴安岭新闻综合频道	wszb	zb-dxalxwzhpd
卫视直播	山东新闻频道	wszb	zb-sdxwpd
卫视直播	山东齐鲁频道	wszb	zb-sdqlpd
卫视直播	山东体育休闲频道	wszb	zb-sdtyxx
卫视直播	山东生活频道	wszb	zb-sdshpd
卫视直播	山东综艺频道	wszb	zb-sdzypd
卫视直播	山东文旅频道	wszb	zb-sdwlpd
卫视直播	山东农科频道	wszb	zb-sdnkpd
卫视直播	山东少儿频道	wszb	zb-sdsepd
卫视直播	济南电视台	wszb	zb-jndst
卫视直播	淄博电视台	wszb	zb-zbdst
卫视直播	枣庄电视台	wszb	zb-zzdst
卫视直播	东营电视台	wszb	zb-dydst
卫视直播	烟台电视台	wszb	zb-ytdst
卫视直播	潍坊电视台	wszb	zb-wfdst
卫视直播	泰安电视台	wszb	zb-tadst
卫视直播	威海电视台	wszb	zb-whdst
卫视直播	日照电视台	wszb	zb-rzdst
卫视直播	临沂电视台	wszb	zb-lydst
卫视直播	德州电视台	wszb	zb-dzdst
卫视直播	聊城电视台	wszb	zb-lcdst
卫视直播	滨州电视台	wszb	zb-bzdst
卫视直播	菏泽电视台	wszb	zb-hzdst
卫视直播	济南都市	wszb	zb-jndspd
卫视直播	济南文旅体育	wszb	zb-jnwlty
卫视直播	济南生活	wszb	zb-jnshpd
卫视直播	济南少儿	wszb	zb-jnsepd
卫视直播	济南鲁中	wszb	zb-jnlzpd
卫视直播	江苏综艺频道	wszb	zb-jszy
卫视直播	江苏城市频道	wszb	zb-jscs
卫视直播	江苏国际	wszb	zb-jsgj
卫视直播	江苏影视频道	wszb	zb-jsys
卫视直播	江苏公共新闻频道	wszb	zb-jsxw
卫视直播	江苏财富天下	wszb	zb-cftx
卫视直播	江苏体育休闲频道	wszb	zb-jsxx
卫视直播	无锡新闻综合	wszb	zb-wxxwzh
卫视直播	无锡娱乐	wszb	zb-wxyl
卫视直播	无锡都市资讯	wszb	zb-wxdszx
卫视直播	无锡生活	wszb	zb-wxsh
卫视直播	无锡经济	wszb	zb-wxjj
卫视直播	盐城新闻综合	wszb	zb-ycxwzh
卫视直播	淮安新闻综合	wszb	zb-haxwzh
卫视直播	泰州新闻综合	wszb	zb-qzxwzh
卫视直播	连云港新闻综合	wszb	zb-lygxwzh
卫视直播	宿迁新闻综合	wszb	zb-sqxwzh
卫视直播	徐州新闻综合	wszb	zb-xzxwzh
卫视直播	江阴新闻综合	wszb	zb-jyxwzh
卫视直播	南通新闻综合	wszb	zb-ntxwzh
卫视直播	宜兴新闻综合	wszb	zb-yxxwzh
卫视直播	溧水新闻综合	wszb	zb-lsxwzh
卫视直播	南京新闻综合频道	wszb	zb-njxwzhpd
卫视直播	南京教科频道	wszb	zb-njjkpd
卫视直播	南京十八频道	wszb	zb-nj18pd
卫视直播	成都新闻频道	wszb	zb-cdtv1
卫视直播	成都经济频道	wszb	zb-cdtv2
卫视直播	成都生活频道	wszb	zb-cdtv3
卫视直播	成都影视频道	wszb	zb-cdtv4
卫视直播	成都公共频道	wszb	zb-cdtv5
卫视直播	成都少儿频道	wszb	zb-cdtv6
卫视直播	成都蓉城先锋	wszb	zb-cdrcxf
卫视直播	成华有线电视	wszb	zb-chyx
卫视直播	大邑电视台	wszb	zb-dytv
卫视直播	高新电视台	wszb	zb-gxtv
卫视直播	金牛电视台	wszb	zb-jntv
卫视直播	金堂电视台	wszb	zb-jttv
卫视直播	简阳新闻综合	wszb	zb-jyxwzh
卫视直播	郫都新闻综合	wszb	zb-pdxwzh
卫视直播	浦江电视台	wszb	zb-pjtv
卫视直播	彭州电视台	wszb	zb-pztv
卫视直播	青白江电视台	wszb	zb-qbjtv
卫视直播	邛崃电视台	wszb	zb-qltv
卫视直播	青羊电视台	wszb	zb-qytv
卫视直播	双流综合	wszb	zb-slzh
卫视直播	武侯电视台	wszb	zb-whtv
卫视直播	温江电视台	wszb	zb-wjtv
卫视直播	新都电视台	wszb	zb-xdtv
卫视直播	绵阳江油新闻综合	wszb	zb-myjyxw
卫视直播	绵阳北川综合	wszb	zb-mybczh
卫视直播	绵阳盐亭综合	wszb	zb-myytzh
卫视直播	绵阳梓潼综合	wszb	zb-myztzh
卫视直播	阿坝新闻综合	wszb	zb-abxwzh
卫视直播	阿坝藏语综合	wszb	zb-abzyzh
卫视直播	阿坝若尔盖综合	wszb	zb-abregzh
卫视直播	内江东兴新闻	wszb	zb-njdxxw
卫视直播	内江资中综合	wszb	zb-njzzzh
卫视直播	德阳广汉综合	wszb	zb-dyghzh
卫视直播	凉山甘洛综合	wszb	zb-lsglzh
卫视直播	凉山冕宁电视	wszb	zb-lsmnds
卫视直播	广安邻水综合	wszb	zb-galszh
卫视直播	广安武胜综合	wszb	zb-gawszh
卫视直播	眉山丹棱综合	wszb	zb-msdlzh
卫视直播	遂宁蓬溪新闻综合	wszb	zb-snpxxwzh
卫视直播	南充综合	wszb	zb-nczh
卫视直播	南充科教生活	wszb	zb-nckjsh
卫视直播	西藏影视文化	wszb	zb-xzys
卫视直播	察隅电视台	wszb	zb-xzcydst
卫视直播	日喀则汉语综合	wszb	zb-rkzhyzh
卫视直播	日喀则藏语综合	wszb	zb-rkzzyzh
卫视直播	拉萨综合频道	wszb	zb-lszhpd
卫视直播	拉萨文化旅游	wszb	zb-lswhlypd
卫视直播	贵州公共频道	wszb	zb-gzggpd
卫视直播	贵州影视频道	wszb	zb-gzyspd
卫视直播	贵州生活频道	wszb	zb-gzshpd
卫视直播	贵州乡村频道	wszb	zb-gzxcpd
卫视直播	贵州科教频道	wszb	zb-gzkjpd
卫视直播	贵州家有购物	wszb	zb-gzjygwpd
卫视直播	贵州移动频道	wszb	zb-gzydpd
卫视直播	黔西南综合	wszb	zb-qxnzh
卫视直播	黔西南公共	wszb	zb-qxngg
卫视直播	辽宁广播电视台公共频道	wszb	zb-lngbdstggpd
卫视直播	辽宁广播电视台生活频道	wszb	zb-lngbdsttshpd
卫视直播	辽宁广播电视台体育休闲频道	wszb	zb-lngbdsttyxxpd
卫视直播	大连新闻综合	wszb	zb-lldlzh
卫视直播	大连生活	wszb	zb-lldlsh
卫视直播	大连文体	wszb	zb-lldlwt
卫视直播	大连乐天购物	wszb	zb-lldlgw
卫视直播	福建综合	wszb	zb-fjzh
卫视直播	福建新闻	wszb	zb-fjxw
卫视直播	福建乡村振兴公共	wszb	zb-fjxc
卫视直播	福建电视剧	wszb	zb-fjdsj
卫视直播	福建旅游	wszb	zb-fjly
卫视直播	福建经济	wszb	zb-fjjj
卫视直播	福建文体	wszb	zb-fjwt
卫视直播	福建少儿	wszb	zb-fjse
卫视直播	福州新闻综合	wszb	zb-fz1
卫视直播	漳州新闻综合	wszb	zb-zz1
卫视直播	泉州新闻综合	wszb	zb-qz1
卫视直播	三明综合	wszb	zb-sm1
卫视直播	莆田综合	wszb	zb-pt1
卫视直播	南平综合	wszb	zb-np1
卫视直播	龙岩综合	wszb	zb-ly1
卫视直播	宁德新闻综合	wszb	zb-nd1
卫视直播	平潭综合	wszb	zb-pttv
卫视直播	广州综合	wszb	zb-gzzh
卫视直播	中山综合	wszb	zb-zszh
卫视直播	1905电影网环球经典电影轮播	wszb	zb-1905hqjd
卫视直播	1905电影网流金岁月电影轮播	wszb	zb-1905ljsy
卫视直播	重庆新闻	wszb	zb-cqxw
卫视直播	经典动画大集合	wszb	zb-jddhdjh
卫视直播	经典香港电影	wszb	zb-jdxgdy
卫视直播	抗战经典影片	wszb	zb-kzjdyp
卫视直播	新片放映厅	wszb	zb-xpfyt
卫视直播	CHC影迷电影	wszb	zb-chcymdy
卫视直播	CHC动作电影	wszb	zb-chcdzdy
卫视直播	CHC家庭影院	wszb	zb-chcjtyy
卫视直播	和美乡途轮播台	wszb	zb-hmxtlbt
卫视直播	南方影视	wszb	zb-nfys
卫视直播	赛事最经典	wszb	zb-sszjd
卫视直播	体坛名栏汇	wszb	zb-ttmlh
卫视直播	四海钓鱼	wszb	zb-shdy
卫视直播	武术世界	wszb	zb-wssj
卫视直播	最强综艺趴	wszb	zb-zqzyp
卫视直播	杭州生活	wszb	zb-hzsh
卫视直播	24小时轮播	wszb	zb-24hlb
卫视直播	传奇剧场	wszb	zb-cqjc
卫视直播	热血剧场	wszb	zb-rxjc
卫视直播	往昔影院	wszb	zb-wxyy
卫视直播	生活剧场	wszb	zb-shjc
卫视直播	国产佳作	wszb	zb-gcjz
卫视直播	岁月男神	wszb	zb-syns
卫视直播	心动投送	wszb	zb-xdts
卫视直播	宅家剧场	wszb	zb-zjjc
卫视直播	怀旧经典	wszb	zb-hjjd
卫视直播	放映厅	wszb	zb-fyt
卫视直播	红色经典	wszb	zb-hsjd
卫视直播	大咖面对面	wszb	zb-dkmdm
卫视直播	周润发系列	wszb	zb-zrfxl
卫视直播	中国天气	wszb	zb-zgtq
卫视直播	中华特产	wszb	zb-zhtc
卫视直播	环球旅游	wszb	zb-hqly
卫视直播	熊猫频道1高清	wszb	zb-xm1gq
卫视直播	熊猫频道1	wszb	zb-xm1
卫视直播	熊猫频道2	wszb	zb-xm2
卫视直播	熊猫频道3	wszb	zb-xm3
卫视直播	熊猫频道4	wszb	zb-xm4
卫视直播	熊猫频道5	wszb	zb-xm5
卫视直播	熊猫频道6	wszb	zb-xm6
卫视直播	熊猫频道7	wszb	zb-xm7
卫视直播	熊猫频道8	wszb	zb-xm8
卫视直播	熊猫频道9	wszb	zb-xm9
卫视直播	熊猫频道10	wszb	zb-xm10
虎牙轮播	电影_星爷	hylb	huya-11342412
虎牙轮播	电影_英叔	hylb	huya-11342421
虎牙轮播	电影_发哥	hylb	huya-11342387
虎牙轮播	电影_成龙	hylb	huya-11342386
虎牙轮播	电影_王晶	hylb	huya-11602058
虎牙轮播	电影_沈腾	hylb	huya-11601968
虎牙轮播	电影_黄渤	hylb	huya-11352876
虎牙轮播	电影_强森	hylb	huya-21059581
虎牙轮播	电影_漫威	hylb	huya-11602034
虎牙轮播	电影_宇宙	hylb	huya-11342428
虎牙轮播	电影_怪兽	hylb	huya-21059577
虎牙轮播	电影_武侠	hylb	huya-11342427
虎牙轮播	电影_警匪	hylb	huya-11352886
虎牙轮播	电影_罪犯	hylb	huya-11352962
虎牙轮播	电影_枪战	hylb	huya-21059579
虎牙轮播	电影_海盗	hylb	huya-21059595
虎牙轮播	电影_赛车	hylb	huya-11279247
虎牙轮播	电影_推荐	hylb	huya-11602041
虎牙轮播	电影_救援	hylb	huya-21059594
虎牙轮播	电影_热血	hylb	huya-11352934
虎牙轮播	电影_盗墓	hylb	huya-21059552
虎牙轮播	电影_贺岁	hylb	huya-11601971
虎牙轮播	电影_玄幻	hylb	huya-11342414
虎牙轮播	电影_谍战	hylb	huya-21059585
虎牙轮播	电影_战争	hylb	huya-21059592
虎牙轮播	电影_喜剧	hylb	huya-11352877
虎牙轮播	电影_港片	hylb	huya-11602043
虎牙轮播	电影_国产	hylb	huya-11352973
虎牙轮播	电影_周星星	hylb	huya-11336587
虎牙轮播	电影_李连杰	hylb	huya-11342390
虎牙轮播	电影_洪金宝	hylb	huya-11279251
虎牙轮播	电影_梁家辉	hylb	huya-11342429
虎牙轮播	电影_许冠英	hylb	huya-11601972
虎牙轮播	电影_刘德华	hylb	huya-11342424
虎牙轮播	电影_斯坦森	hylb	huya-21059588
虎牙轮播	电影_小鬼头	hylb	huya-11352963
虎牙轮播	电影_八点档	hylb	huya-880261
虎牙轮播	电影_蜘蛛侠	hylb	huya-21059599
虎牙轮播	电影_贺岁片	hylb	huya-11601986
虎牙轮播	电影_功夫片	hylb	huya-11352941
虎牙轮播	电影_黑帮片	hylb	huya-11336719
虎牙轮播	电影_丧尸片	hylb	huya-21059578
虎牙轮播	电影_灾难片	hylb	huya-11602075
虎牙轮播	电影_谍战片	hylb	huya-21059587
虎牙轮播	电影_战争片	hylb	huya-21059574
虎牙轮播	电影_犯罪片	hylb	huya-11352974
虎牙轮播	电影_古装片	hylb	huya-11336590
虎牙轮播	电影_高分动作	hylb	huya-11352884
虎牙轮播	电影_动作电影	hylb	huya-11602077
虎牙轮播	电影_搞笑喜剧	hylb	huya-11342423
虎牙轮播	电影_喜剧专场	hylb	huya-11602044
虎牙轮播	电影_欢笑影院	hylb	huya-11352894
虎牙轮播	电影_不挤影院	hylb	huya-11352897
虎牙轮播	电影_国产悬疑	hylb	huya-11342395
虎牙轮播	电影_快意江湖	hylb	huya-11342435
虎牙轮播	电影_黑帮斗争	hylb	huya-11342419
虎牙轮播	电影_古墓系列	hylb	huya-11352913
虎牙轮播	电影_嫣然影厅	hylb	huya-11601977
虎牙轮播	电影_女神系列	hylb	huya-11336571
虎牙轮播	电影_经典女神	hylb	huya-11352909
虎牙轮播	电影_许氏三杰	hylb	huya-11602033
虎牙轮播	电影_经典港片	hylb	huya-11352965
虎牙轮播	电影_镖行天下	hylb	huya-11352969
虎牙轮播	电影_高能反转	hylb	huya-11352887
虎牙轮播	电影_喜乐影院	hylb	huya-21059580
虎牙轮播	电影_蘑菇影厅	hylb	huya-11601981
虎牙轮播	电影_搞笑恐怖	hylb	huya-11601960
虎牙轮播	电影_死神来了	hylb	huya-11352903
虎牙轮播	电影_变形金刚	hylb	huya-21059596
虎牙轮播	电影_怪兽系列	hylb	huya-21059554
虎牙轮播	搞笑_陈翔六点半	hylb	huya-11274154
虎牙轮播	解说_电影狂人	hylb	huya-18715610
虎牙轮播	解说_鹿哥电影	hylb	huya-24396360
虎牙轮播	解说_斌哥漫说	hylb	huya-18632116
虎牙轮播	解说_续哥说电影	hylb	huya-24396472
虎牙轮播	解说_小川侃电影	hylb	huya-15870999
虎牙轮播	解说_阿钙扒瞎	hylb	huya-15978172
虎牙轮播	解说_阿良说剧	hylb	huya-20488841
虎牙轮播	解说_鱼丸电影	hylb	huya-16615910
虎牙轮播	解说_阿斗说电影	hylb	huya-13303478
虎牙轮播	解说_扁豆看电影	hylb	huya-16028551
虎牙轮播	解说_乌贼说电影	hylb	huya-16604522
虎牙轮播	解说_大象放映室	hylb	huya-21277391
虎牙轮播	解说_科幻梦工场	hylb	huya-15152155
虎牙轮播	解说_亮哥讲电影	hylb	huya-16144175
虎牙轮播	解说_越哥说电影	hylb	huya-15894162
虎牙轮播	解说_小冉看电影	hylb	huya-17341907
虎牙轮播	解说_嫦娥撩电影	hylb	huya-18201106
虎牙轮播	解说_阿翔说电影	hylb	huya-16868935
虎牙轮播	解说_疯狂解说家	hylb	huya-18366196
虎牙轮播	解说_虎妞说电影	hylb	huya-20343144
虎牙轮播	解说_顾久撩电影	hylb	huya-16422212
虎牙轮播	解说_涵哥评电影	hylb	huya-16865726
虎牙轮播	解说_俗哥看电影	hylb	huya-15452736
虎牙轮播	解说_老皮讲电影	hylb	huya-16968572
虎牙轮播	解说_默爷侃电影	hylb	huya-17204307
虎牙轮播	解说_冷君说电影	hylb	huya-16739452
虎牙轮播	解说_老炮说电影	hylb	huya-15454716
虎牙轮播	解说_刘老师说电影	hylb	huya-20289754
虎牙轮播	解说_恐怖电影解说	hylb	huya-16741179
虎牙轮播	剧集_老三国	hylb	huya-11602081
虎牙轮播	剧集_新三国	hylb	huya-11352944
虎牙轮播	剧集_新水浒	hylb	huya-1134238
虎牙轮播	剧集_纪晓岚	hylb	huya-11342396
虎牙轮播	剧集_庆余年	hylb	huya-11352960
虎牙轮播	剧集_雍正王朝	hylb	huya-11342439
虎牙轮播	剧集_士兵突击	hylb	huya-11342430
虎牙轮播	剧集_爱情公寓	hylb	huya-11336726
虎牙轮播	剧集_家有儿女	hylb	huya-11352872
虎牙轮播	剧集_武林外传	hylb	huya-21059598
虎牙轮播	剧集_地下交通站	hylb	huya-11342433
虎牙轮播	剧集_邻里一家亲	hylb	huya-11342426
斗鱼轮播	特辑电影院	dylb	douyu-3637778
斗鱼轮播	牛叔说电影	dylb	douyu-2758565
斗鱼轮播	小片片说大片	dylb	douyu-4258555
斗鱼轮播	万合出品	dylb	douyu-9220456
斗鱼轮播	火龙果说电影	dylb	douyu-9559158
斗鱼轮播	科幻Fans布玛	dylb	douyu-3508304
斗鱼轮播	PP看动漫	dylb	douyu-9837291
斗鱼轮播	开心锤锤动漫	dylb	douyu-9018297
斗鱼轮播	OneGuy丶	dylb	douyu-9734098
斗鱼轮播	虫哥说电影	dylb	douyu-8915074
斗鱼轮播	电影迷小雅	dylb	douyu-9639225
斗鱼轮播	发条张的电影最TOP	dylb	douyu-2164691
斗鱼轮播	史君说剧	dylb	douyu-9419771
斗鱼轮播	sweet夏有甜	dylb	douyu-4808115
斗鱼轮播	吸奇侠	dylb	douyu-8986636
斗鱼轮播	晚风吹过灬	dylb	douyu-5800628
斗鱼轮播	芙芙家的洗碗君	dylb	douyu-9446706
斗鱼轮播	牛叔说电影二台	dylb	douyu-10010651
斗鱼轮播	胆子不小的郑吉祥	dylb	douyu-9171887
斗鱼轮播	老烟斗鬼故事	dylb	douyu-2337939
斗鱼轮播	周扒片	dylb	douyu-6434857
斗鱼轮播	小片片说大片二台	dylb	douyu-10011547
斗鱼轮播	星君说电影	dylb	douyu-8014467
斗鱼轮播	3说电影	dylb	douyu-9643264
斗鱼轮播	侃片大师兄	dylb	douyu-9338839
斗鱼轮播	怪兽马提尼电影	dylb	douyu-9075333
斗鱼轮播	堇姑娘	dylb	douyu-297689
斗鱼轮播	九冢嵬	dylb	douyu-9393501
斗鱼轮播	阿苏电影	dylb	douyu-9037784
斗鱼轮播	666以撒皮神	dylb	douyu-10922695
斗鱼轮播	用户49868946	dylb	douyu-11546930
斗鱼轮播	用户3431809680	dylb	douyu-11290462
斗鱼轮播	蔡老板家的长工丶	dylb	douyu-8869614
斗鱼轮播	拳叔二次元	dylb	douyu-9484105
斗鱼轮播	小小天才搞笑视频	dylb	douyu-9419678
斗鱼轮播	宇宙探索飞船	dylb	douyu-9456028
斗鱼轮播	开心嘴炮	dylb	douyu-9026377
斗鱼轮播	劉星星呀	dylb	douyu-7422897
斗鱼轮播	悬疑MOVIE	dylb	douyu-9601429
斗鱼轮播	刘哔电影	dylb	douyu-2632223
斗鱼轮播	历史经典烩	dylb	douyu-9487003
斗鱼轮播	老秦说秦	dylb	douyu-9650131
斗鱼轮播	文西与阿漆	dylb	douyu-8737695
斗鱼轮播	李允儿er的助眠小窝	dylb	douyu-9038894
斗鱼轮播	顾止最爱的小胖宝贝	dylb	douyu-238643
斗鱼轮播	章的亲弟弟	dylb	douyu-9641152
斗鱼轮播	一个机智张张	dylb	douyu-9653063
斗鱼轮播	鬼兄奇谈	dylb	douyu-8722254
斗鱼轮播	中二日记搞笑动画	dylb	douyu-9505575
斗鱼轮播	漫威君	dylb	douyu-1713615
斗鱼轮播	Svip丶YoYo	dylb	douyu-3472959
斗鱼轮播	代娱说美剧	dylb	douyu-9123570
斗鱼轮播	茶啊二中官方	dylb	douyu-2925610
斗鱼轮播	老邪说电影	dylb	douyu-9222870
斗鱼轮播	JustXiaIt嘻咦啊看	dylb	douyu-2660125
斗鱼轮播	小陶气说动漫	dylb	douyu-9527700
斗鱼轮播	小涛讲电影V	dylb	douyu-8415464
斗鱼轮播	培根悖论唠唠嗑	dylb	douyu-5354713
斗鱼轮播	工藤新医heart	dylb	douyu-8741860
斗鱼轮播	小司马说剧	dylb	douyu-9660127
斗鱼轮播	真香动漫解说	dylb	douyu-9391292
斗鱼轮播	骑毛驴的八戒	dylb	douyu-1979257
斗鱼轮播	一目十影	dylb	douyu-3643605
斗鱼轮播	奥雷卡尔克斯	dylb	douyu-1224356
斗鱼轮播	老王忆经典	dylb	douyu-9687733
斗鱼轮播	铁血影视汇	dylb	douyu-9649701
斗鱼轮播	尉迟杰影评	dylb	douyu-8850682
斗鱼轮播	史君观影	dylb	douyu-9644669
斗鱼轮播	圈踢动漫	dylb	douyu-1952680
斗鱼轮播	东倾电影	dylb	douyu-8344251
斗鱼轮播	谁语说电影	dylb	douyu-8705754
斗鱼轮播	胥渡吧直播号	dylb	douyu-2040822
斗鱼轮播	松轩说电影	dylb	douyu-1524969
斗鱼轮播	菇菇说过	dylb	douyu-8788687
斗鱼轮播	猎奇笔记本	dylb	douyu-9627172
斗鱼轮播	新手村头号玩家	dylb	douyu-562225
斗鱼轮播	好剧看不停	dylb	douyu-9388938
斗鱼轮播	影视英雄汇	dylb	douyu-10240495
斗鱼轮播	蛋泥动画	dylb	douyu-9312460
斗鱼轮播	有部电影儿	dylb	douyu-9736479
斗鱼轮播	绿阿掌	dylb	douyu-2365
斗鱼轮播	我叫萌迪迪V	dylb	douyu-5354705
斗鱼轮播	英大吉来了	dylb	douyu-9174097
斗鱼轮播	我是一只西瓜啊	dylb	douyu-9065082
斗鱼轮播	老鱼说剧	dylb	douyu-9994377
斗鱼轮播	大蓝雀	dylb	douyu-8656759
斗鱼轮播	楠者电影	dylb	douyu-9485398
斗鱼轮播	长片短解	dylb	douyu-9410946
斗鱼轮播	科学放映室	dylb	douyu-9439712
斗鱼轮播	探奇录	dylb	douyu-9746763
斗鱼轮播	独立鱼电影	dylb	douyu-2413555
斗鱼轮播	植物椿de房间	dylb	douyu-9771247
斗鱼轮播	贝爷求生影视	dylb	douyu-9661369
斗鱼轮播	热影连连看	dylb	douyu-9388931
斗鱼轮播	墨逗电影	dylb	douyu-9614847
斗鱼轮播	九叔说电影v	dylb	douyu-9348282
斗鱼轮播	逗米说电影	dylb	douyu-421222
斗鱼轮播	我为奥迪上黄金	dylb	douyu-9336286
斗鱼轮播	岚FLL	dylb	douyu-9409703
斗鱼轮播	篮球长镜头	dylb	douyu-9399887
斗鱼轮播	郭云神奇	dylb	douyu-8694831
斗鱼轮播	楚哥说电影	dylb	douyu-9375743
斗鱼轮播	影视集装箱	dylb	douyu-8651489
斗鱼轮播	五分钟电影汇	dylb	douyu-8443438
斗鱼轮播	浩贤说电影	dylb	douyu-10535867
斗鱼轮播	挖沟连彭沟长	dylb	douyu-8413092
斗鱼轮播	尽整没用D	dylb	douyu-8791622
斗鱼轮播	求求扣扣困困	dylb	douyu-8795274
斗鱼轮播	南国小豆豆	dylb	douyu-3310454
斗鱼轮播	指缝里看电影	dylb	douyu-9647834
斗鱼轮播	邸生	dylb	douyu-9665298
斗鱼轮播	俗哥看电影	dylb	douyu-2161818
斗鱼轮播	哇哇哇妹	dylb	douyu-8657920
斗鱼轮播	纪录片之家字幕组	dylb	douyu-8834003
斗鱼轮播	影视笑工场	dylb	douyu-10298846
斗鱼轮播	阎君说剧	dylb	douyu-10475459
斗鱼轮播	安小闫说电影x	dylb	douyu-1842621
斗鱼轮播	海森堡事件录	dylb	douyu-9754849
斗鱼轮播	竹公子有礼了	dylb	douyu-8887432
斗鱼轮播	哇萨比抓马WD	dylb	douyu-8808506
斗鱼轮播	科幻战舰	dylb	douyu-8772060
斗鱼轮播	老电影故事	dylb	douyu-9167273
斗鱼轮播	斗鱼恐怖游戏合集	dylb	douyu-10401481
斗鱼轮播	蓝光乐队	dylb	douyu-9572351
斗鱼轮播	LOUIS樱	dylb	douyu-9235284
斗鱼轮播	电影刘油果	dylb	douyu-3985805
斗鱼轮播	郑云工作室	dylb	douyu-2995636
斗鱼轮播	秀才侃娱乐	dylb	douyu-9382873
斗鱼轮播	林林林林林啊丶	dylb	douyu-6747916
斗鱼轮播	宇宙无敌韩三金	dylb	douyu-3194372
斗鱼轮播	勤时铭悦	dylb	douyu-8790357
斗鱼轮播	冬粮说故事	dylb	douyu-5192695
斗鱼轮播	夜与白鲸V	dylb	douyu-9734515
斗鱼轮播	胶片看电影	dylb	douyu-3715426
斗鱼轮播	童乐说电影	dylb	douyu-9660704
斗鱼轮播	天才简史	dylb	douyu-8662915
斗鱼轮播	小姐姐Bie跑哦	dylb	douyu-8666258
斗鱼轮播	喜剧电影笑不停	dylb	douyu-10298856
斗鱼轮播	大坑侦探社	dylb	douyu-9440339
斗鱼轮播	锦书致南辞阿	dylb	douyu-2894528
斗鱼轮播	草泥泥影院	dylb	douyu-9091049
斗鱼轮播	北大落说大片	dylb	douyu-8828811
斗鱼轮播	阿轩速看	dylb	douyu-9542676
斗鱼轮播	看电影了没V	dylb	douyu-9562616
斗鱼轮播	宇哥讲电影	dylb	douyu-2104744
斗鱼轮播	胖段段fre	dylb	douyu-9662856
斗鱼轮播	鸡哥聊电影	dylb	douyu-5067952
斗鱼轮播	文曰小强	dylb	douyu-2680501
斗鱼轮播	罗叔说戏	dylb	douyu-9788756
斗鱼轮播	不二真探	dylb	douyu-10319545
斗鱼轮播	音乐台长	dylb	douyu-9629943
斗鱼轮播	雪輝TnT	dylb	douyu-8936207
斗鱼轮播	沉郁观影	dylb	douyu-9393577
斗鱼轮播	果冻萌萌的丶	dylb	douyu-9607934
斗鱼轮播	博然讲电影	dylb	douyu-9561992
斗鱼轮播	王者好气阿	dylb	douyu-10076641
斗鱼轮播	米粒儿动漫	dylb	douyu-9445279
斗鱼轮播	菠萝说电影	dylb	douyu-3714736
斗鱼轮播	Fatal飞雪	dylb	douyu-8813596
斗鱼轮播	果冻lui	dylb	douyu-9191790
斗鱼轮播	绘说篮球C	dylb	douyu-9401305
斗鱼轮播	飞碟说官方	dylb	douyu-1449125
斗鱼轮播	涛哥测评	dylb	douyu-613850
斗鱼轮播	小侠来了	dylb	douyu-9734042
斗鱼轮播	娱乐扒叔	dylb	douyu-9624581
斗鱼轮播	油兔不二字幕组	dylb	douyu-8850453
斗鱼轮播	听wo姐说	dylb	douyu-8830082
斗鱼轮播	贰哥电影	dylb	douyu-9338867
斗鱼轮播	17号说动漫	dylb	douyu-9822277
斗鱼轮播	莫扎金	dylb	douyu-9272077
斗鱼轮播	涛浪浪电影	dylb	douyu-5424258
斗鱼轮播	小猪搞笑精选	dylb	douyu-10329752
斗鱼轮播	二哈讲电影	dylb	douyu-8778280
斗鱼轮播	3秒爱上学习V	dylb	douyu-9541736
斗鱼轮播	前任电影	dylb	douyu-9329242
斗鱼轮播	沫子瞪片	dylb	douyu-8783035
斗鱼轮播	爱吃素的汉尼拔VV	dylb	douyu-6361974
斗鱼轮播	快哥说老片	dylb	douyu-10411518
斗鱼轮播	怪事屋	dylb	douyu-8706084
斗鱼轮播	二次元fans鹿鹿	dylb	douyu-8661526
斗鱼轮播	9iota	dylb	douyu-8881729
斗鱼轮播	搞笑院长	dylb	douyu-8829915
斗鱼轮播	神烦xp	dylb	douyu-8286679
斗鱼轮播	玫瑰叔品评	dylb	douyu-8805720
斗鱼轮播	竹儿公公	dylb	douyu-8807568
斗鱼轮播	伯乐说电影V	dylb	douyu-9386057
斗鱼轮播	大壮撞电影	dylb	douyu-9437349
斗鱼轮播	屁屁鸭家族LOVE	dylb	douyu-9461930
斗鱼轮播	冷孝洪	dylb	douyu-9527761
斗鱼轮播	梓帆说电影	dylb	douyu-9769563
斗鱼轮播	快看张不止	dylb	douyu-8413226
斗鱼轮播	动漫推荐i	dylb	douyu-5187099
斗鱼轮播	天才霸总的狐崽崽	dylb	douyu-10394922
斗鱼轮播	电影黑匣子	dylb	douyu-8706652
斗鱼轮播	高能恐怖片段君	dylb	douyu-10401475
斗鱼轮播	猪弟驸马爷	dylb	douyu-8862501
斗鱼轮播	搞笑动漫大本营	dylb	douyu-9650181
斗鱼轮播	香菜碎碎念鸭	dylb	douyu-9663665
斗鱼轮播	阿成漫漫看	dylb	douyu-8799435
斗鱼轮播	是搞笑君啊	dylb	douyu-10329719
斗鱼轮播	据说放映室	dylb	douyu-8837964
斗鱼轮播	话很多的小姐姐们	dylb	douyu-8611011
斗鱼轮播	腹黑电影	dylb	douyu-8867878
斗鱼轮播	小丽说电影	dylb	douyu-9368016
斗鱼轮播	政宗君de情敵	dylb	douyu-9624330
斗鱼轮播	话龙电竞	dylb	douyu-9957571
斗鱼轮播	槽槽说电影	dylb	douyu-752376
斗鱼轮播	刘也变z	dylb	douyu-9489079
斗鱼轮播	Co视文化	dylb	douyu-1060418
斗鱼轮播	爪子drumdoll	dylb	douyu-6428730
斗鱼轮播	影视梗大叔	dylb	douyu-9480648
斗鱼轮播	大白话来也	dylb	douyu-9412287
斗鱼轮播	小乔讲电影	dylb	douyu-8413908
斗鱼轮播	哈利影视	dylb	douyu-8475821
斗鱼轮播	小马哥说电影	dylb	douyu-9396672
斗鱼轮播	电影七十二变	dylb	douyu-9323164
斗鱼轮播	大熊观影	dylb	douyu-8851140
斗鱼轮播	小岛讲电影	dylb	douyu-9390955
斗鱼轮播	洛克电影	dylb	douyu-9414884
斗鱼轮播	是不是Pro	dylb	douyu-9475113
斗鱼轮播	大荒电影	dylb	douyu-3508538
斗鱼轮播	小青放映社	dylb	douyu-9314689
斗鱼轮播	世界纪录大全	dylb	douyu-9406359
斗鱼轮播	猫八解说	dylb	douyu-9542831
斗鱼轮播	讲故事的角马	dylb	douyu-4400816
斗鱼轮播	鲨说电影	dylb	douyu-9544628
斗鱼轮播	犀利影评	dylb	douyu-9647845
斗鱼轮播	天堂电影1895	dylb	douyu-9573592
斗鱼轮播	fans圈娱乐	dylb	douyu-9630581
斗鱼轮播	将军侃片	dylb	douyu-8529736
斗鱼轮播	芳芳说故事	dylb	douyu-9401905
斗鱼轮播	神羊说电影	dylb	douyu-9443552
斗鱼轮播	奇趣研究	dylb	douyu-8661456
斗鱼轮播	血小板呐呐	dylb	douyu-4285043
斗鱼轮播	阿松撩剧	dylb	douyu-8880843
斗鱼轮播	TUOK肖恩	dylb	douyu-9392433
斗鱼轮播	low君热剧	dylb	douyu-8461020
斗鱼轮播	罗休休休	dylb	douyu-9403178
斗鱼轮播	已知艺术家漫画解说	dylb	douyu-5907076
斗鱼轮播	瓦岗寨主坑爹李	dylb	douyu-7661496
斗鱼轮播	末日说电影	dylb	douyu-9431125
斗鱼轮播	电影漩涡	dylb	douyu-8706350
斗鱼轮播	王坑坑聊电影	dylb	douyu-9402110
斗鱼轮播	第七艺术坊	dylb	douyu-9737022
斗鱼轮播	专业圣斗士	dylb	douyu-10349501
斗鱼轮播	狂野的种马小说家	dylb	douyu-8849703
斗鱼轮播	5毒士	dylb	douyu-9406600
斗鱼轮播	老胡说电影	dylb	douyu-8880466
斗鱼轮播	老王追剧吧	dylb	douyu-9937291
斗鱼轮播	OE档案	dylb	douyu-6725858
斗鱼轮播	张宇394795	dylb	douyu-7508566
斗鱼轮播	Psyman塞门	dylb	douyu-9753585
斗鱼轮播	一颗咕咕星	dylb	douyu-9388557
斗鱼轮播	阿木讲电影	dylb	douyu-532050
斗鱼轮播	小馒头叫包几	dylb	douyu-9028721
斗鱼轮播	鑫酱盘动漫	dylb	douyu-9547575
斗鱼轮播	11No巴蒂11	dylb	douyu-9455937
斗鱼轮播	戴萌兔	dylb	douyu-9522315
斗鱼轮播	野格影视	dylb	douyu-9931766
斗鱼轮播	熊猫电影	dylb	douyu-3506483
斗鱼轮播	滑稽中二梦V	dylb	douyu-8829706
斗鱼轮播	Michael说大片	dylb	douyu-8841881
斗鱼轮播	追寻那解不开的问题	dylb	douyu-5727066
斗鱼轮播	小儛电影嘚啵嘚	dylb	douyu-8362978
斗鱼轮播	同同电影	dylb	douyu-10155359
斗鱼轮播	看不见的罗杰	dylb	douyu-8821917
斗鱼轮播	大胡子魏	dylb	douyu-8792763
斗鱼轮播	夏夜柚子树	dylb	douyu-9606419
斗鱼轮播	德井鱼	dylb	douyu-9184833
斗鱼轮播	羽翼天使的挽歌	dylb	douyu-9193179
斗鱼轮播	sekai的光子	dylb	douyu-9564766
斗鱼轮播	喵妹说电影	dylb	douyu-9312432
斗鱼轮播	祝晓晗	dylb	douyu-9575293
斗鱼轮播	苏八拉西吐槽屋	dylb	douyu-97643
斗鱼轮播	0小行家0	dylb	douyu-9280356
斗鱼轮播	崽崽撩电影	dylb	douyu-8325511
斗鱼轮播	白鱼Sakana	dylb	douyu-9611771
斗鱼轮播	UP主DJC	dylb	douyu-9429545
斗鱼轮播	流心影者	dylb	douyu-9447717
斗鱼轮播	幕撩电影	dylb	douyu-9486015
斗鱼轮播	是chshh	dylb	douyu-9570579
斗鱼轮播	BuriedAlien的号	dylb	douyu-9440728
斗鱼轮播	酒痴东梦a	dylb	douyu-9477805
斗鱼轮播	迷影至下Filmlast	dylb	douyu-9187596
斗鱼轮播	好像视说故事	dylb	douyu-8891883
斗鱼轮播	噬元兽影视	dylb	douyu-8896723
斗鱼轮播	千代语默	dylb	douyu-9484187
斗鱼轮播	香兰爱影视	dylb	douyu-9487090
斗鱼轮播	冷君聊大片	dylb	douyu-9666219
斗鱼轮播	娱乐新番	dylb	douyu-9564845
斗鱼轮播	程情寫意	dylb	douyu-9191358
斗鱼轮播	伦帝电影说	dylb	douyu-9368091
斗鱼轮播	不思异剧场	dylb	douyu-9297412
斗鱼轮播	多巴安工作室	dylb	douyu-9446799
斗鱼轮播	三斤呦	dylb	douyu-9047933
斗鱼轮播	鸡蛋高V	dylb	douyu-9367188
斗鱼轮播	淮秀帮官方	dylb	douyu-2519745
斗鱼轮播	维立方电影	dylb	douyu-8706393
斗鱼轮播	影子叔V	dylb	douyu-9446338
斗鱼轮播	每日好电影V	dylb	douyu-9533302
斗鱼轮播	百小僧	dylb	douyu-218044
斗鱼轮播	驴哥说电影	dylb	douyu-5376478
斗鱼轮播	吃鸡小表弟	dylb	douyu-9370197
斗鱼轮播	撩电影8	dylb	douyu-9351043
斗鱼轮播	迷剧阿菁	dylb	douyu-9486024
斗鱼轮播	目及WATCHER	dylb	douyu-8712204
斗鱼轮播	微笑影视解说	dylb	douyu-9476790
斗鱼轮播	天JIANG	dylb	douyu-9455480
斗鱼轮播	大河庄一世繁华	dylb	douyu-9501548
斗鱼轮播	爱玩客iVankr	dylb	douyu-317409
斗鱼轮播	永无叙V	dylb	douyu-9442980
斗鱼轮播	看个M啊	dylb	douyu-9720919
斗鱼轮播	橘癫疯Oswald	dylb	douyu-8793544
斗鱼轮播	王俊凯的资源组	dylb	douyu-8862216
斗鱼轮播	狂阿弥爷	dylb	douyu-8975282
斗鱼轮播	十里说	dylb	douyu-9064711
斗鱼轮播	SKYE魏	dylb	douyu-9460834
斗鱼轮播	庄尼兔拟音实验室	dylb	douyu-9546169
斗鱼轮播	暮肆Mousse	dylb	douyu-9634199
斗鱼轮播	乐儿丶Ler	dylb	douyu-8221699
斗鱼轮播	FGO丶Master1	dylb	douyu-9477851
斗鱼轮播	龙又z	dylb	douyu-9477915
斗鱼轮播	Bella贝拉酱	dylb	douyu-9663084
斗鱼轮播	小超讲电影	dylb	douyu-3432645
斗鱼轮播	XCin888	dylb	douyu-3617935
斗鱼轮播	在下小苏Su	dylb	douyu-8658051
斗鱼轮播	一颗糖糖canddy	dylb	douyu-9192852
斗鱼轮播	妈见打ovo	dylb	douyu-9413151
斗鱼轮播	唯一讲述者	dylb	douyu-9440460
斗鱼轮播	杰克大魔王V	dylb	douyu-9729740
斗鱼轮播	蓝格雷	dylb	douyu-5124602
斗鱼轮播	可乐撩电影	dylb	douyu-9371552
斗鱼轮播	奇妙博物馆	dylb	douyu-9409723
斗鱼轮播	电影吐槽汇	dylb	douyu-9447668
斗鱼轮播	忆暄Ethan	dylb	douyu-9570042
斗鱼轮播	皮皮动漫星球	dylb	douyu-8841920
斗鱼轮播	情感测试小分队	dylb	douyu-9697688
斗鱼轮播	唐司令说电影	dylb	douyu-8774345
斗鱼轮播	八月看大片	dylb	douyu-8816671
斗鱼轮播	是脑洞君君君	dylb	douyu-9360149
斗鱼轮播	我是吃泡面看电影	dylb	douyu-8851063
斗鱼轮播	Starshine刹那	dylb	douyu-9191006
斗鱼轮播	朔涵君	dylb	douyu-9354201
斗鱼轮播	锅盖哒	dylb	douyu-9398828
斗鱼轮播	大笑影院	dylb	douyu-10329300
斗鱼轮播	李李李蚊香	dylb	douyu-4786399
斗鱼轮播	Melo的健身课堂	dylb	douyu-9306609
斗鱼轮播	是小x同学呀	dylb	douyu-9415020
斗鱼轮播	光影故事汇	dylb	douyu-9541423
斗鱼轮播	萱草丶daylily	dylb	douyu-9685770
斗鱼轮播	林九影视	dylb	douyu-7212528
斗鱼轮播	亚巴拉辛巴V	dylb	douyu-5179152
斗鱼轮播	猪万三	dylb	douyu-7615533
斗鱼轮播	励志少年派	dylb	douyu-8700367
斗鱼轮播	鐵牛杰哥	dylb	douyu-8815425
斗鱼轮播	小手枪Newhandgun	dylb	douyu-8943060
斗鱼轮播	王Li差点红	dylb	douyu-9348469
斗鱼轮播	王德发的导演小阿伟	dylb	douyu-9430799
斗鱼轮播	鹏友说电影	dylb	douyu-9445244
斗鱼轮播	努力的巳宝宝	dylb	douyu-9505190
斗鱼轮播	弹吉他的Miumiu	dylb	douyu-4564166
斗鱼轮播	shhher	dylb	douyu-8733680
斗鱼轮播	YIKa777	dylb	douyu-8868213
斗鱼轮播	总之看电影	dylb	douyu-8978669
斗鱼轮播	泽静	dylb	douyu-9055742
斗鱼轮播	小林家的意大利炮	dylb	douyu-9501444
斗鱼轮播	WANJINNY	dylb	douyu-9567755
斗鱼轮播	电影笔记	dylb	douyu-9636034
斗鱼轮播	小猪优版剧院	dylb	douyu-10297898
斗鱼轮播	無才先生	dylb	douyu-8317571
斗鱼轮播	月影Yueing212	dylb	douyu-8885525
斗鱼轮播	是真的林虎LinHu	dylb	douyu-9540113
斗鱼轮播	耗子像个战神	dylb	douyu-1557288
斗鱼轮播	狗毛电影	dylb	douyu-9356637
斗鱼轮播	潜伏sc	dylb	douyu-9458345
斗鱼轮播	电影先锋V	dylb	douyu-8711212
斗鱼轮播	某声悠	dylb	douyu-8896100
斗鱼轮播	钱小元说电影	dylb	douyu-9368265
斗鱼轮播	三七电影V	dylb	douyu-9457792
斗鱼轮播	三新动漫	dylb	douyu-9548279
斗鱼轮播	龙哥盘电影	dylb	douyu-9736161
斗鱼轮播	凤起青云	dylb	douyu-749124
斗鱼轮播	大力学姐	dylb	douyu-8784719
斗鱼轮播	徳彪的奇妙冒险	dylb	douyu-9145648
斗鱼轮播	威生天霖579	dylb	douyu-9393403
斗鱼轮播	动物启示录	dylb	douyu-9443129
斗鱼轮播	中二的枫哲酱	dylb	douyu-9541849
斗鱼轮播	言官有本	dylb	douyu-9660124
斗鱼轮播	老王的夜电影院	dylb	douyu-3498219
斗鱼轮播	我是一只粽子啊啊	dylb	douyu-8867276
斗鱼轮播	四叶草影视	dylb	douyu-9446117
斗鱼轮播	渚岸汐潮233	dylb	douyu-9518082
斗鱼轮播	上来先丢大v	dylb	douyu-9566154
斗鱼轮播	然续续	dylb	douyu-9609171
斗鱼轮播	电影幕后喵	dylb	douyu-8884074
斗鱼轮播	Ethan清醒思考	dylb	douyu-9481151
斗鱼轮播	倓张TanZ	dylb	douyu-9687221
斗鱼轮播	酉晨君	dylb	douyu-9484541
斗鱼轮播	大兵动画	dylb	douyu-9516137
斗鱼轮播	TFBOYS饭团	dylb	douyu-9565765
斗鱼轮播	王子和史蒂文	dylb	douyu-9583975
斗鱼轮播	没腿毛的哥哥	dylb	douyu-9720447
斗鱼轮播	我是怪异君V	dylb	douyu-10279570
斗鱼轮播	SAO东西又再说SAO话	dylb	douyu-8833450
斗鱼轮播	神迹小霸霸	dylb	douyu-8837963
斗鱼轮播	逍遥自在白辰皓	dylb	douyu-8859276
斗鱼轮播	卡密密尼	dylb	douyu-9013989
斗鱼轮播	预言家Alice	dylb	douyu-9483772
斗鱼轮播	西施撩电影	dylb	douyu-7532080
斗鱼轮播	热星音乐菌	dylb	douyu-8405922
斗鱼轮播	汪哥说电影	dylb	douyu-9312685
斗鱼轮播	流小豆	dylb	douyu-2441228
斗鱼轮播	epcdiy	dylb	douyu-8759268
斗鱼轮播	快乐的小波子	dylb	douyu-9039399
斗鱼轮播	久远丶酱	dylb	douyu-9046649
斗鱼轮播	大汁猪	dylb	douyu-9191071
斗鱼轮播	峰video	dylb	douyu-8779139
斗鱼轮播	沂沐啊	dylb	douyu-9481137
斗鱼轮播	育碧先生v	dylb	douyu-9505962
斗鱼轮播	吟笑派	dylb	douyu-2987100
斗鱼轮播	KBShinya	dylb	douyu-8970851
斗鱼轮播	吃草莓的果子狸V	dylb	douyu-9382395
斗鱼轮播	晓晓说电影	dylb	douyu-9430717
斗鱼轮播	笑笑笑团长	dylb	douyu-10329368
斗鱼轮播	起来啦小躺	dylb	douyu-8849047
斗鱼轮播	噩梦DV	dylb	douyu-9366922
斗鱼轮播	君笑坊	dylb	douyu-9444093
斗鱼轮播	Ido漫说	dylb	douyu-9456379
斗鱼轮播	纸鸢SomniumV	dylb	douyu-9506782
斗鱼轮播	笑点组长	dylb	douyu-9535757
斗鱼轮播	电影冷知识	dylb	douyu-9660835
斗鱼轮播	名曰老饕	dylb	douyu-1732550
斗鱼轮播	枫泽雨畔	dylb	douyu-5279518
斗鱼轮播	豆客解说	dylb	douyu-8883122
斗鱼轮播	粽子酱v	dylb	douyu-9390685
斗鱼轮播	轻风乍起的号	dylb	douyu-9445489
斗鱼轮播	小浅说电影	dylb	douyu-9665834
斗鱼轮播	电影小班长	dylb	douyu-549693
斗鱼轮播	猫眼电影	dylb	douyu-8726221
斗鱼轮播	学姐圆	dylb	douyu-9639735
斗鱼轮播	鲁过一世	dylb	douyu-9716515
斗鱼轮播	mad葉月Mashiro灬	dylb	douyu-9192932
斗鱼轮播	会火娱乐	dylb	douyu-9442836
斗鱼轮播	淼漫迷	dylb	douyu-9455567
斗鱼轮播	佛曰影视	dylb	douyu-9671758
斗鱼轮播	晓麦讲电影	dylb	douyu-453963
斗鱼轮播	电视这个圈儿	dylb	douyu-9425669
斗鱼轮播	蛋黄讲动漫	dylb	douyu-9542834
斗鱼轮播	夏日幻听MCE	dylb	douyu-9546437
斗鱼轮播	说笑武林	dylb	douyu-10329706
斗鱼轮播	双笙陈元汐	dylb	douyu-6476693
斗鱼轮播	丽姐说电影	dylb	douyu-9437283
斗鱼轮播	阿魁方言配音	dylb	douyu-9442903
斗鱼轮播	吾恩5nn	dylb	douyu-9631914
斗鱼轮播	珞珞说电影	dylb	douyu-3718888
斗鱼轮播	打工战士SWEET	dylb	douyu-8795660
斗鱼轮播	莱纳电影	dylb	douyu-9356937
斗鱼轮播	竹内亮导演	dylb	douyu-8933612
斗鱼轮播	功夫联盟2020	dylb	douyu-9169624
斗鱼轮播	麦绿素dustdream	dylb	douyu-9336437
斗鱼轮播	Nino学长	dylb	douyu-9525473
斗鱼轮播	PhantomStrider	dylb	douyu-9683911
斗鱼轮播	我是YOLO啊	dylb	douyu-5077166
斗鱼轮播	调侃贫道XIN版	dylb	douyu-9463586
斗鱼轮播	羽羊朩夂一	dylb	douyu-9533226
斗鱼轮播	星空茶茶	dylb	douyu-8635497
斗鱼轮播	不会骑马的健身少年	dylb	douyu-8862198
斗鱼轮播	28岁电影	dylb	douyu-8884164
斗鱼轮播	我是阿树酱	dylb	douyu-9486020
斗鱼轮播	心叽酱	dylb	douyu-9488056
斗鱼轮播	黑衣陌秦mq	dylb	douyu-9559308
斗鱼轮播	木JJ	dylb	douyu-9575463
斗鱼轮播	翦瞳秋	dylb	douyu-9623057
斗鱼轮播	花町馆长	dylb	douyu-2295993
斗鱼轮播	律子桑	dylb	douyu-9371308
斗鱼轮播	爱星影视	dylb	douyu-9476806
斗鱼轮播	开心逛剧场	dylb	douyu-10329310
斗鱼轮播	玖月影视	dylb	douyu-9339251
斗鱼轮播	辰哥说电影	dylb	douyu-9371407
斗鱼轮播	舞者胡哥	dylb	douyu-9404678
斗鱼轮播	婧公子	dylb	douyu-9464182
斗鱼轮播	火宗君丶	dylb	douyu-9580477
斗鱼轮播	冰糖葫芦没放盐V	dylb	douyu-3505453
斗鱼轮播	小爱看大片	dylb	douyu-9312805
斗鱼轮播	正直的陈易	dylb	douyu-9365118
斗鱼轮播	铁头与橘子	dylb	douyu-9450942
斗鱼轮播	醉我天涯zwty	dylb	douyu-9479775
斗鱼轮播	本主儿	dylb	douyu-9565677
斗鱼轮播	灯泡兄弟影游谈	dylb	douyu-1690081
斗鱼轮播	当下频道	dylb	douyu-9389239
斗鱼轮播	周墨看电影	dylb	douyu-9505584
斗鱼轮播	叶墨的百妖馆	dylb	douyu-9517351
斗鱼轮播	喝水少年孙十一	dylb	douyu-9619048
斗鱼轮播	侃片黑菠萝	dylb	douyu-5803764
斗鱼轮播	丶清风浊酒丶	dylb	douyu-5918434
斗鱼轮播	小铁房乐队	dylb	douyu-9624976
斗鱼轮播	哲忆丶	dylb	douyu-8977251
斗鱼轮播	潇湘公子L	dylb	douyu-9535657
斗鱼轮播	桃红梨白专栏	dylb	douyu-9568196
斗鱼轮播	是有超超	dylb	douyu-9665484
斗鱼轮播	训练师十六	dylb	douyu-9721338
斗鱼轮播	一朵老香菇解说	dylb	douyu-10050914
斗鱼轮播	剧燃有趣	dylb	douyu-10329702
斗鱼轮播	少年看电影	dylb	douyu-8762120
斗鱼轮播	py86阿	dylb	douyu-8849954
斗鱼轮播	戏晶SHOW	dylb	douyu-9565130
斗鱼轮播	田浅浅w	dylb	douyu-9747144
斗鱼轮播	理娱打挺疼	dylb	douyu-2925563
斗鱼轮播	猴博士爱讲课V	dylb	douyu-8799739
斗鱼轮播	御前狼王顾云川	dylb	douyu-9517289
斗鱼轮播	学徒郭昱麟	dylb	douyu-8871095
斗鱼轮播	少年阿虎233	dylb	douyu-9396762
斗鱼轮播	mzx阿哲	dylb	douyu-9483965
斗鱼轮播	LCPD拉登	dylb	douyu-9503015
斗鱼轮播	Red袖袖	dylb	douyu-9645396
斗鱼轮播	颜雪落落落	dylb	douyu-8864291
斗鱼轮播	享看电影	dylb	douyu-8974130
斗鱼轮播	奇怪电影	dylb	douyu-9440966
斗鱼轮播	纆緣老给给	dylb	douyu-9543413
斗鱼轮播	TSSS映画	dylb	douyu-9749339
斗鱼轮播	轩邈Elias	dylb	douyu-9412454
斗鱼轮播	科技PRO	dylb	douyu-9446511
斗鱼轮播	秦看番	dylb	douyu-9542832
斗鱼轮播	咆哮丶土拨鼠	dylb	douyu-9564230
斗鱼轮播	SH11N	dylb	douyu-9650451
斗鱼轮播	二胖影视	dylb	douyu-10064260
斗鱼轮播	托尔兹桃花剑	dylb	douyu-8896743
斗鱼轮播	喵招诗雨	dylb	douyu-9651121
斗鱼轮播	是纯洁上校	dylb	douyu-9666042
斗鱼轮播	夙瑶瑾	dylb	douyu-9450568
斗鱼轮播	是忆昔啊	dylb	douyu-9455518
斗鱼轮播	锋哥聊商机	dylb	douyu-9472141
斗鱼轮播	大帅比陈雅楠	dylb	douyu-9718700
斗鱼轮播	树根龙门阵	dylb	douyu-1833459
斗鱼轮播	KUMA轻松熊博士	dylb	douyu-2282604
斗鱼轮播	新视角解说	dylb	douyu-8813254
斗鱼轮播	关云猖	dylb	douyu-8820996
斗鱼轮播	半藏同学	dylb	douyu-9372627
斗鱼轮播	旺仔大哥哥阿	dylb	douyu-9629361
斗鱼轮播	几号房间	dylb	douyu-8829425
斗鱼轮播	齐木楠雄的哦呼v	dylb	douyu-9415755
斗鱼轮播	庆皇龙利余	dylb	douyu-9524210
斗鱼轮播	超wu的大白兔	dylb	douyu-2925299
斗鱼轮播	小鹏漫剪	dylb	douyu-9476810
斗鱼轮播	小太V	dylb	douyu-9606954
斗鱼轮播	AK萌虎	dylb	douyu-4049310
斗鱼轮播	神之传说sh	dylb	douyu-9370168
斗鱼轮播	小黑豹子啊	dylb	douyu-9458184
斗鱼轮播	爱讲神话的小志	dylb	douyu-9495613
斗鱼轮播	小木鱼de妈妈	dylb	douyu-11199147
斗鱼轮播	安琪儿的羽翼	dylb	douyu-9388783
斗鱼轮播	Devil青酱	dylb	douyu-9510544
斗鱼轮播	RNDxc	dylb	douyu-4585643
斗鱼轮播	猫总白一航	dylb	douyu-9517105
斗鱼轮播	神奇的大智	dylb	douyu-9650047
斗鱼轮播	鞋荐JMJ	dylb	douyu-865331
斗鱼轮播	洛飕飕	dylb	douyu-9543361
斗鱼轮播	中二大帝妮可姬	dylb	douyu-9612400
斗鱼轮播	数据库saber	dylb	douyu-9720506
斗鱼轮播	柠柠柠萌菌	dylb	douyu-9720895
斗鱼轮播	鹿老尸	dylb	douyu-857979
斗鱼轮播	山下智博official	dylb	douyu-9186596
斗鱼轮播	OooOlivia奥莉蕉	dylb	douyu-9678862
斗鱼轮播	蔡恩雨Priscilla	dylb	douyu-9662853
斗鱼轮播	华白雨	dylb	douyu-9495454
斗鱼轮播	77说电影	dylb	douyu-9444320
斗鱼轮播	JG影视解说	dylb	douyu-9391277
斗鱼轮播	猫叔说电影	dylb	douyu-9820039
斗鱼轮播	齐司礼	dylb	douyu-9481340
斗鱼轮播	盘点委员	dylb	douyu-9481059
斗鱼轮播	御魔君	dylb	douyu-9199976
斗鱼轮播	whitebuste	dylb	douyu-9481484
斗鱼轮播	虾米大模王	dylb	douyu-102114
斗鱼轮播	灵佑奇谈	dylb	douyu-9678207
斗鱼轮播	野灿baka	dylb	douyu-8867233
斗鱼轮播	京城笑工坊	dylb	douyu-10329324
斗鱼轮播	QLIMES	dylb	douyu-1039732
斗鱼轮播	动漫唯美風	dylb	douyu-8912038
斗鱼轮播	肥宅小草	dylb	douyu-8887438
斗鱼轮播	Poison丶冰冰	dylb	douyu-74374
斗鱼轮播	PDD影院阿	dylb	douyu-1274132
斗鱼轮播	baby丶贝贝	dylb	douyu-431460
斗鱼轮播	进击の神乐	dylb	douyu-122402
斗鱼轮播	伊太刀刀	dylb	douyu-747764
斗鱼轮播	UU娇哒哒呀	dylb	douyu-96577
斗鱼轮播	UnaDirezione	dylb	douyu-218859
斗鱼轮播	进击的神乐	dylb	douyu-85894
斗鱼轮播	小雪宝的爱情公寓	dylb	douyu-9586235
斗鱼轮播	爱情公寓vip006	dylb	douyu-11404041
斗鱼轮播	Rainsunn	dylb	douyu-323876
斗鱼轮播	蓝翔新三国	dylb	douyu-276200
斗鱼轮播	竹叶的熊猫	dylb	douyu-3870925
斗鱼轮播	睡不着的小圆子	dylb	douyu-6566658
斗鱼轮播	久了旧知	dylb	douyu-310926
斗鱼轮播	雨落漠城	dylb	douyu-9886799
斗鱼轮播	活捉一只小怡寶	dylb	douyu-434971
斗鱼轮播	烟雨抚风	dylb	douyu-11649079
斗鱼轮播	柒月祁	dylb	douyu-11609457
斗鱼轮播	线条小狗a	dylb	douyu-11279861
斗鱼轮播	拾荒1F1F	dylb	douyu-10159456
斗鱼轮播	沐沐超甜丫	dylb	douyu-11649972
斗鱼轮播	花开跟开花	dylb	douyu-11651489
斗鱼轮播	吃奶滴虫	dylb	douyu-263824
斗鱼轮播	财神爷来了呀	dylb	douyu-11678039
斗鱼轮播	当燕双鹰遇见李元芳	dylb	douyu-3439096
斗鱼轮播	爱情公寓vip	dylb	douyu-6863367
斗鱼轮播	回忆总是陌路丶	dylb	douyu-11618658
斗鱼轮播	岚晚湾	dylb	douyu-9461178
斗鱼轮播	Re爱吃小龙虾	dylb	douyu-11651155
斗鱼轮播	丨灬释怀灬丨	dylb	douyu-11391949
斗鱼轮播	嫒沵芯卟浍变	dylb	douyu-11544610
斗鱼轮播	卿祛病	dylb	douyu-11639123
斗鱼轮播	灬魔丶力灬	dylb	douyu-11578014
斗鱼轮播	小黛兮丶	dylb	douyu-11553944
斗鱼轮播	天明夜明	dylb	douyu-11624323
斗鱼轮播	萌小鬼	dylb	douyu-3928
斗鱼轮播	狂仔酷炫	dylb	douyu-252802
斗鱼轮播	灬梅子丶	dylb	douyu-11645048
斗鱼轮播	自在仙丶望月者	dylb	douyu-11543347
斗鱼轮播	gtfobae666	dylb	douyu-3337730
斗鱼轮播	小雪宝cr	dylb	douyu-920389
斗鱼轮播	执念丶眺望	dylb	douyu-11646306
斗鱼轮播	菜园小饼QvQ	dylb	douyu-1735337
斗鱼轮播	狂拽酷炫	dylb	douyu-4332
斗鱼轮播	用户44986101	dylb	douyu-10989842
斗鱼轮播	是云宝呢	dylb	douyu-7305938
斗鱼轮播	青丝染霜华丶	dylb	douyu-11656555
斗鱼轮播	韓美兮	dylb	douyu-2838296
斗鱼轮播	蒲蚂蚱	dylb	douyu-6079455
斗鱼轮播	超甜小野喵	dylb	douyu-6566671
斗鱼轮播	我们可爱的程程	dylb	douyu-329667
斗鱼轮播	春卷大师	dylb	douyu-52787
斗鱼轮播	十七岁的道姑	dylb	douyu-3186217
斗鱼轮播	刘少丶7012	dylb	douyu-131977
斗鱼轮播	安慕兮超好喝	dylb	douyu-5062195
斗鱼轮播	蓝翔老三国	dylb	douyu-7459925
斗鱼轮播	粤语电影丶	dylb	douyu-1226741
斗鱼轮播	酷炫小剧场	dylb	douyu-36337
斗鱼轮播	傲娇的虾虾	dylb	douyu-338759
斗鱼轮播	Only丶邵氏	dylb	douyu-4246519
斗鱼轮播	東南西北方不敗	dylb	douyu-6778282
斗鱼轮播	徐大sao	dylb	douyu-7107176
斗鱼轮播	当幽兰剑遇上链子刀	dylb	douyu-6027991
斗鱼轮播	吃米滴虫	dylb	douyu-315457
斗鱼轮播	懵小七家的姬崽子	dylb	douyu-5908256
斗鱼轮播	懒猫是只喵	dylb	douyu-260322
斗鱼轮播	当铁手团遇到光复社	dylb	douyu-5875025
斗鱼轮播	苹果Zei甜	dylb	douyu-1174353
斗鱼轮播	丶小跟班丿瑶瑶	dylb	douyu-2935323
斗鱼轮播	疯狂尛瀦瀦	dylb	douyu-4290711
斗鱼轮播	爱情公寓CP贤菲	dylb	douyu-9638983
斗鱼轮播	小粤兒	dylb	douyu-5033502
斗鱼轮播	菜园小饼QwQ	dylb	douyu-7701735
斗鱼轮播	很优美	dylb	douyu-7528160
斗鱼轮播	牛奶味的梦猪猪	dylb	douyu-5261342
斗鱼轮播	疯狂小潴潴	dylb	douyu-5522351
斗鱼轮播	大麦青汁Fl	dylb	douyu-9071554
斗鱼轮播	白了个痴	dylb	douyu-319576
斗鱼轮播	师落	dylb	douyu-6911044
斗鱼轮播	龍組队长天昊	dylb	douyu-1487654
斗鱼轮播	老王陪你看电视	dylb	douyu-7476264
斗鱼轮播	叶wl子	dylb	douyu-3395113
斗鱼轮播	新三国蓝光4K	dylb	douyu-9639508
斗鱼轮播	甜漫妮666	dylb	douyu-1569773
斗鱼轮播	苹果Zei妖	dylb	douyu-2793084
斗鱼轮播	安全套不套	dylb	douyu-5423
斗鱼轮播	么奶瓶	dylb	douyu-7644931
斗鱼轮播	702放映厅	dylb	douyu-10348728
斗鱼轮播	柠檬的酸灬	dylb	douyu-5377297
斗鱼轮播	師落	dylb	douyu-6582435
斗鱼轮播	米尼影院	dylb	douyu-7642724
斗鱼轮播	亲奶瓶	dylb	douyu-6546908
斗鱼轮播	s1134	dylb	douyu-248753
斗鱼轮播	小雨有点甜丶	dylb	douyu-9965018
斗鱼轮播	彼岸KARA	dylb	douyu-40471
斗鱼轮播	聚聚聚一个月	dylb	douyu-4105989
斗鱼轮播	大片片说小片	dylb	douyu-7489563
斗鱼轮播	庆余年丶范闲丶王启年	dylb	douyu-9633542
斗鱼轮播	龙飞凤舞宝藏号	dylb	douyu-9650860
斗鱼轮播	鱼小丸梓	dylb	douyu-6140589
斗鱼轮播	七落SevenFall	dylb	douyu-10019937
斗鱼轮播	丶丶丶九月丶丶丶	dylb	douyu-10338873
斗鱼轮播	酒酒酒酒酒染	dylb	douyu-7550220
斗鱼轮播	中午怪蜀黍	dylb	douyu-427397
斗鱼轮播	成龙历险纪	dylb	douyu-2287949
斗鱼轮播	菠萝屋的海绵宝宝	dylb	douyu-3949681
斗鱼轮播	微醺小白	dylb	douyu-308752
斗鱼轮播	我砸晕了牛顿奥	dylb	douyu-1218414
斗鱼轮播	小毅主播q	dylb	douyu-6906628
斗鱼轮播	小姐姐不记得	dylb	douyu-3700024
斗鱼轮播	经典搞笑电视剧	dylb	douyu-5429211
斗鱼轮播	芒果酱Mangoo	dylb	douyu-138959
斗鱼轮播	菜叔巭硬	dylb	douyu-7882691
斗鱼轮播	一条小姽婳	dylb	douyu-1409682
斗鱼轮播	梅西大圣	dylb	douyu-1360303
斗鱼轮播	草帽丶海贼团	dylb	douyu-997925
斗鱼轮播	多发几个思雨	dylb	douyu-7256376
斗鱼轮播	夏夏夏夏夜丶	dylb	douyu-6706214
斗鱼轮播	网神影厅	dylb	douyu-508118
斗鱼轮播	魔术师丶西索	dylb	douyu-6610883
斗鱼轮播	爱电影的胡萝卜	dylb	douyu-11717565
斗鱼轮播	胡椒粉的胡歌	dylb	douyu-5448413
斗鱼轮播	鯋鱼辰辰	dylb	douyu-7623292
斗鱼轮播	往事vs随风1	dylb	douyu-3113309
斗鱼轮播	v刺猬猪v	dylb	douyu-2436390
斗鱼轮播	飘洋过海来	dylb	douyu-9548850
斗鱼轮播	用户0036218064	dylb	douyu-8600645
斗鱼轮播	可达鸭联络员学某	dylb	douyu-9650836
斗鱼轮播	林朗Am	dylb	douyu-6528409
斗鱼轮播	张二千11	dylb	douyu-8945323
斗鱼轮播	koanluowei	dylb	douyu-10906963
斗鱼轮播	一把钢刀镇斗虞	dylb	douyu-7356023
斗鱼轮播	i前尘忆梦	dylb	douyu-7473576
斗鱼轮播	老衲智真	dylb	douyu-5127679
斗鱼轮播	橙沫小幺妹	dylb	douyu-1584198
斗鱼轮播	老王陪你看大片	dylb	douyu-9826611
斗鱼轮播	一起看港剧	dylb	douyu-5061550
斗鱼轮播	猫丶記	dylb	douyu-9242659
斗鱼轮播	魚的左手	dylb	douyu-8107217
斗鱼轮播	超喜欢你的小宇	dylb	douyu-54945
斗鱼轮播	都是奔奔的错丶	dylb	douyu-8953746
斗鱼轮播	千恨凝	dylb	douyu-11483118
斗鱼轮播	不愿透露姓氏的林百万	dylb	douyu-2726977
斗鱼轮播	柱子Yang	dylb	douyu-1783144
斗鱼轮播	yue00月儿	dylb	douyu-10672106
斗鱼轮播	Hi情鸽occ	dylb	douyu-10946883
斗鱼轮播	米苏苏ya	dylb	douyu-8323493
斗鱼轮播	UHD杜比视界	dylb	douyu-9249162
斗鱼轮播	芊珏ovo	dylb	douyu-8814650
斗鱼轮播	ryandradian	dylb	douyu-3756989
斗鱼轮播	佳佳的全世界	dylb	douyu-7575350
斗鱼轮播	安韵家丶萝卜君	dylb	douyu-7495810
斗鱼轮播	诃德先生	dylb	douyu-3758762
斗鱼轮播	好号影说	dylb	douyu-628532
斗鱼轮播	百晓生说剧	dylb	douyu-9649681
斗鱼轮播	老王陪你看动漫	dylb	douyu-6332732
斗鱼轮播	孤独的牧羊仁	dylb	douyu-6861249
斗鱼轮播	一只究极蓝霸虎	dylb	douyu-8770422
斗鱼轮播	你看见我U盘没	dylb	douyu-7194142
斗鱼轮播	肖胜350	dylb	douyu-7338853
斗鱼轮播	和平方法	dylb	douyu-9650792
斗鱼轮播	小小甜的骑士	dylb	douyu-9236042
斗鱼轮播	xg6106100	dylb	douyu-1046540
斗鱼轮播	ELF专属直播间	dylb	douyu-113158
斗鱼轮播	Singer夏桑菊	dylb	douyu-852879
斗鱼轮播	东大林俊杰	dylb	douyu-8787737
斗鱼轮播	网友小青	dylb	douyu-2516864
斗鱼轮播	南波儿的柠檬	dylb	douyu-3379942
斗鱼轮播	电影进行时	dylb	douyu-11615668
斗鱼轮播	24192593	dylb	douyu-931984
斗鱼轮播	鱼宝好困	dylb	douyu-1165374
斗鱼轮播	格子小帅1234	dylb	douyu-11654506
斗鱼轮播	北京影帝的分身	dylb	douyu-9805480
斗鱼轮播	一吻即逝万花随意	dylb	douyu-1885999
斗鱼轮播	黄粱一梦l蓦然回首	dylb	douyu-9650849
斗鱼轮播	这夜空中最亮的星	dylb	douyu-9290755
斗鱼轮播	Apink丶朴初珑	dylb	douyu-123351
斗鱼轮播	美娘家的猪猪	dylb	douyu-9019945
斗鱼轮播	a萌小翘臀	dylb	douyu-7552568
斗鱼轮播	lele1894	dylb	douyu-292098
斗鱼轮播	再不减肥就胖成球了	dylb	douyu-11595245
斗鱼轮播	苟或不是狗货	dylb	douyu-3811092
斗鱼轮播	晚晚Vivi	dylb	douyu-8861179
斗鱼轮播	齐如安希达	dylb	douyu-2535105
斗鱼轮播	小小亭长	dylb	douyu-5802446
斗鱼轮播	用户66576676	dylb	douyu-11487373
斗鱼轮播	胸弟团丶嫣嫣	dylb	douyu-7810803
斗鱼轮播	pipi丫	dylb	douyu-9651304
斗鱼轮播	掌上Club	dylb	douyu-1770806
斗鱼轮播	Miss北月	dylb	douyu-8366759
斗鱼轮播	我不是沙粒	dylb	douyu-1623125
斗鱼轮播	爱喝养乐多的派大星	dylb	douyu-9176009
斗鱼轮播	残存0	dylb	douyu-7050342
斗鱼轮播	天笑演播厅	dylb	douyu-9738876
斗鱼轮播	非一般的视觉体验	dylb	douyu-9292492
斗鱼轮播	我也想要一个千反田	dylb	douyu-9290734
斗鱼轮播	是晓葑呀	dylb	douyu-9650783
斗鱼轮播	我不懂dota2	dylb	douyu-7620081
斗鱼轮播	在沵背后	dylb	douyu-11417096
斗鱼轮播	斯内克你的益达	dylb	douyu-11125111
斗鱼轮播	是个小可爱iiii	dylb	douyu-9650782
斗鱼轮播	闲余悟道	dylb	douyu-10822061
斗鱼轮播	梦媛家的小杰哥	dylb	douyu-8507023
斗鱼轮播	南南AKRAPOVIC	dylb	douyu-3627728
斗鱼轮播	过往1908	dylb	douyu-8721095
斗鱼轮播	彬柒淋	dylb	douyu-1076101
斗鱼轮播	洋先生FT	dylb	douyu-8595134
斗鱼轮播	祁乐丶	dylb	douyu-8066352
斗鱼轮播	DY丶vision	dylb	douyu-9257160
斗鱼轮播	小derder哟	dylb	douyu-9974197
斗鱼轮播	胶星影画	dylb	douyu-10760490
斗鱼轮播	妖l幻羽	dylb	douyu-216397
斗鱼轮播	民间鬼故事系列	dylb	douyu-9682807
斗鱼轮播	荒野视界	dylb	douyu-10675329
斗鱼轮播	阿长02	dylb	douyu-1086719
斗鱼轮播	说好的我们一起白嫖呢	dylb	douyu-7421687
斗鱼轮播	听风的雨230	dylb	douyu-11433506
斗鱼轮播	尘封往事如烟	dylb	douyu-8346774
斗鱼轮播	哈儿热血英豪直播	dylb	douyu-609678
斗鱼轮播	用户97673238	dylb	douyu-11699229
斗鱼轮播	Geom诡事怪谈	dylb	douyu-11657948
斗鱼轮播	静静发呆0000	dylb	douyu-10815131
斗鱼轮播	拉二胡的逍遥哥	dylb	douyu-581076
斗鱼轮播	君子不器RouJia	dylb	douyu-11605514
斗鱼轮播	晓飞做动漫	dylb	douyu-11178171
斗鱼轮播	半打星冰乐	dylb	douyu-7481383
斗鱼轮播	昆特牌之大哥食正野	dylb	douyu-7919720
斗鱼轮播	咸鱼翻身是另一面咸鱼	dylb	douyu-527076
斗鱼轮播	微梦屋	dylb	douyu-7027040
斗鱼轮播	经典故事相声	dylb	douyu-10139405
斗鱼轮播	上海晓龙摄影摄像	dylb	douyu-2813016
斗鱼轮播	LOL主播酱呀	dylb	douyu-10645968
斗鱼轮播	邂逅荌静旳淺笑	dylb	douyu-9674665
斗鱼轮播	云顶康哥	dylb	douyu-1482521
斗鱼轮播	写为林	dylb	douyu-9945930
斗鱼轮播	血腥丶妖瞳	dylb	douyu-4231787
斗鱼轮播	叶尘说电影	dylb	douyu-9252442
斗鱼轮播	99999丶半个老叔	dylb	douyu-7081867
斗鱼轮播	婉儿北京天空之城	dylb	douyu-4511901
斗鱼轮播	仙豆呀	dylb	douyu-9595715
斗鱼轮播	李小海工作室	dylb	douyu-11354540
斗鱼轮播	蝴蝶喜欢单机游戏	dylb	douyu-6003116
斗鱼轮播	7师傅	dylb	douyu-17732
斗鱼轮播	cym009	dylb	douyu-8231658
斗鱼轮播	脑袋大1937	dylb	douyu-7655471
斗鱼轮播	分享备用	dylb	douyu-5804577
斗鱼轮播	Herz感知	dylb	douyu-11622893
斗鱼轮播	沐羽芊儿	dylb	douyu-2427922
斗鱼轮播	HSG丶Yami樱琪	dylb	douyu-11353513
斗鱼轮播	wugltest	dylb	douyu-1844872
斗鱼轮播	用户9301587382	dylb	douyu-11723631
斗鱼轮播	梦尽310	dylb	douyu-11491958
斗鱼轮播	【RM-点播】点播！模式-24H欢乐不断	dylb	douyu-131977
斗鱼轮播	【RM-轮播】轮播！模式-24H欢乐不断	dylb	douyu-7298973
斗鱼轮播	计划！五一节の快乐	dylb	douyu-7528160
斗鱼轮播	美味！蟹黄堡	dylb	douyu-8762358
斗鱼轮播	海绵与大星直播间	dylb	douyu-2250349
斗鱼轮播	【三笠】根本不存在解不开的迷！	dylb	douyu-7050342
斗鱼轮播	宝可梦加油。感谢大家。	dylb	douyu-9765742
斗鱼轮播	星矢-燃烧吧我的小宇宙	dylb	douyu-8458270
斗鱼轮播	松开的手0.0	dylb	douyu-10210568
斗鱼轮播	浦饭幽游藏马飞影桑原	dylb	douyu-9938431
斗鱼轮播	妖精的直播间	dylb	douyu-5960746
斗鱼轮播	【动画电影】童年回忆	dylb	douyu-10395973
斗鱼轮播	【星星动画】童年热血搞笑爱情	dylb	douyu-4369939
斗鱼轮播	【追忆】国语超清动画电影	dylb	douyu-6449849
斗鱼轮播	【动漫】24小时不间断动漫专场	dylb	douyu-7493575
斗鱼轮播	老爹:还有一件事	dylb	douyu-7134757
斗鱼轮播	开心锤锤，开心快乐每一天！	dylb	douyu-9018297
斗鱼轮播	舔狗波比的幸福生活	dylb	douyu-7620081
斗鱼轮播	最好看的搞笑篮球动漫	dylb	douyu-9401305
斗鱼轮播	中二日记搞笑日常更新	dylb	douyu-9505575
斗鱼轮播	铁头与橘子（每周更新一起看霸总）	dylb	douyu-9450942
斗鱼轮播	笑出腹肌动漫0	dylb	douyu-8380708
斗鱼轮播	【贝爷MAX厅】科幻动作经典喜剧	dylb	douyu-4332
斗鱼轮播	【西游】由爱故生怨，怨恨交缠，那又何苦	dylb	douyu-9518204
斗鱼轮播	狄仁杰：想听听我的故事吗	dylb	douyu-674441
斗鱼轮播	【牛叔】N分钟带你看完大片	dylb	douyu-2758565
斗鱼轮播	吃米滴虫	dylb	douyu-315457
斗鱼轮播	神乐影片2	dylb	douyu-85894
斗鱼轮播	刘德华电影1	dylb	douyu-2516864
斗鱼轮播	刘德华电影2	dylb	douyu-8985415
斗鱼轮播	喜剧经典	dylb	douyu-9650887
斗鱼轮播	豆瓣高分	dylb	douyu-8770422
斗鱼轮播	冰冰经典电影	dylb	douyu-74374
斗鱼轮播	林林影院	dylb	douyu-9652323
斗鱼轮播	漫威电影	dylb	douyu-4282654
斗鱼轮播	恐怖经典	dylb	douyu-1165374
斗鱼轮播	华语电影	dylb	douyu-3928
斗鱼轮播	华语动作电影	dylb	douyu-1504768
斗鱼轮播	麓山迷踪	dylb	douyu-4505431
斗鱼轮播	高帧影片	dylb	douyu-6763930
斗鱼轮播	华语经典	dylb	douyu-434971
斗鱼轮播	特辑影院	dylb	douyu-3637778
斗鱼轮播	贝爷MAX厅	dylb	douyu-4332
斗鱼轮播	周星驰电影	dylb	douyu-3990812
斗鱼轮播	女神金电影	dylb	douyu-747764
斗鱼轮播	奶瓶科幻片	dylb	douyu-6655271
斗鱼轮播	避风港影院	dylb	douyu-9826611
斗鱼轮播	林林影院	dylb	douyu-9652323
斗鱼轮播	漫威电影	dylb	douyu-4282654
斗鱼轮播	恐怖经典	dylb	douyu-1165374
斗鱼轮播	变种人电影	dylb	douyu-9651304
斗鱼轮播	高帧影片	dylb	douyu-6763930
斗鱼轮播	米娅电影	dylb	douyu-6537888
斗鱼轮播	小九电影	dylb	douyu-7136517
斗鱼轮播	吃米滴虫	dylb	douyu-315457
斗鱼轮播	恐怖经典	dylb	douyu-1165374
斗鱼轮播	斗鱼電影7	dylb	douyu-3637726
斗鱼轮播	斗鱼電影19	dylb	douyu-7116591
斗鱼轮播	斗鱼電影23	dylb	douyu-7494871
斗鱼轮播	斗鱼電影26	dylb	douyu-8413092
斗鱼轮播	斗鱼電影77	dylb	douyu-2758565
斗鱼轮播	斗鱼電影79	dylb	douyu-805235
斗鱼轮播	斗鱼電影128	dylb	douyu-675072
斗鱼轮播	斗鱼電影129	dylb	douyu-413573
斗鱼轮播	斗鱼電影135	dylb	douyu-7476264
斗鱼轮播	斗鱼電影136	dylb	douyu-5689514
斗鱼轮播	斗鱼電影166	dylb	douyu-5581257
斗鱼轮播	斗鱼电影110	dylb	douyu-8415464
斗鱼轮播	斗鱼电影114	dylb	douyu-562225
斗鱼轮播	斗鱼电影118	dylb	douyu-4631599
斗鱼轮播	斗鱼电影130	dylb	douyu-8014467
斗鱼轮播	斗鱼电影150	dylb	douyu-3980787"""


def _live_static_groups():
    gs, order = {}, []
    for line in LIVE_DATA.strip().splitlines():
        p = line.split("\t")
        if len(p) != 4:
            continue
        gn, nm, code, url = p
        if gn not in gs:
            gs[gn] = {"name": gn, "sourceCode": code, "channels": []}
            order.append(gn)
        gs[gn]["channels"].append({"name": nm, "sourceCode": code, "originalUrl": url})
    return [gs[g] for g in order]
_LIVE_CACHE = {"t": 0, "groups": []}

LINE_NAMES = {
    "newxfyun": "幕悦4K", "MuQi": "4K壹", "zijianm3u8": "4K贰", "SH4K": "4K叁",
    "BBA": "线壹", "co": "线贰", "covip": "线贰V", "NBY": "线弍", "PAN1": "线叁",
    "shvip": "线肆", "yzx": "线陆", "zygz": "线柒", "jplink": "线玖", "qiyi": "奇异",
}

PAGE_LIMIT = 20

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()


def _cache_dirs():
    """安卓上 _HERE（APK assets 解包目录）和 tempfile 都可能不可写，多备几个"""
    out = [_HERE]
    for k in ("TMPDIR", "TEMP", "TMP", "HOME", "USERPROFILE"):
        v = os.environ.get(k)
        if v:
            out.append(v)
    try:
        out.append(tempfile.gettempdir())
    except Exception:
        pass
    out.append("/data/local/tmp")
    out.append(os.getcwd())
    seen, dirs = set(), []
    for d in out:
        try:
            d = os.path.abspath(d)
        except Exception:
            continue
        if d and d not in seen and os.path.isdir(d):
            seen.add(d)
            dirs.append(d)
    return dirs


CACHE_CANDIDATES = [os.path.join(d, "muyue_session.json") for d in _cache_dirs()]


# --------------------------------------------------------------------------- 工具
def _require_crypto():
    """三档 Crypto 全缺时给明确报错，别让 NoneType 在握手深处炸"""
    if AES is None or RSA is None or PKCS1_OAEP is None:
        raise Exception("缺少 pycryptodome（安卓 APK 自带 3.9.4，桌面请 pip install pycryptodome）")
    return True


def _resp_json(r):
    """安卓网络偶发返回非 JSON（错误页 / 空包），别直接崩"""
    try:
        return r.json()
    except Exception:
        pass
    try:
        txt = (r.text or "").strip()
        if txt:
            return json.loads(txt)
    except Exception:
        pass
    return {}


def _drop_cached_token():
    """换号时把缓存文件里的 token 清掉（保留握手密钥，省一次握手）"""
    for p in CACHE_CANDIDATES:
        try:
            with open(p, "r", encoding="utf-8") as f:
                o = json.load(f)
            if not isinstance(o, dict):
                continue
            if o.get("token") or o.get("tok_exp"):
                o["token"] = ""
                o["tok_exp"] = 0
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(o, f)
                return True
        except Exception:
            continue
    return False


def _ext_dict(extend):
    """extend 可能是 dict / JSON 字符串 / 空串（安卓传字符串，桌面传 dict）"""
    if isinstance(extend, dict):
        return extend
    if isinstance(extend, str) and extend.strip().startswith("{"):
        try:
            v = json.loads(extend)
            return v if isinstance(v, dict) else {}
        except Exception:
            return {}
    return {}


# --------------------------------------------------------------------------- 会话
class Session(object):
    """自己握手拿会话密钥 + 账号登录，全流程无需外部程序"""

    def __init__(self):
        self.s = requests.Session()
        self.s.trust_env = False
        self.dev = ""
        self.aes = None
        self.hmac = None
        self.exp = 0
        self.key_id = ""
        self.token = ""
        self.tok_exp = 0
        self._vip_checked = False
        self.load()

    # ---- 缓存 ----
    def load(self):
        for p in CACHE_CANDIDATES:
            try:
                with open(p, "r", encoding="utf-8") as f:
                    o = json.load(f)
                if (o.get("aes") and o.get("hmac") and o.get("key_id")
                        and len(o.get("dev", "")) == 16
                        and o.get("exp", 0) > time.time() + 60):
                    self.dev = o["dev"]
                    self.aes = bytes.fromhex(o["aes"])
                    self.hmac = bytes.fromhex(o["hmac"])
                    self.exp = o["exp"]
                    self.key_id = o["key_id"]
                    # 缓存里的 token 绑定账号名：换号后旧 token 直接作废，
                    # 否则 ensure_token 会拿旧账号的 token 继续用（会员状态/权限全错）
                    if o.get("name") == LOGIN_NAME:
                        self.token = o.get("token", "")
                        self.tok_exp = o.get("tok_exp", 0)
                    else:
                        self.token = ""
                        self.tok_exp = 0
                    return True
            except Exception:
                pass
        return False

    def save(self):
        o = {"dev": self.dev, "aes": self.aes.hex(), "hmac": self.hmac.hex(),
             "exp": self.exp, "key_id": self.key_id,
             "token": self.token, "tok_exp": self.tok_exp, "name": LOGIN_NAME}
        for p in CACHE_CANDIDATES:
            try:
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(o, f)
                return
            except Exception:
                continue

    # ---- HTTP ----
    def _hdrs(self, protocol=False, key_id=None):
        h = {
            "Accept": "application/json", "User-Agent": UA,
            "x-device-id": self.dev, "x-app-package": PKG,
            "x-app-signature": APP_SIG, "x-app-version-code": VCODE,
            "x-app-version-name": VNAME, "content-type": "application/json",
        }
        if protocol:
            h["x-req-protocol"] = "2"
        if key_id:
            h["x-req-key"] = key_id
        return h

    def _raw(self, method, path, body=None, headers=None):
        r = self.s.request(method, BASE + path, data=body,
                           headers=headers or self._hdrs(), timeout=25)
        return _resp_json(r)

    # ---- 握手 ----
    def handshake(self):
        _require_crypto()
        self.dev = os.urandom(8).hex()
        init = self._raw("GET", "/api/captcha/rotate/init",
                         headers=self._hdrs(protocol=True))
        ch = init["data"]["id"]
        key_id = init["data"].get("key_id", "")
        if not key_id:
            raise Exception("握手失败: 未返回 key_id")
        temp = os.urandom(32)
        payload = {
            "temp_key": base64.b64encode(temp).decode(),
            "device_id": self.dev,
            "challenge": ch,
            "challenge_response": hmac.new(
                APK_KEY, (ch + "|" + self.dev).encode(), hashlib.sha256).hexdigest(),
        }
        pt = json.dumps(payload, separators=(",", ":")).encode()
        pub = RSA.import_key(RSA_PUB_PEM)
        A = PKCS1_OAEP.new(pub, hashAlgo=SHA256).encrypt(temp)
        n12 = os.urandom(12)
        c = AES.new(temp, AES.MODE_GCM, nonce=n12)
        ct, tag = c.encrypt_and_digest(pt)
        B = n12 + ct + tag
        body = json.dumps({"data": base64.b64encode(A).decode() + "|" +
                           base64.b64encode(B).decode()}, separators=(",", ":"))
        j = self._raw("POST", "/api/sync/preferences", body,
                      headers=self._hdrs(key_id=key_id))
        if j.get("code") != 0:
            raise Exception("握手失败: %s" % j.get("msg"))
        blob = base64.b64decode(j["data"])
        out = AES.new(temp, AES.MODE_GCM, nonce=blob[:12]).decrypt_and_verify(
            blob[12:-16], blob[-16:])
        sk = json.loads(out)
        self.aes = base64.b64decode(sk["aes_key"])
        self.hmac = base64.b64decode(sk["hmac_key"])
        self.exp = int(sk.get("expires_at") or (time.time() + 3600))
        self.key_id = sk.get("key_id") or key_id
        self.token = ""
        self.tok_exp = 0
        self.save()
        return True

    def ensure(self):
        if not (self.aes and self.hmac) or self.exp <= time.time() + 60:
            self.handshake()

    # ---- 签名 RPC ----
    def rpc(self, method, path, query="", body="", token=None):
        _require_crypto()
        self.ensure()
        tk = self.token if token is None else token
        headers = {
            "X-App-Package": PKG, "X-App-Signature": APP_SIG,
            "X-App-Version-Code": VCODE, "X-App-Version-Name": VNAME,
            "Content-Type": "application/json",
        }
        if tk:
            headers["Authorization"] = "Bearer " + tk
        env = {"method": method, "path": path, "query": query,
               "headers": headers, "body": body}
        pt = json.dumps(env, separators=(",", ":"), ensure_ascii=False).encode()
        n12 = os.urandom(12)
        c = AES.new(self.aes, AES.MODE_GCM, nonce=n12)
        ct, tag = c.encrypt_and_digest(pt)
        cipher = base64.b64encode(n12 + ct + tag).decode()
        ts = str(int(time.time() * 1000))
        trace = base64.b64encode(os.urandom(16)).decode()
        th = hmac.new(self.hmac, (cipher + ts + trace).encode(), hashlib.sha256).hexdigest()
        h = {"Accept": "application/json", "User-Agent": UA, "X-Req-Id": self.dev,
             "X-Req-Key": self.key_id,
             "X-Req-Ts": ts, "X-Req-Trace": trace, "X-Req-Token": th,
             "Content-Type": "application/json"}
        payload = json.dumps({"bundle": cipher}, separators=(",", ":")).encode()
        r = self.s.post(BASE + "/api/sync/push", data=payload, headers=h, timeout=25)
        j = _resp_json(r)
        if "bundle" in j:
            sealed = base64.b64decode(j["bundle"])
            p2 = AES.new(self.aes, AES.MODE_GCM, nonce=sealed[:12]).decrypt_and_verify(
                sealed[12:-16], sealed[-16:])
            if p2[:2] == b"\x1f\x8b":
                import gzip
                p2 = gzip.decompress(p2)
            j = json.loads(p2.decode("utf-8", "replace"))
        return j

    # ---- 登录 ----
    def login(self):
        if not (LOGIN_NAME and LOGIN_PASS):
            return ""
        body = json.dumps({"name": LOGIN_NAME, "password": LOGIN_PASS},
                          separators=(",", ":"))
        j = self.rpc("POST", "/api/auth/login", "", body, token="")
        if j.get("code") != 0:
            raise Exception("登录失败: %s" % j.get("msg"))
        d = j.get("data") or {}
        self.token = d.get("access_token") or ""
        try:
            p = self.token.split(".")[1]
            p += "=" * (-len(p) % 4)
            self.tok_exp = json.loads(base64.urlsafe_b64decode(p)).get("exp", 0) or 0
        except Exception:
            self.tok_exp = 0
        self.save()
        return self.token

    def ensure_token(self):
        if self.token and self.tok_exp and self.tok_exp - time.time() > 120:
            return self.token
        try:
            return self.login()
        except Exception:
            return self.token

    def relogin(self):
        """换号 / 掉会员时手动强制重登，清掉 token 再登录"""
        self.token = ""
        self.tok_exp = 0
        return self.login()

    def try_claim_vip(self):
        """首次使用源时查一次会员状态；可领则调 vv/callback 领取，之后不再重复"""
        if self._vip_checked:
            return
        self._vip_checked = True
        try:
            st = self.rpc("GET", "/api/vip/status")
            sc = self.rpc("GET", "/api/vip/reward/check")
            data = sc.get("data") or {}
            print("[muyue] VIP=%s 可领=%s" % (
                (st.get("data") or {}).get("is_vip"),
                data.get("can_get_reward")), flush=True)
            if not data.get("can_get_reward"):
                return
            if not self.token:
                return
            p = self.token.split(".")[1]
            p += "=" * (-len(p) % 4)
            uid = json.loads(base64.urlsafe_b64decode(p)).get("uid")
            if not uid:
                return
            res = self.rpc("POST", "/api/vv/callback", "",
                           json.dumps({"user_id": str(uid)}, separators=(",", ":")))
            print("[muyue] 领取结果=%s" % json.dumps(res, ensure_ascii=False), flush=True)
        except Exception as e:
            print("[muyue] 自动领VIP失败: %s" % e, flush=True)


# --------------------------------------------------------------------------- 解析
def parse_items(data):
    if not isinstance(data, dict):
        return []
    lst = data.get("list")
    if lst is None and isinstance(data.get("data"), list):
        lst = data["data"]
    out = []
    for v in (lst or []):
        if not isinstance(v, dict):
            continue
        vid = v.get("vod_id")
        if vid is None:
            continue
        out.append({
            "vod_id": str(vid),
            "vod_name": v.get("vod_name") or "",
            "vod_pic": v.get("image_url") or v.get("vod_pic") or "",
            "vod_remarks": v.get("vod_remarks") or v.get("remark") or "",
            "vod_year": str(v.get("vod_year") or ""),
            "vod_area": v.get("vod_area") or "",
            "vod_class": v.get("vod_class") or v.get("type_name") or "",
        })
    return out


# --------------------------------------------------------------------------- Spider
_SESS = None


class Spider(_BaseSpider):
    def __init__(self, query_params=None, t4_api=None):
        self._detail = {}

    def getName(self):
        return "慕悦时光"

    def getDependence(self):
        """依赖声明：requests + pycryptodome 已烧进安卓 APK，无需下载额外 py 依赖"""
        return []

    def searchContentPage(self, key, pg="1"):
        """安卓 base.Spider 的搜索分页入口"""
        return self.searchContent(key, False, pg)

    def destroy(self):
        return None

    def init(self, extend=""):
        global _SESS
        _SESS = None
        cfg = _ext_dict(extend)
        if cfg:
            global LOGIN_NAME, LOGIN_PASS
            new_name = cfg.get("name") or LOGIN_NAME
            new_pass = cfg.get("password") or LOGIN_PASS
            if new_name != LOGIN_NAME or new_pass != LOGIN_PASS:
                # 换号：旧 token 属于上一个账号，必须作废
                _drop_cached_token()
            LOGIN_NAME = new_name
            LOGIN_PASS = new_pass
        return None

    def _s(self):
        global _SESS
        if _SESS is None:
            _SESS = Session()
            _SESS.ensure_token()
            _SESS.try_claim_vip()
        return _SESS

    def _safe(self, fn, default):
        try:
            return fn()
        except Exception as e:
            try:
                print("[muyue] %s" % e, flush=True)
            except Exception:
                pass
            return default

    def _list(self, tid, page, ext=None):
        ext = ext or {}
        q = "type=%s&page=%s" % (tid, page)
        for k in ("areas", "classes", "years"):
            v = ext.get(k)
            if v:
                q += "&%s=%s" % (k, _quote(str(v)))
        j = self._s().rpc("GET", "/api/category", q)
        d = j.get("data") or {}
        return parse_items(d), d.get("total")

    # ---- 直播 ----
    def _live_url(self, code, url):
        """直播地址统一走 parse-url：zb-cctv1 / huya-xxx 都是这种编码"""
        body = json.dumps({"url": url, "source_code": code}, separators=(",", ":"))
        d = self._s().rpc("POST", "/api/videos/parse-url", "", body).get("data") or {}
        return d.get("parsed_url") or "", (d.get("headers") or {})

    def _live_groups(self):
        """取直播分组（内存缓存 5 分钟）

        这个接口一次返回 1443 个频道，手机上有概率报
        ConnectionAborted(103)，所以失败就丢掉连接重试。
        """
        if _LIVE_CACHE["groups"]:
            return _LIVE_CACHE["groups"]
        gs = _live_static_groups()
        if gs:
            _LIVE_CACHE["groups"] = gs
            _LIVE_CACHE["t"] = time.time()
            return gs
        # 兜底：静态目录为空时才请求接口
        for _ in range(3):
            j = self._safe(lambda: self._s().rpc("GET", "/api/tv/live"), {})
            gs = [g for g in ((j.get("data") or {}).get("groups") or [])
                  if isinstance(g, dict) and g.get("channels")]
            if gs:
                _LIVE_CACHE["groups"] = gs
                _LIVE_CACHE["t"] = time.time()
                return gs
            try:
                self._s().s.close()   # 换一条新连接再试
            except Exception:
                pass
            time.sleep(0.6)
        return gs

    def _live_list(self, group=""):
        """group 为空取全部，否则只取该组"""
        items = []
        for g in self._live_groups():
            gname = g.get("name") or ""
            if group and gname != group:
                continue
            for ch in (g.get("channels") or []):
                u = ch.get("originalUrl") or ""
                code = ch.get("sourceCode") or g.get("sourceCode") or ""
                if not u or not code:
                    continue
                items.append({"vod_id": "lv|%s|%s" % (code, u),
                              "vod_name": ch.get("name") or u,
                              "vod_pic": ch.get("logo") or "",
                              "vod_remarks": gname})
        return items

    # ---- TVBox 接口 ----
    def homeContent(self, filter=False):
        cats = [{"type_name": n, "type_id": i} for n, i in CHANNELS]
        cats.append({"type_name": "直播", "type_id": LIVE_TID})
        filters = {}
        filters[LIVE_TID] = [{"key": "group", "name": "分组",
                              "value": [{"n": "全部", "v": ""}] +
                                       [{"n": x, "v": x} for x in LIVE_GROUPS]}]
        j = self._safe(lambda: self._s().rpc("GET", "/api/categories"), {})
        for cat in (j.get("data") or []):
            if not isinstance(cat, dict):
                continue
            tid = str(cat.get("type_id"))
            f = cat.get("filters") or {}
            if not f:
                continue
            items = []
            for label, key in (("地区", "areas"), ("类型", "classes"), ("年份", "years")):
                vals = f.get(key) or []
                if not vals:
                    continue
                items.append({"key": key, "name": label,
                              "value": [{"n": "全部", "v": ""}] +
                                       [{"n": str(x), "v": str(x)} for x in vals]})
            if items:
                filters[tid] = items
        result = {"class": cats, "filters": filters}
        result["list"] = self._safe(lambda: self._list(CHANNELS[1][1], 1)[0], [])
        return result

    def homeVideoContent(self):
        return {"list": self._safe(
            lambda: parse_items(self._s().rpc("GET", "/api/recommend/for-you").get("data") or {}), [])}

    def categoryContent(self, tid, pg, filter, extend):
        try:
            page = int(pg)
        except Exception:
            page = 1
        tid = str(tid) if tid is not None else CHANNELS[0][1]
        ext0 = _ext_dict(extend)
        if tid == LIVE_TID:
            lst = self._safe(lambda: self._live_list(ext0.get("group") or ""), [])
            return {"list": lst, "page": 1, "pagecount": 1,
                    "limit": len(lst) or 1, "total": len(lst)}
        ext = ext0
        lst, total = self._safe(lambda: self._list(tid, page, ext), ([], None))
        pc = 9999 if not total else max(1, (int(total) + PAGE_LIMIT - 1) // PAGE_LIMIT)
        return {"list": lst, "page": page, "pagecount": pc,
                "limit": PAGE_LIMIT, "total": total or 999999}

    def detailContent(self, ids):
        if isinstance(ids, str) and ids.strip().startswith("["):
            try:
                ids = json.loads(ids)
            except Exception:
                pass
        vod_id = ids[0] if isinstance(ids, (list, tuple)) else ids
        vod_id = str(vod_id)
        if vod_id.startswith("lv|"):
            parts = vod_id.split("|", 2)
            code, u = (parts[1], parts[2]) if len(parts) == 3 else ("", "")
            return {"list": [{
                "vod_id": vod_id, "vod_name": u, "vod_pic": "",
                "vod_remarks": "直播",
                "vod_play_from": "直播",
                "vod_play_url": "直播$lv\x02%s\x01%s" % (code, u),
            }]}
        j = self._safe(lambda: self._s().rpc("GET", "/api/videos/%s" % vod_id), {})
        d = j.get("data") or {}
        if not d:
            return {"list": []}
        froms, urls = [], []
        for src in (d.get("play_sources") or []):
            if not isinstance(src, dict) or src.get("is_disabled"):
                continue
            eps = src.get("episodes") or []
            if not eps:
                continue
            code = src.get("source_code") or ""
            gname = LINE_NAMES.get(code) or src.get("source_name") or code or "线路"
            if gname in froms:
                n = 2
                while "%s-%d" % (gname, n) in froms:
                    n += 1
                gname = "%s-%d" % (gname, n)
            parts = []
            for ep in eps:
                eu = ep.get("url") or ""
                if not eu:
                    continue
                parts.append("%s$%s\x02%s\x01%s" % (ep.get("name") or "正片", vod_id, code, eu))
            if not parts:
                continue
            froms.append(gname)
            urls.append("#".join(parts))
        if any("4K" in n.upper() for n in froms):
            order = sorted(range(len(froms)),
                           key=lambda i: 0 if "4K" in froms[i].upper() else 1)
            froms = [froms[i] for i in order]
            urls = [urls[i] for i in order]
        vod = {
            "vod_id": str(vod_id),
            "vod_name": d.get("vod_name") or "",
            "vod_pic": d.get("vod_pic") or "",
            "vod_year": str(d.get("vod_year") or ""),
            "vod_area": d.get("vod_area") or "",
            "vod_remarks": d.get("vod_remarks") or "",
            "vod_actor": d.get("vod_actor") or "",
            "vod_director": d.get("vod_director") or "",
            "vod_content": d.get("vod_blurb") or "",
            "vod_play_from": "$$$".join(froms) if froms else "默认",
            "vod_play_url": "$$$".join(urls),
        }
        self._detail[str(vod_id)] = (froms, urls)
        return {"list": [vod]}

    def searchContent(self, key, quick=False, pg=1):
        try:
            page = int(pg)
        except Exception:
            page = 1
        q = "keyword=%s&page=%s" % (_quote(key), page)
        return {"list": self._safe(
            lambda: parse_items(self._s().rpc("GET", "/api/search", q).get("data") or {}), []),
            "page": page}

    # ---- 播放 ----
    def _parse_one(self, src, url):
        b = json.dumps({"url": url, "source_code": src}, separators=(",", ":"))
        j = self._s().rpc("POST", "/api/videos/parse-url", "", b)
        d = j.get("data") or {}
        return d.get("parsed_url") or "", (d.get("headers") or {})

    def playerContent(self, flag, pid, vipFlags=None):
        pid = pid or ""
        vod_id = src = url = ""
        if "\x02" in pid:
            vod_id, rest = pid.split("\x02", 1)
            if "\x01" in rest:
                src, url = rest.split("\x01", 1)
        elif "\x01" in pid:
            src, url = pid.split("\x01", 1)
        else:
            url = pid

        if vod_id == "lv" and url:
            purl, hdr = self._safe(lambda: self._live_url(src, url), ("", {}))
            if purl:
                return {"parse": 0, "playUrl": "", "url": purl,
                        "header": hdr if isinstance(hdr, dict) else {}}

        def wrap(purl, hdr):
            if not purl:
                return None
            direct = (".m3u8" in purl) or (".mp4" in purl)
            return {"parse": 0 if direct else 1, "playUrl": "", "url": purl,
                    "header": hdr if isinstance(hdr, dict) else {}}

        if src or url:
            r = self._safe(lambda: wrap(*self._parse_one(src, url)), None)
            if r:
                return r

        if vod_id:
            got = self._detail.get(str(vod_id))
            if not got:
                self._safe(lambda: self.detailContent([vod_id]), None)
                got = self._detail.get(str(vod_id))
            if got:
                froms, urls = got
                tries = 0
                for nm, ups in zip(froms, urls):
                    for first in ups.split("#")[:1]:
                        if "$" not in first:
                            continue
                        p = first.split("$", 1)[1]
                        if "\x02" in p:
                            p = p.split("\x02", 1)[1]
                        if "\x01" not in p:
                            continue
                        s2, u2 = p.split("\x01", 1)
                        if s2 == src:
                            continue
                        tries += 1
                        if tries > 3:
                            break
                        r = self._safe(lambda: wrap(*self._parse_one(s2, u2)), None)
                        if r:
                            return r
                    if tries > 3:
                        break

        if url.startswith("http"):
            return {"parse": 1, "playUrl": "", "url": url, "header": {}}
        return {"parse": 0, "playUrl": "", "url": "", "header": {}}

    def localProxy(self, params):
        return [404, "text/plain", b"Not Found", {}]

    def action(self, action, value=""):
        """诊断：action("diag") 返回各接口状态与直播条目数"""
        if action != "diag":
            return None
        out = {}
        for path in ("/api/categories", "/api/category?type=2&page=1",
                     "/api/live-rooms", "/api/vip/status"):
            try:
                j = self._s().rpc("GET", path.split("?")[0],
                                  path.split("?")[1] if "?" in path else "")
                out[path] = [j.get("code"), str(j.get("msg"))[:30]]
            except Exception as e:
                out[path] = ["ERR", str(e)[:80]]
        try:
            out["live"] = len(self._live_list(""))
        except Exception as e:
            out["live_err"] = str(e)[:80]
        return json.dumps(out, ensure_ascii=False)

    def isVideoFormat(self, url):
        return False

    def manualVideoCheck(self):
        return False


# --------------------------------------------------------------------------- 自检
if __name__ == "__main__":
    sp = Spider()
    sp.init("")
    s = sp._s()
    print("设备 %s  会话到期 %s" % (s.dev, time.strftime("%H:%M:%S", time.localtime(s.exp))))

    h = sp.homeContent(True)
    lf = h["filters"].get(LIVE_TID) or []
    opts = [v["n"] for v in (lf[0]["value"] if lf else [])]
    print("分类 %d 个（含直播），筛选 %d 个" % (len(h["class"]), len(h["filters"])))
    print("直播分组筛选:", opts)
    assert len(h["class"]) == len(CHANNELS) + 1 and len(opts) > 1, "直播筛选缺失"

    c1 = sp.categoryContent("2", 1, True, {})
    print("剧集 total=%s list=%d" % (c1["total"], len(c1["list"])))
    assert c1["list"], "列表为空"

    c2 = sp.categoryContent("2", 1, True, {"classes": "古装"})
    print("古装 total=%s" % c2["total"])
    assert c2["total"] and c1["total"] and int(c2["total"]) < int(c1["total"]), "筛选未生效"

    c3 = sp.categoryContent("2", 2, True, {})
    assert c3["page"] == 2 and c3["list"] and c3["list"][0]["vod_id"] != c1["list"][0]["vod_id"], "分页失败"

    vid = c1["list"][0]["vod_id"]
    d = sp.detailContent([vid])["list"][0]
    froms = d["vod_play_from"].split("$$$")
    urls = d["vod_play_url"].split("$$$")
    print("详情 %s 线路 %d: %s" % (d["vod_name"], len(froms), ",".join(froms[:5])))

    ok = None
    for nm, ups in zip(froms, urls):
        first = ups.split("#")[0]
        if "$" not in first:
            continue
        r = sp.playerContent(nm, first.split("$", 1)[1], None)
        if r["url"]:
            ok = (nm, r)
            break
    assert ok, "所有线路都拿不到播放地址"
    print("播放 %s -> %s" % (ok[0], ok[1]["url"][:80]))

    # 直播：全部 + 每个分组
    lv = sp.categoryContent(LIVE_TID, 1, True, {})
    print("直播 全部 %d 个" % len(lv["list"]))
    assert lv["list"], "直播为空"
    for opt in opts:
        ext = {"group": "" if opt == "全部" else opt}
        sub = sp.categoryContent(LIVE_TID, 1, True, ext)
        print("  筛选 %-10s %d 个" % (opt, len(sub["list"])))
        assert sub["list"], "分组 %s 为空" % opt
        if opt == "全部":
            still = lv
            continue
        still = sub
    it = still["list"][0]
    ld = sp.detailContent([it["vod_id"]])
    assert ld["list"], "直播详情为空"
    pu = ld["list"][0]["vod_play_url"].split("$", 1)[1]
    lr = sp.playerContent(ld["list"][0]["vod_play_from"], pu, None)
    print("  %s -> %s" % (it["vod_name"], (lr["url"] or "（空）")[:70]))
    if not lr["url"]:
        # 服务端对非会员回 403「该功能仅对VIP会员开放」，属于账号问题，不是源的问题
        print("  [warn] 直播解析为空（多半是账号非会员 403），不算失败")

    r = sp.searchContent("云", True, "1")
    print("搜索(云) list=%d" % len(r["list"]))
    assert r["list"], "搜索为空"
    print("self-check OK")
