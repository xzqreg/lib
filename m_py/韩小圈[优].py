# -*- coding: utf-8 -*-
import base64, hashlib, json, random, re, string, sys, time, threading
from urllib.parse import quote as ue, unquote as ud, urlparse, urljoin, parse_qsl, urlencode, urlunparse
try:
    import requests as rq
except Exception:
    rq = None
# 安卓 4.x APK 内置 pycryptodome（import Crypto），桌面端可能装的是 Cryptodome
try:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import pad, unpad
except Exception:
    try:
        from Cryptodome.Cipher import AES
        from Cryptodome.Util.Padding import pad, unpad
    except Exception:
        AES = None

sys.path.append('..')
try:
    from base.spider import Spider as _BaseSpider
except Exception:
    class _BaseSpider(object):
        def getDependence(self):
            return []

        def getProxyUrl(self, local=True):
            return "http://127.0.0.1:9978/proxy?do=py"

        def searchContentPage(self, key, pg="1"):
            return self.searchContent(key, False, pg)

        def destroy(self):
            return None

# ========== 调试开关 ==========
DEBUG = False   # 出问题改 True

# ========== 常量 ==========
BASE = "https://hxqapi.hiyun.tv"
VOD_HOST = "https://voldn-ser01.51touxiang.com"
UA_H = "HanjuTV/6.9 (25128PNA1C; Android 17; Scale/2.00)"
UA_P = "tdc.8350"
REFERER = "https://www.hiyun.tv/"
J_K, K_IV = b"f349wghhe784tqwh", b"d3w8hf94fidk38lk"
O_K, P_IV = b"e2320a0c5c7320a9", b"cf99167f1f087475"
L_KEY = "34F9Q53w/HJW8E6Q"
M_KEY = "2E159Q/Z8979WckQ"
N_REF = "rSwCIIUMYCiHZXIVfgxlxylE9eGqfmwMg5V8mRSBB55vN8P3bNpXkUrv9MFhYOvm"
CHARS = "金李朴崔郑姜赵尹张韩吴申黄安宋柳车全高许洪文河南白权元徐蔡成罗裴朱"
CARRIERS = ["npHKizhZnQPBj4i_b07o", "MexJZ4EcjqR8Yn1uw_i3", "PIeNuuJuDVVutWUwycHi"]
U_CAT = {1: "韩剧", 2: "综艺", 3: "电影"}
PRIO = {1:10,31:20,2:30,4:40,38:50,34:51,35:52,36:53,20:54,18:55,5:56,
        39:60,22:61,3:70,9:71,21:72,13:80,15:81,12:82,7:83,10:84,16:85}
RANK_NAMES = ["日播榜","周播榜","月播榜","2026年榜","2025年榜","2024年榜","2023年榜",
              "2022年榜","2021年榜","2020年榜","2019年榜","热搜榜","热剧榜","高分榜",
              "口碑榜","好评榜","高甜榜","高虐榜","爱情榜","古言榜","悬疑榜","奇幻榜"]
RANK_X = [(1,0),(31,1),(2,2),(4,3),(38,4),(34,5),(35,6),(36,7),(20,8),(18,9),
          (5,10),(39,11),(22,12),(3,13),(9,14),(21,15),(13,16),(15,17),(12,18),
          (7,19),(10,20),(16,21)]
NAV = [("rank","排行榜"),("1","韩剧"),("2","综艺"),("3","电影"),("star","明星")]
CATS = {
    "1": [("全部","-1"),("青春校园","5"),("都市爱情","6"),("偶像恋爱","7"),("短篇网剧","8"),
          ("宫廷古装","9"),("科幻异能","10"),("优质动漫","83"),("奇幻穿越","11"),("律政检法","12"),
          ("警匪动作","13"),("恐怖惊悚","82"),("悬疑刑侦","14"),("情景喜剧","15"),("家庭情感","16"),
          ("职场医疗","17"),("虐恋情深","18"),("战争历史","80"),("特辑花絮","19"),("灾难","95"),
          ("剧情","96"),("成长治愈","98"),("轻喜剧","99"),("复仇爽剧","101"),("奇幻异能","64"),
          ("奇幻冒险","66")],
    "2": [("全部","-1"),("娱乐搞笑","20"),("真人秀","21"),("烧脑推理","24"),("脱口秀","29"),
          ("旅游冒险","22"),("地方美食","23"),("Idol团综","25"),("明星选秀","26"),("美妆频道","27"),
          ("音乐放送","28"),("好物推荐","84"),("颁奖大赏","30")],
    "3": [("全部","-1"),("剧情","31"),("爱情","32"),("伦理","33"),("动作","34"),("犯罪","35"),
          ("动画","77"),("恐怖","41"),("灾难","36"),("喜剧","37"),("奇幻","44"),("悬疑","40"),
          ("文艺","39"),("科幻","43"),("历史","38"),("战争","42"),("亲情","78"),("日本","79"),
          ("励志","97"),("谍战","102")],
}

def _md5(s): return hashlib.md5((s or "").encode()).hexdigest()
def _b64e(b): return base64.b64encode(b).decode()
def _b64d(s):
    s = s or ""; p = len(s) % 4
    return base64.b64decode(s + "=" * ((4 - p) % 4))
def _enc(k, iv, s):
    try: return _b64e(AES.new(k, AES.MODE_CBC, iv).encrypt(pad(s.encode(), 16)))
    except Exception: return ""
def _dec(data, k, iv):
    try: return unpad(AES.new(k, AES.MODE_CBC, iv).decrypt(data), 16)
    except Exception:
        try:
            o = AES.new(k, AES.MODE_CBC, iv).decrypt(data)
            i = len(o)
            while i and o[i-1] == 0: i -= 1
            return o[:i]
        except Exception: return b""
def _e(*ss):
    for s in ss:
        if s not in (None, "", "null"): return str(s)
    return ""
def _randh(n): return "".join(random.choice("0123456789abcdef") for _ in range(n))
def _randa(n): return "".join(random.choice(string.ascii_letters + string.digits) for _ in range(n))
def _url(s): return ue("" if s is None else str(s), safe="")

def _fix(u):
    if not u: return ""
    s = u.strip()
    if s.startswith("/m3u8/") or s.startswith("/video/"): s = VOD_HOST.rstrip("/") + s
    try:
        p = urlparse(s); path = p.path or ""; q = p.query or ""
        sch, host = "https", urlparse(VOD_HOST).hostname
        if p.hostname and "51touxiang.com" in p.hostname: host = urlparse(VOD_HOST).hostname
        elif p.hostname: sch, host = p.scheme or "https", p.hostname
        m = re.search(r"/m3u8/([A-Za-z0-9_]+)(?:\.m3u8)?", path)
        if m: return f"{sch}://{host}/m3u8/{m.group(1)}.m3u8" + (f"?{q}" if q else "")
        if re.search(r"/video/[A-Za-z0-9_]+\.mp4$", path):
            return f"{sch}://{host}{path}" + (f"?{q}" if q else "")
        if re.match(r"^[A-Za-z0-9_]{20,}$", s): return VOD_HOST.rstrip("/") + f"/m3u8/{s}.m3u8"
        if s.startswith("http") and (".m3u8" in s or ".mp4" in s):
            return f"{sch}://{host}{path}" + (f"?{q}" if q else "")
    except Exception: pass
    return s


class Spider(_BaseSpider):

    def __init__(self, query_params=None, t4_api=None, *args, **kwargs):
        # 壳的实例化方式不统一：Spider() / Spider(extend) / Spider(query_params, t4_api)
        try:
            super(Spider, self).__init__()
        except Exception:
            pass
        self._ext_arg = query_params if query_params else t4_api
        self.init("")

    def getDependence(self):
        """安卓 4 APK 已烧进 requests + pycryptodome，不让壳去 pip 装。"""
        return []

    def destroy(self):
        try:
            if getattr(self, "sess", None) is not None:
                self.sess.close()
        except Exception:
            pass
        return None

    @staticmethod
    def _safe_dict(v):
        if isinstance(v, dict):
            return v
        if isinstance(v, str) and v.strip():
            try:
                d = json.loads(v)
                return d if isinstance(d, dict) else {}
            except Exception:
                return {}
        return {}

    @staticmethod
    def _safe_list(v):
        if v is None:
            return []
        if isinstance(v, (list, tuple)):
            return list(v)
        if isinstance(v, str):
            s = v.strip()
            if s.startswith("["):
                try:
                    d = json.loads(s)
                    if isinstance(d, list):
                        return d
                except Exception:
                    pass
            return [s] if s else []
        return [str(v)]

    def init(self, extend=""):
        self.debug = DEBUG
        self.sess = rq.Session()
        try:
            self.sess.verify = False
        except Exception:
            pass
        self._tls = threading.local()
        self.base = BASE
        self.uid = _randa(20)
        self.said = _randh(16)
        self.oa = _randh(16)
        self.g = _md5(self.uid)
        self.f = _enc(J_K, K_IV, self.uid)
        self.it = int(time.time() * 1000) - 1209600000
        self.refer = N_REF
        self.rpc = ""
        self.tk = ""
        self.tuid = ""
        self.sq = "10"
        self.use_proxy = True       # ★ 默认开代理，走 m3u8 重写
        self.split = True
        self.q = list(CARRIERS)
        self.cache = {}
        self._proxy = ""            # extend 注入；空则由 getProxyUrl()/默认 do=py 兜底
        self._last_diag = {}
        self._read_ext(extend)
        self._log(f"INIT uid={self.uid[:8]} proxy={self.use_proxy} proxy_url={self._proxy[:30]}")

    
    def _log(self, msg):
        if not self.debug: return
        try: print(f"[HXQ] {msg}", flush=True)
        except Exception: pass

    def getName(self):
        return "韩小圈"

    def isVideoFormat(self, url):
        s = (url or "").lower()
        if any(x in s for x in ("type=hls", "type=m3u8", "type=mp4list")): return False
        return ".m3u8" in s or ".mp4" in s

    def manualVideoCheck(self):
        return False

    def _read_ext(self, ext):
        if isinstance(ext, dict):
            o = ext
        else:
            ext = (ext or "").strip()
            if not ext.startswith("{"): return
            try: o = json.loads(ext)
            except Exception: return
        if not isinstance(o, dict): return
        if o.get("uid"):
            self.uid = o["uid"]; self.g = _md5(self.uid); self.f = _enc(J_K, K_IV, self.uid)
        if o.get("said"): self.said = o["said"]
        if o.get("refer"): self.refer = o["refer"]
        if o.get("rpc"): self.rpc = re.sub(r"/+$", "", o["rpc"])
        self.tk = _e(o.get("auth-token"), o.get("auth_token"))
        self.tuid = _e(o.get("auth-uid"), o.get("auth_uid"))
        if "use_proxy" in o:
            v = str(o["use_proxy"])
            self.use_proxy = v not in ("0", "false", "False")
        if "split_parts" in o:
            self.split = str(o["split_parts"]) not in ("0", "false")
        if o.get("sq"): self.sq = o["sq"]
        if o.get("proxy"): self._proxy = o["proxy"]

    # ---------- 请求 ----------
    def _hd(self):
        return {"vc": "a_8350", "vn": "6.9", "ch": "qq", "app": "hj",
                "User-Agent": UA_H, "Accept-Encoding": "gzip",
                "Connection": "Keep-Alive", "Referer": REFERER}

    def _sign_hd(self):
        payload = ('{"emu":0,"ou":0,"it":%d,"iit":%d,"bs":0,"uid":"%s","pc":0,"tm":81,'
                   '"d8m":"0,0,0,0,0,0,0,4","md":"25128PNA1C","maker":"Xiaomi","osv":"17",'
                   '"br":95,"rpc":0,"scc":2,"plc":6,"toc":19,"tsc":10,"ts":%d,"pa":1,'
                   '"crec":0,"nw":2,"px":"0","isp":"","ai":"%s","oa":"%s","dpc":0,"dsc":0,'
                   '"qpc":0,"apad":0,"pk":"com.babycloud.hanju"}'
                   % (self.it, self.it, self.uid, int(time.time()*1000), self.said, self.oa))
        sign = _enc(self.g[:16].encode(), self.g[16:32].encode(), payload)
        h = self._hd(); h["said"] = self.said; h["uk"] = self.f; h["sign"] = sign
        if self.tk: h["auth-token"] = self.tk
        if self.tuid: h["auth-uid"] = self.tuid
        return h

    def _get(self, path, signed=False, decrypt=False):
        try:
            h = self._sign_hd() if signed else self._hd()
            if signed:
                try: self.sess.get(self.base + "/api/common/configs",
                                    headers=self._sign_hd(), timeout=10)
                except Exception: pass
            self._log(f"GET {path[:80]} signed={signed} dec={decrypt}")
            r = self.sess.get(self.base + path, headers=h, timeout=15)
            if not r.text: return {}
            obj = r.json()
            if decrypt and isinstance(obj.get("data"), str):
                return self._dec(obj)
            return obj
        except Exception as ex:
            self._log(f"GET failed: {ex}")
            return {}

    def _dec(self, obj):
        try:
            data = obj.get("data", "")
            if not data: return obj
            key = obj.get("key", "")
            if not key:
                ts = obj.get("ts")
                if ts: key = _md5(self.uid + str(ts))
            if not key: return obj
            kk = _md5(key + L_KEY)
            plain = _dec(_b64d(data), kk[:16].encode(),
                         kk[16:32].encode()).decode("utf-8", "ignore")
            return json.loads(re.sub(r"[\x00-\x1f\x7f-\x9f]", "", plain))
        except Exception as ex:
            self._log(f"decrypt failed: {ex}")
            return obj

    def _remote(self, method, obj):
        if not self.rpc: return ""
        try:
            r = self.sess.post(self.rpc + "/" + method, data=json.dumps(obj),
                               headers=self._hd(), timeout=15)
            j = r.json()
            return _e(j.get("result"), j.get("data"))
        except Exception:
            return ""

    # ---------- 解析 ----------
    @staticmethod
    def _pic(o):
        if not o: return ""
        img = o.get("image") if isinstance(o.get("image"), dict) else None
        if img:
            for k in ("thumb", "poster", "url"):
                if img.get(k): return img[k]
        for k in ("thumb", "poster", "posterThumb", "pic"):
            if o.get(k): return o[k]
        return ""

    @staticmethod
    def _remark(o):
        if not o: return ""
        p = []
        if o.get("category") in U_CAT: p.append(U_CAT[o["category"]])
        c = o.get("count") or o.get("lastSerialNo") or o.get("totalEpisode")
        if c not in (None, "", "null"): p.append(f"{c}集")
        if "isFinished" in o: p.append("完结" if o["isFinished"] else "更新中")
        s = _e(o.get("score"), o.get("rankScore"))
        if s: p.append(s)
        return " · ".join(p)

    @staticmethod
    def _vod(o):
        if not o: return None
        sid = _e(o.get("sid"), o.get("seriesId"), o.get("id"))
        name = _e(o.get("name"), o.get("title"))
        if not sid or not name: return None
        t = 0
        for k in ("updateTime", "publishTime"):
            try:
                t = int(str(o.get(k) or 0))
                if t: break
            except Exception: pass
        return {"a": sid, "b": name, "c": Spider._pic(o), "d": Spider._remark(o), "e": t}

    @staticmethod
    def _star(o):
        if not o: return None
        sid = o.get("sid") if "sid" in o else o.get("id", "")
        name = (o.get("name") or "").strip()
        if not sid or not name: return None
        try: fans = int(str(o.get("fansCount")))
        except Exception: fans = 0
        try: rank = int(str(o.get("rank")))
        except Exception: rank = 2**31 - 1
        return {"a": f"star|{sid}|{name}", "b": name,
                "c": _e(o.get("thumb"), Spider._pic(o)),
                "d": f"粉丝 {fans}" if fans else "明星", "f": fans, "g": rank}

    @staticmethod
    def _to_tv(v):
        return {"vod_id": v["a"], "vod_name": v["b"],
                "vod_pic": v["c"], "vod_remarks": v["d"]}

    # ---------- 榜单 ----------
    def _ranks(self):
        if "ranks" in self.cache: return self.cache["ranks"]
        out = []
        try:
            arr = self._get("/api/series/rank").get("rankings") or []
            for i, o in enumerate(arr):
                if o and "rid" in o: out.append([o["rid"], i])
        except Exception: pass
        if not out: out = [[r, i] for i, (r, _) in enumerate(RANK_X)]
        out.sort(key=lambda x: (PRIO.get(x[0], 100), -x[0]))
        self.cache["ranks"] = out
        return out

    def _rank_filter(self):
        arr = [{"n": "全部", "v": "-1"}]
        for rid, _ in self._ranks():
            name = next((RANK_NAMES[i] for r, i in RANK_X if r == rid), f"榜{rid}")
            arr.append({"n": name, "v": str(rid)})
        return arr

    def _filter(self, stype):
        cats = CATS.get(stype, [("全部", "-1")])
        years = [("全部","-1"),("2026","2026"),("2025","2025"),("2024","2024"),("2023","2023"),
                 ("2022","2022"),("2021","2021"),("2020","2020"),("2015-2019","2015-2019"),("更早","1-2014")]
        return [
            {"key": "cid", "name": "类型", "value": [{"n": a, "v": b} for a, b in cats]},
            {"key": "sort", "name": "排序", "value": [{"n": "最新", "v": "new"},
                                                    {"n": "最热", "v": "hot"},
                                                    {"n": "好评", "v": "score"}]},
            {"key": "year", "name": "年份", "value": [{"n": a, "v": b} for a, b in years]},
        ]

    def _star_filter(self):
        a = [{"n": "热门明星", "v": "hot"}, {"n": "人气明星", "v": "rank"}]
        for c in CHARS: a.append({"n": c, "v": f"name:{c}"})
        return {"key": "smode", "name": "筛选", "value": a}

    # ---------- 分类 ----------
    def _cate_page(self, page, stype, cid, sort, year):
        sb = f"stype={_url(stype)}&sort={_url(sort)}&page={max(1, page)}"
        hy = year not in ("", "-1", "None", "全部")
        hc = cid not in ("", "-1", "None", "全部")
        if hy:
            sb += f"&year={_url(year)}"
            if hc: sb += f"&cate={_url(cid)}"
        elif hc:
            sb += f"&cid={_url(cid)}"
        arr = self._get(f"/api/series/cate?{sb}").get("seriesList") or []
        items = [self._vod(o) for o in arr if self._vod(o)]
        return items, len(arr) >= 12

    def _cate_all(self, stype, cid, sort, year):
        ck = f"ca|{stype}|{cid}|{sort}|{year}"
        if ck in self.cache: return list(self.cache[ck])
        acc, seen, miss, page = [], set(), 0, 1
        while page <= 60:
            items, more = self._cate_page(page, stype, cid, sort, year)
            new = 0
            for v in items:
                if v["a"] not in seen: seen.add(v["a"]); acc.append(v); new += 1
            miss = miss + 1 if (not items or not new) else 0
            if miss >= 1 or not more: break
            page += 1
        if sort == "new": acc.sort(key=lambda v: -v["e"])
        self.cache[ck] = list(acc)
        return acc

    def _cate_merge(self, stype, sort, year):
        ck = f"cm|{stype}|{sort}|{year}"
        if ck in self.cache: return list(self.cache[ck])
        first = self._cate_all(stype, "-1", sort, year)
        if first:
            self.cache[ck] = list(first)
            return first
        valid = [c for c in CATS.get(stype, [("全部", "-1")]) if c[1] not in ("-1", "", "全部")]
        chunks = []
        for _, cid in (valid or [("全部", "-1")]):
            try: chunks.append(self._cate_all(stype, cid, sort, year))
            except Exception: pass
        seen = {}
        for lst in chunks:
            for v in lst:
                if v["a"] not in seen or v["e"] >= seen[v["a"]]["e"]: seen[v["a"]] = v
        merged = sorted(seen.values(), key=lambda v: -v["e"])
        self.cache[ck] = list(merged)
        return merged

    def _rank_all(self, rid):
        ck = f"rk|{rid}"
        if ck in self.cache: return list(self.cache[ck])
        acc, seen, page = [], set(), 1
        while page <= 20:
            obj = self._get(f"/api/series/rank?rid={_url(rid)}&page={page}")
            arr = obj.get("seriesList") or []
            items = [self._vod(o) for o in arr if self._vod(o)]
            new = 0
            for v in items:
                if v["a"] not in seen: seen.add(v["a"]); acc.append(v); new += 1
            more = bool(obj.get("more")) or len(arr) >= 8
            if not items or not new or not more: break
            page += 1
        self.cache[ck] = list(acc)
        return acc

    def _all_ranks(self):
        if "allr" in self.cache: return list(self.cache["allr"])
        chunks = []
        for rid, _ in self._ranks():
            try: chunks.append(self._rank_all(str(rid)))
            except Exception: pass
        seen = {}
        for lst in chunks:
            for v in lst:
                if v["a"] not in seen or v["e"] >= seen[v["a"]]["e"]: seen[v["a"]] = v
        merged = sorted(seen.values(), key=lambda v: -v["e"])
        self.cache["allr"] = list(merged)
        return merged

    def _updating(self, page, size):
        ordered = {}
        for stype in ("1", "2", "3"):
            for i in range(1, 4):
                obj = self._get(f"/api/series/cate?stype={stype}&sort=new&page={i}")
                arr = obj.get("seriesList") or []
                for o in arr:
                    if o and o.get("isFinished") is False:
                        sid = o.get("sid", "")
                        if sid and sid not in ordered: ordered[sid] = o
                if not obj.get("more"): break
        lst = list(ordered.values())
        lst.sort(key=lambda o: -(int(str(o.get("updateTime") or o.get("publishTime") or 0) or 0)))
        s = (page-1)*size; e = s + size
        return [self._vod(o) for o in lst[s:e] if self._vod(o)], e < len(lst)

    # ---------- 搜索/明星 ----------
    def _search_api(self, page, kw, sref="search_input"):
        return self._get(f"/api/search/s5?k={_url((kw or '').strip())}"
                         f"&srefer={_url(sref or 'search_input')}&type=0&page={page}", True, True)

    def _star_search(self, page, name):
        obj = self._search_api(page, name or "金", "star")
        arr = obj.get("starList") or []
        items = [self._star(o) for o in arr if self._star(o)]
        return items, bool(obj.get("more")) or len(arr) >= 15

    def _star_rank(self, page, mode):
        cache = self.cache.get(f"st_{mode}")
        if cache is None:
            m = {}
            for c in CHARS[:16]:
                try:
                    arr = self._search_api(1, c, "star").get("starList") or []
                    for o in arr:
                        v = self._star(o)
                        if v and (v["a"] not in m or v["f"] > m[v["a"]]["f"]): m[v["a"]] = v
                except Exception: pass
            lst = list(m.values())
            if mode == "rank": lst.sort(key=lambda v: (v["g"], -v["f"]))
            else: lst.sort(key=lambda v: (-v["f"], v["g"]))
            self.cache[f"st_{mode}"] = lst
            cache = lst
        s = (page-1)*20; e = s + 20
        return cache[s:e], e < len(cache)

    # ---------- 详情 ----------
    def _detail_simple(self, sid):
        return self._get(f"/api/series/detail?sid={_url(sid)}").get("series") or {}

    def _detail_normal(self, sid):
        try:
            return self._get(f"/api/series2/detail/normal?sid={_url(sid)}&refer={_url(self.refer)}",
                             True, True)
        except Exception:
            return {}

    def _buckets(self, sid):
        obj = self._detail_normal(sid)
        out, seen = [], set()
        for b in (obj.get("buckets") or []):
            if not b: continue
            s = (b.get("sid") or "").strip()
            if not s or s in seen: continue
            seen.add(s)
            t = re.sub(r"[$#]+", " ", (b.get("title") or "正片").strip()).strip() or "正片"
            out.append({"sid": s, "title": t})
        if not out: out.append({"sid": sid, "title": "正片"})
        return out, obj

    def _episodes(self, sid, dobj=None):
        dobj = dobj or {}
        arr = dobj.get("playItems")
        if arr is None:
            arr = self._detail_normal(sid).get("playItems") or []
        if not arr:
            try: arr = self._get(f"/api/series2/episodes?sid={_url(sid)}", True, True).get("playItems") or []
            except Exception: arr = []
        out = []
        for i, o in enumerate(arr):
            if not o: continue
            pid = _e(o.get("pid"), o.get("programId"), o.get("id"))
            if not pid: continue
            no = i + 1
            for k in ("serialNo", "sort"):
                try:
                    if o.get(k) is not None: no = int(str(o.get(k))); break
                except Exception: pass
            perm = o.get("permission") or {}
            out.append({"a": pid, "b": no, "c": _e(o.get("title"), o.get("name")),
                        "d": (perm.get("allowPlay", 1) == 0) or (perm.get("type") == 101)})
        out.sort(key=lambda e: e["b"])
        return out

    def _play_str(self, eps):
        if not eps: return ""
        items = []
        for ep in eps:
            no = ep["b"] if ep["b"] > 0 else 1
            t = re.sub(r"[$#]+", " ", ep["c"] or "").strip()
            pid = ep["a"] or ""
            lab = f"第{no}集" + (f" {t}" if t else "")
            items.append(f"{lab}${pid}")
        return "#".join(items)

    # ---------- 播放 ----------
    def _ep_detail(self, pid):
        obj = self._get(f"/api/series2/episode/detail?pid={_url(pid)}"
                        f"&refer={_url(self.refer)}", True, True)
        pi = obj.get("playItem") or {}
        arr = pi.get("sources") or []
        first = arr[0] if arr and isinstance(arr[0], dict) else {}
        scid = first.get("scid", "")
        self._log(f"EPDETAIL pid={pid} scid={scid} src={len(arr)}")
        return scid, ""

    def _sign_req(self, pid, scid):
        uuid = _randa(32); ts = int(time.time())
        kv = {"t": str(ts), "dt": "android", "version": "6.9", "uuid": uuid,
              "pid": pid, "scid": scid, "re": "1", "sq": self.sq or "10",
              "udid": self.g or _md5(self.uid)}
        order = ["t", "dt", "version", "uuid", "udid", "pid", "scid", "re", "sq"]
        qs = "&".join(f"{k}={kv[k]}" for k in order)
        sign = self._remote("sign", {"qs": qs, "uid": self.uid, "said": self.said})
        if not sign:
            parsed = dict(parse_qsl(qs))
            keys = sorted([k for k in parsed if k != "sign"], reverse=True)
            sign = _md5("".join(f"&{k}={parsed[k]}" for k in keys) + "&" + M_KEY)
        if not sign: return None, -1
        url = (f"{self.base}/api/series/rslvV4?t={ts}&dt=android&version=6.9&uuid={uuid}"
               f"&pid={_url(pid)}&scid={_url(scid)}&re=1"
               + (f"&sq={_url(self.sq)}" if self.sq else "")
               + f"&sign={_url(sign)}")
        try:
            r = self.sess.get(url, headers=self._sign_hd(), timeout=15)
            if not r.text: return None, -1
            obj = r.json(); code = obj.get("rescode", -1)
            self._log(f"SIGN rescode={code}")
            return (obj, 0) if code == 0 else (None, code)
        except Exception as ex:
            self._log(f"SIGN ex: {ex}")
            return None, -1

    def _parse_play(self, obj):
        if not obj: return []
        out, seen = [], set()
        for item in (obj.get("datas") or []):
            if not item: continue
            data = item.get("data", "")
            if not data: continue
            smid = self.g or _md5(self.uid)
            urls = set()
            if self.rpc:
                try:
                    txt = self._remote("dec", {"data": data, "extra": smid,
                                               "smid": smid, "uid": self.uid})
                    if txt:
                        for u in self._extract(txt.strip()): urls.add(u)
                except Exception: pass
            try:
                kk = _md5(smid + L_KEY)
                txt = _dec(_b64d(data), kk[:16].encode(),
                           kk[16:32].encode()).decode("utf-8", "ignore").strip()
                for u in self._extract(txt): urls.add(u)
            except Exception: pass
            for u in urls:
                key = u.split("?", 1)[0]
                if key not in seen:
                    seen.add(key)
                    out.append(u)
        out.sort(key=lambda x: 0 if "?" in x else 1)
        self._log(f"parsed={len(out)}")
        return out

    @staticmethod
    def _extract(text):
        try:
            o = json.loads(text)
            for k in ("playUrl", "url", "page", "m3u8"):
                if o.get(k):
                    return [_fix(o[k])]
        except Exception:
            pass
        m = re.search(r"https?://[^\s\"']+/(?:m3u8|video)/[A-Za-z0-9_]+(?:\.m3u8|\.mp4)?", text)
        if m:
            return [_fix(m.group(0))]
        m2 = re.search(r"/m3u8/([A-Za-z0-9_]{20,})(?:\.m3u8)?", text)
        if m2:
            return [VOD_HOST.rstrip("/") + f"/m3u8/{m2.group(1)}.m3u8"]
        return []

    def _ep_urls(self, pid, quick=False):
        self._last_diag = {}
        if not pid or pid.startswith("ep_"):
            self._last_diag = {"err": "empty pid"}
            return []
        ck = f"ep|{pid}"
        if ck in self.cache: return list(self.cache[ck])
        try: scid, _ = self._ep_detail(pid)
        except Exception as ex:
            self._last_diag = {"err": f"ep_detail ex: {ex}"}
            return []
        self._last_diag = {"pid": pid, "scid": scid}
        if not scid:
            self._last_diag["err"] = "no scid"
            return []
        obj, code = self._sign_req(pid, scid)
        self._last_diag["rescode"] = code
        res = self._parse_play(obj)
        self._last_diag["parsed"] = len(res)
        if res:
            self.cache[ck] = list(res)
            return res
        if code == 10401 or obj is None:
            cands = [c for c in self.q if c and c != pid]
            for c in (cands[:2] if quick else cands):
                o2, c2 = self._sign_req(c, scid)
                r2 = self._parse_play(o2)
                if r2:
                    self._last_diag["via_carrier"] = c
                    self.cache[ck] = list(r2); return r2
                if quick: break
        self._last_diag["err"] = "no url extracted"
        return []

    # ================= 标准接口 =================

    def homeContent(self, filter=False):
        classes = [{"type_id": t, "type_name": n} for t, n in NAV]
        filters = {
            "rank": [{"key": "rid", "name": "榜单", "value": self._rank_filter()}],
            "1": self._filter("1"),
            "2": self._filter("2"),
            "3": self._filter("3"),
            "star": [self._star_filter()],
        }
        return {"class": classes, "filters": filters}

    def homeVideoContent(self):
        final, seen = [], set()
        def add(label, lst):
            for v in (lst or []):
                if not v or not v["a"] or v["a"] in seen: continue
                seen.add(v["a"])
                v2 = dict(v)
                v2["d"] = label if not (v["d"] or "").strip() else f"{label} · {v['d']}"
                final.append(v2)
                if len(final) >= 48: return
        try:
            obj = self._get("/api/series/index?offset=0")
            arr = obj.get("seriesList") or []
            add("精选", [self._vod(o) for o in arr if self._vod(o)])
        except Exception: pass
        try: add("热门推荐", self._cate_page(1, "1", "-1", "hot", "-1")[0] +
                             self._cate_page(2, "1", "-1", "hot", "-1")[0])
        except Exception: pass
        try: add("新剧速递", self._cate_page(1, "1", "-1", "new", "-1")[0] +
                             self._cate_page(2, "1", "-1", "new", "-1")[0])
        except Exception: pass
        try: add("热播综艺", self._cate_page(1, "2", "-1", "hot", "-1")[0])
        except Exception: pass
        try: add("追剧不能停", self._updating(1, 16)[0])
        except Exception: pass
        return {"list": [self._to_tv(v) for v in final]}

    def categoryContent(self, tid, pg=1, filter=False, extend=None):
        try: page = max(1, int(str(pg).strip() or 1))
        except Exception: page = 1
        tid = (tid or "1").strip()
        ext = self._safe_dict(extend)
        if tid == "new": tid, ext["sort"] = "1", ext.get("sort", "new")
        elif tid in ("variety", "热播综艺"): tid, ext["sort"] = "2", ext.get("sort", "hot")
        elif tid in ("c1", "精选", "热门推荐", "jx"): tid, ext["sort"] = "1", ext.get("sort", "hot")
        elif tid == "c2": tid = "2"
        elif tid == "c3": tid = "3"
        elif tid == "新剧速递": tid, ext["sort"] = "1", ext.get("sort", "new")
        elif tid == "追剧不能停": tid = "updating"

        if tid == "updating":
            items, more = self._updating(page, 20)
            return self._pack(items, page, 20, more)
        if tid == "star":
            mode = _e(ext.get("smode"), ext.get("letter"), "hot").strip()
            if mode.startswith("name:"):
                items, more = self._star_search(page, mode[5:] or CHARS[0])
            elif mode in CHARS:
                items, more = self._star_search(page, mode)
            else:
                items, more = self._star_rank(page, "rank" if mode in ("rank", "人气", "人气明星") else "hot")
            return self._pack(items, page, 20, more)
        if tid == "rank":
            rid = _e(ext.get("rid"), "-1").strip()
            lst = self._rank_all(rid) if rid not in ("", "-1", "全部", "all") else self._all_ranks()
            s = (page-1)*24; e = s + 24
            return self._pack(lst[s:e], page, 24, e < len(lst), total=len(lst))
        if tid not in ("1", "2", "3"):
            lst = self._cate_merge("1", "new", "-1")
            s = (page-1)*24; e = s + 24
            return self._pack(lst[s:e], page, 24, e < len(lst), total=len(lst))

        cid  = (ext.get("cid") or ext.get("cate") or "-1").strip()
        sort = _e(ext.get("sort"), "new").strip()
        year = _e(ext.get("year"), "-1").strip()
        lst = self._cate_all(tid, cid, sort, year) if cid not in ("", "-1", "全部", "all") \
              else self._cate_merge(tid, sort, year)
        if sort == "new": lst = sorted(lst, key=lambda v: -v["e"])
        s = (page-1)*24; e = s + 24
        return self._pack(lst[s:e], page, 24, e < len(lst), total=len(lst))

    def searchContentPage(self, *args, **kwargs):
        key = args[0] if len(args) > 0 else kwargs.get("key", "")
        quick = False
        pg = "1"
        if len(args) >= 3:
            quick, pg = args[1], args[2]
        elif len(args) == 2:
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

    def searchContent(self, key="", quick=False, pg=1):
        try: page = max(1, int(str(pg).strip() or 1))
        except Exception: page = 1
        key = (key or "").strip()
        if not key: return self._pack([], page, 20, False)
        obj = self._search_api(page, key, "search_input")
        series = obj.get("seriesList") or (obj.get("seriesData") or {}).get("seriesList") or []
        items = [self._vod(o) for o in series if self._vod(o)]
        stars = []
        for o in (obj.get("starList") or []):
            v = self._star(o)
            if v:
                if not (v["d"] or "").startswith("明星"): v["d"] = "明星 · " + v["d"]
                stars.append(v)
        merged = (stars + items) if (page == 1 and stars) else (items + stars)
        seen, out = set(), []
        for v in merged:
            if v["a"] not in seen: seen.add(v["a"]); out.append(v)
        more = bool(obj.get("more")) or len(series) >= 15
        return self._pack(out, page, 20, more)

    def detailContent(self, ids=None):
        try:
            ids = self._safe_list(ids)
            if not ids: return {"list": []}
            vid = str(ids[0]).strip()
            if not vid: return {"list": []}
            if vid.startswith("star|"): return self._star_detail(vid)
            d = self._detail_simple(vid)
            if not d: return {"list": []}
            name = _e(d.get("name"), vid)
            pic = self._pic(d)
            rmk = self._remark(d)
            intro = re.sub(r"<[^>]+>", "", _e(d.get("intro"), d.get("shorthand")) or "")
            crew = d.get("crew", "")
            year = self._fmt_year(d.get("publishTime"))
            buckets, detail_normal = self._buckets(vid)
            dn_items = detail_normal.get("playItems") or []
            froms, urls, cnts = [], [], []
            for b in buckets:
                dobj = {"playItems": dn_items} if vid == b["sid"] and dn_items else None
                eps = self._episodes(b["sid"], dobj)
                s = self._play_str(eps)
                if s:
                    froms.append(b["title"]); urls.append(s)
                    cnts.append(f"{b['title']}{len(eps)}集")
            if not froms:
                froms = ["正片"]
                n = int(d.get("count") or 0)
                urls = ["#".join(f"第{i}集$ep_{i}" for i in range(1, n+1))] if n > 0 \
                       else [re.sub(r"[$#]+", " ", name).strip() + "$"]
            if len(cnts) > 1: rmk = " · ".join([rmk, " / ".join(cnts)])
            vod = {
                "vod_id": vid, "vod_name": name, "vod_pic": pic, "vod_remarks": rmk,
                "vod_year": year, "vod_area": crew, "vod_content": intro,
                "vod_play_from": "$$$".join(froms),
                "vod_play_url": "$$$".join(urls),
            }
            return {"list": [vod]}
        except Exception as ex:
            self._log(f"detailContent ex: {ex}")
            return {"list": []}

    def _star_detail(self, vid):
        parts = vid.split("|", 2)
        sid = parts[1] if len(parts) > 1 else ""
        name = parts[2] if len(parts) > 2 else ""
        obj = self._search_api(1, name or sid, "star")
        arr = obj.get("starList") or []
        thumb, fans = "", ""
        for o in arr:
            if not o: continue
            if str(o.get("sid")) == sid or name == o.get("name"):
                thumb = o.get("thumb", ""); fans = o.get("fansCount", "")
                name = _e(o.get("name"), name); break
        if not thumb and arr: thumb = (arr[0] or {}).get("thumb", "")
        series = obj.get("seriesList") or []
        froms, urls, titles, pids = [], [], [], []
        for o in series[:6]:
            if not o: continue
            s_sid = o.get("sid", ""); s_name = (o.get("name") or "").strip()
            if not s_sid or not s_name: continue
            eps = self._episodes(s_sid)
            if not eps: continue
            sn = re.sub(r"[$#]+", " ", s_name).strip() or s_name
            titles.append(sn); pieces = []
            for e in eps:
                lab = f"[{sn}]第{e['b']}集"
                if e["c"]:
                    t = re.sub(r"[$#]+", " ", e["c"]).strip()
                    if t: lab += " " + t
                pieces.append(f"{lab}${e['a']}")
                if not e["d"]: pids.append(e["a"])
            if pieces: froms.append(sn); urls.append("#".join(pieces))
        if pids:
            self.q = list(dict.fromkeys(pids + [c for c in self.q if c not in pids]))
        try: fans = f"粉丝 {int(fans)}" if fans else "明星"
        except Exception: fans = fans or "明星"
        if titles: fans = f"{fans} · {len(titles)}部可播"
        if not urls:
            urls = ["暂无直链，请搜索剧名$"]
            content = f"韩小圈明星 · {name}\n" + " / ".join(o.get("name", "") for o in series[:15] if o)
        else:
            content = f"韩小圈明星 · {name}\n作品：" + "、".join(titles)
        vod = {
            "vod_id": vid, "vod_name": name or vid, "vod_pic": thumb,
            "vod_remarks": fans, "vod_area": name, "vod_content": content,
            "vod_play_from": "$$$".join(froms) if froms else "韩小圈",
            "vod_play_url": "$$$".join(urls),
        }
        return {"list": [vod]}

    def playerContent(self, flag="", id="", vipFlags=None):
        hdr = {"User-Agent": UA_P, "Accept": "*/*", "Referer": REFERER}
        try:
            pid = (id or "").strip()
            if pid.startswith(("http://", "https://")):
                return {"parse": 0, "url": pid, "header": hdr}
            if "|" in pid: pid = pid.rsplit("|", 1)[-1].strip()
            if "$" in pid: pid = pid.rsplit("$", 1)[-1].strip()
            idx = None
            if "~~" in pid:
                pid, s = pid.rsplit("~~", 1)
                try: idx = int(s)
                except Exception: idx = 0
            urls = self._ep_urls(pid, False)
            if not urls:
                diag = getattr(self, "_last_diag", {})
                self._log(f"play fail diag={diag}")
                return {"parse": 0, "url": "", "header": hdr,
                        "msg": "解析失败 " + json.dumps(diag, ensure_ascii=False)}
            # 多地址时和可播放的 dr3 源一致：直接取第一条，不再返回空 url 的 playUrl 列表
            if idx is not None:
                if idx < 0 or idx >= len(urls): idx = min(max(idx, 0), len(urls)-1)
                u = urls[idx]
            else:
                u = urls[0]
            # ★ 代理模式：m3u8 走本地 do=py 代理，分片也走代理
            if self.use_proxy and self._is_hls(u):
                u = self._build_proxy(u, "hls")
            self._log(f"player -> {u[:120]}")
            return {"parse": 0, "url": u, "header": hdr}
        except Exception as ex:
            self._log(f"playerContent ex: {ex}")
            return {"parse": 0, "url": "", "header": hdr}

    def _qs_dict(self, s):
        out = {}
        s = (s or "").strip().lstrip("?")
        for kv in s.split("&"):
            if not kv:
                continue
            if "=" in kv:
                k, v = kv.split("=", 1)
                out[ud(k)] = ud(v)
            else:
                out[ud(kv)] = ""
        return out

    def _decode_proxy_url(self, raw):
        if raw is None:
            return ""
        s = str(raw).strip()
        if not s:
            return ""
        cands = [s]
        try:
            cands.append(ud(s))
        except Exception:
            pass
        for c in cands:
            c = c.strip()
            if not c:
                continue
            if c.startswith("http://") or c.startswith("https://") or c.startswith("["):
                return c
            try:
                pad_n = (4 - len(c) % 4) % 4
                d = base64.b64decode(c + "=" * pad_n).decode("utf-8", "ignore")
                if d.startswith("http://") or d.startswith("https://") or d.startswith("["):
                    return d
                try:
                    d2 = ud(d)
                    if d2.startswith("http://") or d2.startswith("https://") or d2.startswith("["):
                        return d2
                except Exception:
                    pass
            except Exception:
                pass
        return s

    def localProxy(self, param):
        """本地 PY 代理（do=py 调用）：拉 m3u8 并把分片/子表/密钥全部改写走本代理。"""
        try:
            p = param
            if isinstance(p, str):
                s = p.strip()
                if s.startswith("{"):
                    try:
                        p = json.loads(s)
                    except Exception:
                        p = {}
                else:
                    p = self._qs_dict(s)
            if not isinstance(p, dict):
                p = {}
            tv = p.get("type")
            if isinstance(tv, (list, tuple)):
                tv = tv[0] if tv else ""
            tv2 = p.get("_type") or tv
            if isinstance(tv2, (list, tuple)):
                tv2 = tv2[0] if tv2 else ""
            t = str(tv2 or "").lower()
            raw = p.get("url") or p.get("u") or ""
            if isinstance(raw, (list, tuple)):
                raw = raw[0] if raw else ""
            u = self._decode_proxy_url(raw)
            if not u:
                return [400, "text/plain", "bad url"]

            # mp4list 合成（列表里的地址同样走代理，保证带 header）
            if t in ("mp4list", "plist"):
                try:
                    arr = json.loads(u)
                except Exception:
                    arr = []
                if not arr:
                    return [400, "text/plain", "bad mp4 list"]
                lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-PLAYLIST-TYPE:VOD",
                         "#EXT-X-TARGETDURATION:600", "#EXT-X-MEDIA-SEQUENCE:0"]
                for it in arr:
                    s = str(it).strip()
                    if not s:
                        continue
                    if s.startswith("http"):
                        s = self._build_proxy(s, "hls" if ".m3u8" in s.lower() else "ts")
                    lines += ["#EXTINF:600,", s]
                lines.append("#EXT-X-ENDLIST")
                return [200, "application/vnd.apple.mpegurl", "\n".join(lines)]

            # 不能用 _fix：它会把 /m3u8/token/xxx.ts 误改成 .m3u8
            if u.startswith("//"):
                u = "https:" + u
            elif u.startswith("/"):
                u = VOD_HOST.rstrip("/") + u
            if not u.startswith("http"):
                return [400, "text/plain", "bad url"]

            headers = {"User-Agent": UA_P, "Accept": "*/*", "Accept-Encoding": "identity", "Referer": REFERER}
            r = None
            data = b""
            last_err = None
            for attempt in (0, 1):
                try:
                    sess = self._proxy_sess(fresh=(attempt > 0))
                    r = sess.get(u, headers=headers, timeout=(5, 30))
                    data = r.content or b""
                    if data:
                        break
                except Exception as e:
                    last_err = e
                    self._log(f"proxy fetch attempt {attempt + 1} ex: {e}")
            if not data:
                if last_err is not None:
                    return [503, "text/plain", "fetch failed"]
                return [503, "text/plain", "empty response"]
            path_lower = u.lower().split("?", 1)[0]

            # m3u8：改写分片/子表/密钥地址（dr3 同款：返回文本，分片继承 m3u8 查询串）
            if data[:7] == b"#EXTM3U" or t in ("hls", "m3u8") and data[:7] == b"#EXTM3U":
                txt = data.decode("utf-8", "ignore")
                new_txt = self._rewrite(txt, u)
                return [200, "application/vnd.apple.mpegurl", new_txt]
            # 二进制（ts 分片 / key / mp4）：base64 + 第5项 1，壳端按内容解码
            if path_lower.endswith(".mp4") or "/video/" in path_lower or data[4:8] == b"ftyp":
                mime = "video/mp4"
            elif path_lower.endswith(".ts") or data[:1] == b"\x47":
                mime = "video/MP2T"
            else:
                mime = r.headers.get("Content-Type", "application/octet-stream")
            b64 = base64.b64encode(data).decode("ascii")
            return [200, mime, b64, {"Content-Type": mime}, 1]
        except Exception as e:
            self._log(f"proxy ex: {e}")
            return [503, "text/plain", str(e) or "error"]

    # ---------- 辅助 ----------
    @staticmethod
    def _pack(items, page, size, more, total=None):
        total = total if total is not None else len(items or [])
        pc = (total + size - 1) // size if total else (page + 1 if more else page)
        return {"page": page, "pagecount": max(1, pc), "limit": size,
                "total": total, "list": [Spider._to_tv(v) for v in (items or [])]}

    @staticmethod
    def _fmt_year(v):
        if v in (None, "", "null"): return ""
        try:
            n = int(str(v))
            if n > 10000000000:
                from datetime import datetime, timezone
                return datetime.fromtimestamp(n/1000, tz=timezone.utc).strftime("%Y-%m-%d")
            return str(v)[:4]
        except Exception:
            return str(v)[:10]

    @staticmethod
    def _is_hls(u):
        if not u: return False
        s = u.lower().split("?", 1)[0]
        return s.endswith(".m3u8") or "/m3u8/" in s

    def _proxy_sess(self, fresh=False):
        """分片并发请求时每个线程独立 Session，避免共用 Session 导致 BrokenPipe。"""
        try:
            if not hasattr(self, "_tls"):
                self._tls = threading.local()
            sess = getattr(self._tls, "sess", None)
            if sess is None or fresh:
                try:
                    if sess is not None:
                        sess.close()
                except Exception:
                    pass
                sess = rq.Session()
                try:
                    sess.verify = False
                except Exception:
                    pass
                self._tls.sess = sess
            return sess
        except Exception:
            return self.sess

    def _proxy_base(self):
        """统一拿本地代理根地址，确保带 do=py（不用别人的 fishhxq 代理）。"""
        raw = ""
        try:
            raw = (self._proxy or "").strip()
        except Exception:
            raw = ""
        if not raw:
            try:
                g = getattr(self, "getProxyUrl", None)
                if g:
                    for args in ((True,), (), (False,)):
                        try:
                            v = g(*args)
                        except Exception:
                            continue
                        if isinstance(v, str) and v.strip():
                            raw = v.strip()
                            break
            except Exception:
                pass
        if not raw:
            raw = "http://127.0.0.1:9978/proxy?do=py"
        if raw.startswith("proxy://"):
            raw = "http://127.0.0.1:9978/proxy?" + raw[len("proxy://"):]
        try:
            p = urlparse(raw)
            qs = []
            for k, v in parse_qsl(p.query, keep_blank_values=True):
                if k in ("do", "type", "url", "u"):
                    continue
                qs.append((k, v))
            qs.insert(0, ("do", "py"))
            return urlunparse((p.scheme or "http", p.netloc or "127.0.0.1:9978",
                               p.path or "/proxy", "", urlencode(qs), ""))
        except Exception:
            if re.search(r'[?&]do=', raw):
                raw = re.sub(r'([?&])do=[^&]*', r'\1do=py', raw)
            else:
                raw += ("&" if "?" in raw else "?") + "do=py"
            return raw

    def _build_proxy(self, url, kind=None):
        """拼代理地址（对齐可播放的 dr3 源）：base + &url=<URL编码的原始地址>[&_type=m3u8]"""
        u = str(url or "").strip()
        if not u:
            return u
        if not u.startswith("http"):
            if u.startswith("//"):
                u = "https:" + u
            elif u.startswith("/"):
                u = VOD_HOST.rstrip("/") + u
        base = self._proxy_base()
        if not base:
            return u
        sep = "&" if "?" in base else "?"
        is_m3u8 = self._is_hls(u) if kind is None else (str(kind).lower() in ("hls", "m3u8") or self._is_hls(u))
        out = base + sep + "url=" + _url(u)
        if is_m3u8:
            out += "&_type=m3u8"
        return out

    @staticmethod
    def _fdec(s):
        if not s: return ""
        t = s.strip()
        try:
            p = len(t) % 4
            return base64.b64decode(t + "=" * ((4 - p) % 4)).decode()
        except Exception:
            try: return ud(s)
            except Exception: return s

    def _rewrite(self, txt, base_url):
        """对齐可播放 dr3 源：分片/子表全部改走 do=py 代理，并继承 m3u8 的查询串。"""
        try:
            p = urlparse(base_url or "")
            origin = ""
            if p.scheme and p.netloc:
                origin = p.scheme + "://" + p.netloc
            proxy_base = self._proxy_base()
            base_host = VOD_HOST.rstrip("/")
            base_path = p.path or "/"
            m3u8_q = p.query or ""

            def absolutize(s):
                s = (s or "").strip()
                if not s:
                    return ""
                if s.startswith("http://") or s.startswith("https://"):
                    return s
                if s.startswith("//"):
                    return (p.scheme or "https") + ":" + s
                if s.startswith("/"):
                    return (origin or base_host) + s
                return urljoin(base_url, s)

            sep = "&" if "?" in proxy_base else "?"

            def to_proxy(raw_url, kind=""):
                if not raw_url:
                    return raw_url
                if not raw_url.startswith("http"):
                    raw_url = absolutize(raw_url)
                if "?" not in raw_url and m3u8_q:
                    raw_url = raw_url + "?" + m3u8_q
                if proxy_base and raw_url.startswith(proxy_base):
                    return raw_url
                if not proxy_base:
                    return raw_url
                is_m3u8 = (kind in ("hls", "m3u8")) or bool(re.search(r"\.m3u8(\?|$)", raw_url, re.I))
                out = proxy_base + sep + "url=" + _url(raw_url)
                if is_m3u8:
                    out += "&_type=m3u8"
                return out

            out = []
            for raw in txt.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
                line = raw
                s = line.strip()
                if not s:
                    out.append(line)
                    continue
                if s.startswith("#"):
                    if 'URI="' in line:
                        def repl(m):
                            uri = absolutize(m.group(2))
                            return m.group(1) + to_proxy(uri, "") + m.group(3)
                        line = re.sub(r'(URI=")([^"]+)(")', repl, line)
                    out.append(line)
                    continue
                out.append(to_proxy(s, ""))
            return "\n".join(out)
        except Exception:
            return txt


def proxy(params):
    return Spider().localProxy(params)