# -*- coding: utf-8 -*-
"""
@header({
  searchable: 1,
  filterable: 1,
  quickSearch: 1,
  title: 'Emby账号',
  lang: 'hipy'
})
"""
"""
Emby / Jellyfin 账号源（PY 版）· v8（自动探测 类型/年份 筛选：类型改 类型Id 验证后过滤；分类缓存 + 详情缓存；播放直连，无代理）

★ 账号管理（两种写法，二选一）：
  ① 直接改本文件顶部的变量（优先级最高）：
       SERVER = "https://emby.example.com"   # 服务器地址，可带端口
       PORT = ""                             # 端口，留空默认 443
       USERNAME = "账号"
       PASSWORD = "密码"
  ② 或在源配置 extend 里传 JSON：
     {"host": "https://emby.example.com",
      "port": "443",
      "username": "账号",
      "password": "密码",
      "clientVersion": "4.9.0.31",               # 可选
      "deviceId": "自定义设备ID"}                 # 可选，留空自动生成

  优先级：顶部变量 > extend > 本机旧版保存的 emby_account.json

★ 分类筛选：登录后自动探测每个媒体库的 类型(/Genres) 与 年份(/Years)，
  在 homeContent 的 filters 里返回；categoryContent 按 extend 里的
  genre / year 值去筛选，不用手动配置。
  · 类型：自动判断服务器认哪个参数——GenreIds=<类型Id> 还是 Genres=<名称>，
    用「不筛选总数 vs 带筛选总数」对比验证后才用（yuchu.tv 这类 4.7 只认
    GenreIds，Genres=名称 会被直接忽略）。
  · 年份：/Years 404 或 Years= 被忽略时不显示年份筛选（宁可不显示，
    也不显示一个选了没反应的筛选项）。

依赖：requests（安卓4 APK 已内置），Python 3.8 语法，无第三方依赖。
"""
import os
import sys
import json
import time
import uuid

try:
    import requests
except Exception:
    requests = None

try:
    from base.spider import Spider as _BaseSpider
except Exception:
    class _BaseSpider(object):
        def getDependence(self):
            return []

        def searchContentPage(self, key, pg="1"):
            return self.searchContent(key, False, pg)

        def destroy(self):
            return None


DEFAULT_CLIENT_VERSION = "4.9.0.31"
UA = "Mozilla/5.0"
CONF_NAME = "emby_account.json"

# ★ 账号 / 密码 / 服务器：直接改这里（优先级最高，留空则看 extend）
SERVER = "https://yuchu.tv"   # 服务器地址，可带端口
PORT = "443"                           # 端口，留空默认 443
USERNAME = "qqboy12"                # 登录账号
PASSWORD = "OgJFl2Sv"               # 登录密码
DEVICE_ID = ""  # 可选，留空自动生成
CLIENT_VERSION = ""            # 可选，留空用 DEFAULT_CLIENT_VERSION

CATEGORY_CACHE_MAX = 48                # categoryContent 缓存条数（媒体库+页码+筛选）
DETAIL_CACHE_MAX = 30                  # detailContent 缓存条数


def _conf_paths():
    """账号保存目录候选（安卓4 电视 /sdcard 可能只读）。"""
    out = []
    for k in ("TMPDIR", "TEMP", "TMP"):
        v = os.environ.get(k)
        if v and v not in out:
            out.append(v)
    for p in ("/data/data/com.fongmi.android.tv/files",
              "/data/data/com.fongmi.android.tv/cache",
              "/sdcard/Android/data",
              "/sdcard",
              os.getcwd()):
        if p not in out:
            out.append(p)
    res = []
    for d in out:
        try:
            res.append(os.path.join(d, CONF_NAME))
        except Exception:
            pass
    return res


class Spider(_BaseSpider):
    PAGE_SIZE = 30

    def __init__(self, query_params=None, t4_api=None, *args, **kwargs):
        try:
            super(Spider, self).__init__()
        except Exception:
            pass
        self._ext_arg = query_params if query_params else t4_api
        self.extend = ""
        self.init("")

    def getName(self):
        return "Emby账号"

    def getDependence(self):
        return []

    # ------------------------------------------------------------ 初始化
    def init(self, extend=""):
        if not extend and getattr(self, "_ext_arg", None):
            extend = self._ext_arg
        self.extend = extend or ""
        ext = self._safe_dict(extend)

        # 优先级：顶部变量 > extend > 本机保存的账号
        raw_host = str(SERVER or ext.get("host") or "").strip()
        raw_port = str(PORT or ext.get("port") or "").strip()
        self.host, self.port = self._split_host(raw_host, raw_port)
        self.username = str(USERNAME or ext.get("username") or ext.get("user") or "").strip()
        self.password = str(PASSWORD or ext.get("password") or ext.get("pw") or "").strip()
        self.client_version = str(CLIENT_VERSION or ext.get("clientVersion") or DEFAULT_CLIENT_VERSION).strip()
        self.device_id = str(DEVICE_ID or ext.get("deviceId") or "").strip() or self._gen_device_id()
        self.is_jellyfin = bool(ext.get("jellyfin"))

        # 变量和 extend 都没写账号时，读本机保存的账号（旧版面板留下的 emby_account.json）
        if not self.username or not self.password or not self.host:
            saved = self._load_account()
            if saved:
                if not self.host:
                    self.host, self.port = self._split_host(
                        saved.get("host", ""), saved.get("port", ""))
                self.username = self.username or saved.get("username", "")
                self.password = self.password or saved.get("password", "")
                self.device_id = saved.get("deviceId") or self.device_id
                self.client_version = saved.get("clientVersion") or self.client_version

        self.user_id = ""
        self.token = ""
        self.auth_at = 0
        self.cache = {}
        self._filter_cache = {}
        self._category_cache = {}
        self._detail_cache = {}
        self._genre_mode = ""      # 类型筛选参数：id=GenreIds / name=Genres（""=未测）
        self._year_mode = ""       # 年份：on=Years= 生效 / off=被忽略（""=未测）
        self._years_ok = None      # /Years 接口是否可用（None=未测）

        self.sess = requests.Session()
        try:
            self.sess.verify = False
        except Exception:
            pass
        self.sess.headers.update({"User-Agent": UA})

    def destroy(self):
        try:
            if getattr(self, "sess", None) is not None:
                self.sess.close()
        except Exception:
            pass
        self._detail_cache = {}
        self._category_cache = {}
        self._filter_cache = {}
        self._genre_mode = ""
        self._year_mode = ""
        self._years_ok = None
        return None

    # ------------------------------------------------------------ 工具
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

    @staticmethod
    def _first_id(ids):
        if isinstance(ids, (list, tuple)):
            return str(ids[0]).strip() if ids else ""
        s = str(ids or "").strip()
        if s.startswith("["):
            try:
                v = json.loads(s)
                if isinstance(v, list) and v:
                    return str(v[0]).strip()
            except Exception:
                pass
        return s.split(",")[0].strip()

    @staticmethod
    def _gen_device_id():
        return str(uuid.uuid4())

    @staticmethod
    def _split_host(raw_host, raw_port=""):
        """把「服务器」「端口」拆成 (host, port)。
        host 允许带协议/带端口：https://a.com:8443 / a.com:8443 / a.com
        """
        host = str(raw_host or "").strip()
        port = str(raw_port or "").strip()
        if not host:
            return "", port
        scheme = ""
        if host.startswith("http://"):
            scheme, host = "http://", host[7:]
        elif host.startswith("https://"):
            scheme, host = "https://", host[8:]
        host = host.rstrip("/")
        # host 自己带了端口就用它（端口字段优先）
        if ":" in host and "/" not in host:
            h, _, p = host.partition(":")
            if p.isdigit():
                host_clean, host_port = h, p
            else:
                host_clean, host_port = host, ""
        elif ":" in host:
            seg, _, rest = host.partition(":")
            p = rest.split("/")[0]
            if p.isdigit():
                host_clean = seg + "/" + rest.split("/", 1)[1] if "/" in rest else seg
                host_port = p
            else:
                host_clean, host_port = host, ""
        else:
            host_clean, host_port = host, ""
        final_port = port or host_port
        if not scheme:
            scheme = "https://"
        return scheme + host_clean, final_port

    @staticmethod
    def _join_host(host, port):
        """拼完整 base：https://host:port（443 可省略）"""
        h = str(host or "").strip()
        p = str(port or "").strip()
        if not h:
            return ""
        if h.startswith("http://"):
            base = h
        elif h.startswith("https://"):
            base = h
        else:
            base = "https://" + h
        base = base.rstrip("/")
        if p and (":" + p) not in base:
            base = base + ":" + p
        return base

    def _base(self):
        return self._join_host(self.host, self.port)

    @staticmethod
    def _safe_name(name):
        return str(name or "").replace("#", "-").replace("$", "|").strip()

    def _log(self, msg):
        try:
            print("[Emby] " + str(msg))
        except Exception:
            pass

    # ------------------------------------------------------------ 账号读取
    def _load_account(self):
        for p in _conf_paths():
            try:
                if not os.path.exists(p):
                    continue
                with open(p, "r", encoding="utf-8") as fp:
                    o = json.load(fp)
                if isinstance(o, dict) and o.get("username") and o.get("password"):
                    self._log("读取本机账号: " + p)
                    return o
            except Exception:
                continue
        return {}

    # ------------------------------------------------------------ 认证
    def _emby_headers(self, with_token=False, json_body=False):
        h = {
            "X-Emby-Client": "Emby Web",
            "X-Emby-Device-Name": "Android WebView Android",
            "X-Emby-Device-Id": self.device_id,
            "X-Emby-Client-Version": self.client_version,
            "User-Agent": UA,
        }
        if json_body:
            h["Content-Type"] = "application/json"
        if with_token and self.token:
            h["X-Emby-Token"] = self.token
        if self.host:
            h["Referer"] = self._base() + "/"
        return h

    def _auth(self, force=False):
        if self.token and self.user_id and not force:
            return True
        if not self.host:
            raise Exception("未填写服务器地址（host）")
        if not self.username or not self.password:
            raise Exception("未填写账号或密码")
        path = "/Users/AuthenticateByName" if self.is_jellyfin else "/emby/Users/AuthenticateByName"
        url = self._base() + path
        body = json.dumps({"Username": self.username, "Pw": self.password})
        r = self.sess.post(url, data=body.encode("utf-8"),
                           headers=self._emby_headers(json_body=True), timeout=20)
        if r.status_code != 200:
            raise Exception("登录失败 HTTP %d（账号或密码错误/服务器拒绝）" % r.status_code)
        d = r.json()
        old_token = self.token
        self.user_id = str((d.get("User") or {}).get("Id") or "")
        self.token = str(d.get("AccessToken") or "")
        self.auth_at = int(time.time())
        if old_token and old_token != self.token:
            # 列表/详情的图片地址都带 token，token 变了旧缓存作废
            self._detail_cache = {}
            self._category_cache = {}
        if not self.user_id or not self.token:
            raise Exception("登录返回缺少 User.Id 或 AccessToken")
        self._log("登录成功 user=%s" % self.user_id)
        return True

    def _url(self, path, params=None):
        prefix = "" if self.is_jellyfin else "/emby"
        base = {
            "X-Emby-Token": self.token,
            "X-Emby-Device-Id": self.device_id,
            "X-Emby-Client-Version": self.client_version,
            "X-Emby-Language": "zh-cn",
        }
        if params:
            for k, v in params.items():
                base[k] = v
        from urllib.parse import quote as _q
        qs = "&".join("%s=%s" % (_q(str(k), safe=""), _q(str(v), safe="")) for k, v in base.items())
        sep = "&" if "?" in path else "?"
        return self._base() + prefix + path + sep + qs

    def _get(self, path, params=None):
        self._auth()
        r = self.sess.get(self._url(path, params), headers=self._emby_headers(), timeout=20)
        return r.json() if r.text else {}

    def _post(self, path, params=None, body=None):
        self._auth()
        r = self.sess.post(self._url(path, params),
                           data=json.dumps(body if body is not None else {}).encode("utf-8"),
                           headers=self._emby_headers(json_body=True), timeout=25)
        return r.json() if r.text else {}

    def _img(self, item_id, tag):
        if not tag:
            return ""
        return "%s/emby/Items/%s/Images/Primary?maxWidth=400&tag=%s&quality=90&X-Emby-Token=%s" % (
            self._base(), item_id, tag, self.token)

    # ------------------------------------------------------------ 首页
    def homeContent(self, filter=False):
        classes = []
        filters = {}
        try:
            self._auth()
            j = self._get("/Users/%s/Views" % self.user_id)
            for it in (j.get("Items") or []):
                ct = it.get("CollectionType")
                if ct in ("movies", "tvshows"):
                    tid = str(it.get("Id"))
                    classes.append({"type_id": tid,
                                    "type_name": str(it.get("Name") or "媒体库")})
                    if filter:
                        fs = self._view_filters(tid)
                        if fs:
                            filters[tid] = fs
        except Exception as e:
            self._log("homeContent 取媒体库失败: %s" % e)
        result = {"class": classes, "filters": filters}
        try:
            result["list"] = [x for x in self.homeVideoContent().get("list", [])]
        except Exception:
            result["list"] = []
        return result

    # ------------------------------------------------------------ 筛选探测
    def _count_items(self, tid, extra=None):
        """只要 TotalRecordCount（Limit=1），用来验证筛选参数是否真的生效。"""
        p = {
            "ParentId": tid,
            "IncludeItemTypes": "Movie,Series",
            "Recursive": "true",
            "Limit": "1",
        }
        if extra:
            p.update(extra)
        j = self._get("/Users/%s/Items" % self.user_id, p)
        return int(j.get("TotalRecordCount") or 0)

    def _detect_genre_mode(self, tid, pairs):
        """服务器认哪个「类型」参数：GenreIds=<Id> 还是 Genres=<名称>。

        有的 4.7 服务器（如 yuchu.tv）只认 GenreIds=，Genres=名称 被直接忽略；
        官方 4.10 两种都认。用「不筛选总数 vs 带筛选总数」对比验证，
        谁真的把结果变小就固定用谁，验证一次后整个实例复用。
        """
        mode = getattr(self, "_genre_mode", "")
        if mode:
            return mode
        if not pairs:
            return ""
        try:
            base = self._count_items(tid)
        except Exception as e:
            self._log("类型参数探测失败: %s" % e)
            return ""
        if base <= 0:
            return ""
        for gid, name in pairs[:3]:
            if not gid:
                continue
            try:
                if self._count_items(tid, {"GenreIds": gid}) != base:
                    self._genre_mode = "id"
                    return "id"
            except Exception:
                pass
        for gid, name in pairs[:3]:
            if not name:
                continue
            try:
                if self._count_items(tid, {"Genres": name}) != base:
                    self._genre_mode = "name"
                    return "name"
            except Exception:
                pass
        return ""

    def _detect_year_mode(self, tid, years):
        """/Years 能返回不等于 Years= 生效（实测有服务器把 Years= 忽略）。

        用最新/最老两个年份对比总条数，真的变小才算生效。"""
        mode = getattr(self, "_year_mode", "")
        if mode:
            return mode
        try:
            base = self._count_items(tid)
        except Exception as e:
            self._log("年份参数探测失败: %s" % e)
            return ""
        if base <= 0:
            return ""
        for y in years[:2]:
            try:
                if self._count_items(tid, {"Years": str(y)}) != base:
                    self._year_mode = "on"
                    return "on"
            except Exception:
                pass
        self._year_mode = "off"
        return "off"

    def _view_filters(self, tid):
        """自动探测某个媒体库的筛选条件：类型(/Genres) + 年份(/Years)。

        · 类型：优先用 类型Id 走 GenreIds=（yuchu.tv 这类 4.7 只认这个），
          服务器不认 Id 才退回 Genres=名称。筛选值 v 跟着模式走（Id 或 名称）。
        · 年份：/Years 404 或 Years= 不生效时不显示年份筛选。
        """
        tid = str(tid or "")
        if not tid:
            return []
        cache = getattr(self, "_filter_cache", None)
        if cache is None:
            cache = self._filter_cache = {}
        if tid in cache:
            return cache[tid]
        out = []
        base = {
            "ParentId": tid,
            "UserId": self.user_id,
            "IncludeItemTypes": "Movie,Series",
            "Recursive": "true",
        }
        pairs = []
        try:
            j = self._get("/Genres", dict(base, SortBy="SortName", SortOrder="Ascending"))
            for x in (j.get("Items") or []):
                n = str(x.get("Name") or "").strip()
                gid = str(x.get("Id") or "").strip()
                if n and all(p[1] != n for p in pairs):
                    pairs.append((gid, n))
            if pairs:
                mode = self._detect_genre_mode(tid, pairs)
                vals = [{"n": "全部", "v": ""}]
                for gid, n in pairs:
                    v = gid if (mode == "id" and gid) else n
                    vals.append({"n": n, "v": v})
                out.append({"key": "genre", "name": "类型", "init": "全部", "value": vals})
        except Exception as e:
            self._log("探测类型失败(%s): %s" % (tid, e))
        # /Years 整个服务器都不通时只试一次，省得每个库都 404 一遍
        if getattr(self, "_years_ok", None) is not False:
            try:
                j = self._get("/Years", base)
                self._years_ok = True
                years = []
                for x in (j.get("Items") or []):
                    n = str(x.get("Name") or "").strip()
                    if n.isdigit():
                        years.append(int(n))
                years = sorted(set(years), reverse=True)
                if years and self._detect_year_mode(tid, years) == "on":
                    vals = [{"n": "全部", "v": ""}]
                    for y in years:
                        vals.append({"n": str(y), "v": str(y)})
                    out.append({"key": "year", "name": "年份", "init": "全部", "value": vals})
            except Exception as e:
                self._years_ok = False
                self._log("探测年份失败(%s): %s" % (tid, e))
        cache[tid] = out
        return out

    def homeVideoContent(self):
        try:
            self._auth()
            j = self._get("/Users/%s/Items" % self.user_id, {
                "SortBy": "DateCreated",
                "SortOrder": "Descending",
                "IncludeItemTypes": "Movie,Series",
                "Recursive": "true",
                "Fields": "ProductionYear,ImageTags",
                "ImageTypeLimit": "1",
                "EnableImageTypes": "Primary",
                "Limit": str(self.PAGE_SIZE),
            })
            return {"list": self._map_items(j)}
        except Exception as e:
            self._log("homeVideoContent 失败: %s" % e)
            return {"list": []}

    def _map_items(self, j):
        out = []
        for it in (j.get("Items") or []):
            iid = str(it.get("Id") or "")
            name = str(it.get("Name") or "")
            if not iid or not name:
                continue
            tag = ((it.get("ImageTags") or {}).get("Primary")) or ""
            year = it.get("ProductionYear")
            out.append({
                "vod_id": iid,
                "vod_name": name,
                "vod_pic": self._img(iid, tag),
                "vod_remarks": str(year) if year else "",
                "vod_year": str(year) if year else "",
            })
        return out

    # ------------------------------------------------------------ 分类
    def categoryContent(self, tid="1", pg="1", filter=False, extend=None):
        tid = str(tid or "1")
        try:
            page = max(1, int(str(pg).strip() or 1))
        except Exception:
            page = 1
        ext = self._safe_dict(extend)
        params = {
            "SortBy": "DateLastContentAdded,SortName",
            "SortOrder": "Descending",
            "IncludeItemTypes": "Movie,Series",
            "Recursive": "true",
            "Fields": "ProductionYear,ImageTags",
            "StartIndex": (page - 1) * self.PAGE_SIZE,
            "ParentId": tid,
            "ImageTypeLimit": "1",
            "EnableImageTypes": "Primary",
            "Limit": str(self.PAGE_SIZE),
        }
        try:
            self._auth()          # 冷启动先登录，_view_filters 也要用 user_id
        except Exception as e:
            self._log("categoryContent 登录失败: %s" % e)
        # 取筛选（有缓存）顺便拿到「类型」用哪种参数：id=GenreIds / name=Genres
        fs = []
        try:
            fs = self._view_filters(tid)
        except Exception as e:
            self._log("categoryContent 取筛选失败: %s" % e)
        genre_mode = getattr(self, "_genre_mode", "")
        genre = str(ext.get("genre") or "").strip()
        year = str(ext.get("year") or "").strip()
        if genre:
            if genre_mode == "id":
                params["GenreIds"] = genre
            else:
                params["Genres"] = genre
        if year:
            params["Years"] = year
        cache = getattr(self, "_category_cache", None)
        if cache is None:
            cache = self._category_cache = {}
        ckey = (tid, page, genre, year)
        hit = cache.get(ckey)
        if hit:
            return hit          # 分类缓存：同一媒体库/页码/筛选条件不再重查
        ok = False
        try:
            self._auth()          # 冷启动（没走过 homeContent）先登录，否则 user_id 是空
            j = self._get("/Users/%s/Items" % self.user_id, params)
            lst = self._map_items(j)
            # 规范：pagecount 用「当前页 + 1」并封顶 999，total = pagecount * limit
            real_total = int(j.get("TotalRecordCount") or 0)
            if real_total:
                has_more = bool(lst) and page * self.PAGE_SIZE < real_total
            else:
                has_more = len(lst) >= self.PAGE_SIZE
            pagecount = min(page + 1, 999) if has_more else page
            ok = True
        except Exception as e:
            self._log("categoryContent 失败: %s" % e)
            lst, pagecount = [], page
        # 分类页的 filters 必须是 dict {key: [{n, v}, ...]}
        filters = {}
        for f in fs:
            k = f.get("key")
            if k:
                filters[k] = f.get("value") or []
        pagecount = max(1, int(pagecount))
        result = {
            "list": lst,
            "page": page,
            "pagecount": pagecount,
            "limit": self.PAGE_SIZE,
            "total": pagecount * self.PAGE_SIZE,
            "filters": filters,
        }
        if ok:
            try:
                if ckey in cache:
                    cache.pop(ckey)
                while len(cache) >= CATEGORY_CACHE_MAX:
                    cache.pop(next(iter(cache)))
                cache[ckey] = result
            except Exception:
                pass
        return result

    # ------------------------------------------------------------ 详情
    def detailContent(self, ids=None):
        vid = self._first_id(ids)
        if not vid:
            return {"list": []}
        cache = getattr(self, "_detail_cache", None)
        if cache is None:
            cache = self._detail_cache = {}
        hit = cache.get(vid)
        if hit:
            return hit          # 详情缓存：从播放/其它页返回详情页时不再请求 Emby
        try:
            self._auth()          # 同上：详情直接打开时也要先登录
            info = self._get("/Users/%s/Items/%s" % (self.user_id, vid))
        except Exception as e:
            self._log("detailContent 失败: %s" % e)
            return {"list": []}
        if not info:
            return {"list": []}

        iid = str(info.get("Id") or vid)
        tag = ((info.get("ImageTags") or {}).get("Primary")) or ""
        play_url = ""
        if not info.get("IsFolder"):
            play_url = "%s$%s" % (self._safe_name(info.get("Name")), iid)
        else:
            play_url = self._folder_play_url(iid, info)

        data = {"list": [{
            "vod_id": iid,
            "vod_name": str(info.get("Name") or ""),
            "vod_pic": self._img(iid, tag),
            "vod_content": self._clean_text(info.get("Overview")),
            "vod_year": str(info.get("ProductionYear") or ""),
            "vod_actor": "",
            "vod_director": "",
            "vod_remarks": " / ".join(info.get("Genres") or []) or "",
            "vod_area": self._base(),
            "vod_play_from": "EMBY",
            "vod_play_url": play_url or ("正片$" + iid),
        }]}
        try:
            while len(cache) >= DETAIL_CACHE_MAX:
                cache.pop(next(iter(cache)))
            cache[vid] = data
        except Exception:
            pass
        return data

    @staticmethod
    def _clean_text(s):
        t = str(s or "")
        t = t.replace("\xa0", " ").replace("\r\n", "\n")
        while "\n\n\n" in t:
            t = t.replace("\n\n\n", "\n\n")
        return t.strip() or "暂无简介"

    def _folder_play_url(self, iid, info):
        """剧集/合集：按季 + 集拼 vod_play_url。"""
        parts = []
        try:
            if info.get("Type") == "Series":
                j = self._get("/Shows/%s/Seasons" % iid, {"UserId": self.user_id})
                for season in (j.get("Items") or []):
                    sid = season.get("Id")
                    sname = self._safe_name(season.get("Name")) or "第1季"
                    if not sid:
                        continue
                    ej = self._get("/Shows/%s/Episodes" % iid, {
                        "SeasonId": sid, "UserId": self.user_id, "Limit": "1000",
                    })
                    for ep in (ej.get("Items") or []):
                        eid = ep.get("Id")
                        if not eid:
                            continue
                        parts.append("%s|%s$%s" % (sname, self._safe_name(ep.get("Name")), eid))
            else:
                j = self._get("/Users/%s/Items" % self.user_id, {"ParentId": iid})
                for it in (j.get("Items") or []):
                    oid = it.get("Id")
                    if not oid:
                        continue
                    parts.append("%s$%s" % (self._safe_name(it.get("Name")), oid))
        except Exception as e:
            self._log("folder_play_url 失败: %s" % e)
        return "#".join(parts) if parts else ("正片$" + iid)

    # ------------------------------------------------------------ 搜索
    def searchContent(self, key="", quick=False, pg="1"):
        key = (key or "").strip()
        if not key:
            return {"list": [], "page": 1, "pagecount": 1}
        try:
            page = max(1, int(str(pg).strip() or 1))
        except Exception:
            page = 1
        try:
            self._auth()          # 冷启动直接搜索也要先登录
            j = self._get("/Users/%s/Items" % self.user_id, {
                "SortBy": "SortName",
                "SortOrder": "Ascending",
                "Fields": "ProductionYear,ImageTags",
                "StartIndex": (page - 1) * 50,
                "EnableImageTypes": "Primary",
                "ImageTypeLimit": "1",
                "Recursive": "true",
                "SearchTerm": key,
                "GroupProgramsBySeries": "true",
                "Limit": "50",
            })
            lst = self._map_items(j)
        except Exception as e:
            self._log("searchContent 失败: %s" % e)
            lst = []
        pagecount = page + 1 if len(lst) >= 50 else page
        return {"list": lst, "page": page, "pagecount": min(pagecount, 999)}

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

    # ------------------------------------------------------------ 播放
    DEVICE_PROFILE = {
        "DeviceProfile": {
            "MaxStaticBitrate": 140000000,
            "MaxStreamingBitrate": 140000000,
            "DirectPlayProfiles": [
                {"Container": "mp4,mkv,webm", "Type": "Video",
                 "VideoCodec": "h264,h265,av1,vp9", "AudioCodec": "aac,mp3,opus,flac"},
                {"Container": "mp3,aac,flac,opus", "Type": "Audio"},
            ],
            "TranscodingProfiles": [
                {"Container": "mp4", "Type": "Video", "VideoCodec": "h264",
                 "AudioCodec": "aac", "Context": "Streaming", "Protocol": "http"},
                {"Container": "aac", "Type": "Audio", "Context": "Streaming", "Protocol": "http"},
            ],
            "SubtitleProfiles": [{"Format": "srt,ass,vtt", "Method": "External"}],
            "CodecProfiles": [
                {"Type": "Video", "Codec": "h264",
                 "ApplyConditions": [{"Condition": "LessThanEqual", "Property": "VideoLevel", "Value": "62"}]},
            ],
            "BreakOnNonKeyFrames": True,
        }
    }

    def playerContent(self, flag="", id="", vipFlags=None):
        header = {
            "X-Emby-Client": "Emby Web",
            "X-Emby-Device-Name": "Android WebView Android",
            "X-Emby-Device-Id": self.device_id,
            "X-Emby-Client-Version": self.client_version,
            "User-Agent": UA,
        }
        pid = str(id or "").strip()
        if not pid:
            return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": "空 id"}
        if pid.startswith("http://") or pid.startswith("https://"):
            header["X-Emby-Token"] = self.token
            return self._play_result(pid, header)
        if "|" in pid:
            pid = pid.rsplit("|", 1)[-1].strip()
        if "$" in pid:
            pid = pid.rsplit("$", 1)[-1].strip()
        try:
            self._auth()
            header["X-Emby-Token"] = self.token
            j = self._post("/Items/%s/PlaybackInfo" % pid, {
                "UserId": self.user_id,
                "IsPlayback": "true",
                "AutoOpenLiveStream": "false",
                "StartTimeTicks": "0",
                "MaxStreamingBitrate": "140000000",
            }, self.DEVICE_PROFILE)
            sources = j.get("MediaSources") or []
            if not sources:
                return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": "无可用媒体源"}
            ms = sources[0] or {}
            raw = str(ms.get("DirectStreamUrl") or ms.get("DirectPlayUrl") or "").strip()
            if not raw:
                return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": "无直通播放链接"}
            # 强制用公网 host，避免服务器返回内网地址
            clean = raw
            if clean.startswith("http://") or clean.startswith("https://"):
                from urllib.parse import urlsplit as _us
                p = _us(clean)
                clean = (p.path or "/") + (("?" + p.query) if p.query else "")
            if not clean.startswith("/"):
                clean = "/" + clean
            url = self._base() + clean
            return self._play_result(url, header)
        except Exception as e:
            self._log("playerContent 失败: %s" % e)
            return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": str(e)[:120]}

    # ------------------------------------------------------------ 播放出口
    def _play_result(self, url, header=None):
        """统一播放出口：直链直接交给播放器（parse 0 + Emby 请求头）。"""
        return {"parse": 0, "playUrl": "", "url": url, "header": header or {}}

    def isVideoFormat(self, url):
        return False

    def manualVideoCheck(self):
        return False


if __name__ == "__main__":
    sp = Spider()
    sp.init("")
    try:
        hc = sp.homeContent(True)
        print("分类:", [c["type_name"] for c in hc["class"]])
        print("首页推荐:", len(hc.get("list", [])))
        se = sp.searchContent("心诉")
        print("搜索:", len(se["list"]), se["list"][0]["vod_name"] if se["list"] else None)
    finally:
        sp.destroy()
