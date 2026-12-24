# -*- coding: utf-8 -*-
"""
@header({
  searchable: 1,
  filterable: 1,
  quickSearch: 1,
  title: '极速追剧',
  lang: 'hipy'
})
"""
"""
极速追剧 (jisuzhuiju.com) TVBox / hipy 源 · 安卓4.x 适配版

适配依据 安卓四依赖.txt（Pyramid / Chaquopy, CPython 3.8, 只有 armeabi-v7a）：
  * 依赖只用 requests（APK 内置），不用 lxml / bs4 / Crypto，纯正则解析
  * 严格 Python 3.8 语法（无 3.9+ 泛型注解、removeprefix、zoneinfo）
  * Spider 继承 base.spider.Spider，补齐 getDependence / searchContentPage /
    localProxy / isVideoFormat / manualVideoCheck
  * categoryContent 的 extend 同时兼容 dict 和 JSON 字符串（安卓传字符串）
  * init 的 extend 支持 JSON 配置覆盖 host
  * 不做本地 HLS 清洗代理：盒子常禁监听端口，且广告清洗效果有限，
    播放一律返回源站直链，由播放器自己处理
"""

import os
import re
import sys
import json
import time

import requests

# ===== 安卓4 (Pyramid/Chaquopy) / TVBox / 手机壳 / Termux 兼容层 =====
# 参考 4kys：先把源目录和上级目录加入 sys.path，再导入 base.spider
try:
    _HERE = os.path.dirname(os.path.abspath(__file__))
except Exception:
    _HERE = os.getcwd()
for _p in (_HERE, os.path.join(_HERE, "..")):
    if _p and _p not in sys.path:
        sys.path.append(_p)

try:
    from base.spider import Spider as BaseSpider
    RUN_IN_TVBOX = True
except Exception:
    RUN_IN_TVBOX = False

    class BaseSpider(object):
        def getDependence(self): return []
        def searchContentPage(self, key, pg="1"):
            return self.searchContent(key, False, pg)
        def init(self, extend=""): pass
        def destroy(self): pass
        def getName(self): return "极速追剧"
# ==========================================================


# ==================== 主类 ====================

class Spider(BaseSpider):
    PAGE_SIZE = 12
    MAX_PAGECOUNT = 999  # ★ 分页上限，避免壳因过大的 pagecount 不渲染

    # 源站 /api/play-url 限流实测（2026-11-30）：
    #   * 正常请求 0.06~0.6 秒
    #   * 令牌桶式限流：平均每 3~10 秒才放行 1 次，单次成功率约 20~30%，
    #     429 和成功会交替出现（不是固定窗口，干等 25 秒也没用）
    #   => 只解析用户点的那一条线路，撞 429 就短间隔重试几次，
    #      不做多源并发、不做后台预热，把配额全留给当前这一次点播。
    PLAY_CACHE_TTL = 1800             # 播放地址缓存 30 分钟（地址自带 auth_key）
    RETRY_GAP = 2.5                   # 每次重试间隔（秒）
    PLAY_DEADLINE = 20                # 单条线路最多磨这么久（秒），约 8 次机会

    def __init__(self, query_params=None, t4_api=None, *args, **kwargs):
        # 手机壳 / 4kys 兼容：Spider() / Spider(query_params) / Spider(query_params, t4_api) 都不报错
        try:
            super(Spider, self).__init__()
        except Exception:
            pass
        self._ext_arg = query_params if query_params else t4_api
        self.extend = ""
        self.init(self._ext_arg or "")

    # 安卓壳会调这个拿依赖清单；4kys 的写法：APK 已内置 requests，不让壳去 pip 装
    def getDependence(self):
        return []

    def getName(self):
        return "极速追剧"

    def init(self, extend=""):
        if not extend and getattr(self, "_ext_arg", None):
            extend = self._ext_arg
        # 安卓端 extend 可能是 JSON 字符串：{"host": "..."} 用来换域名
        cfg = self._safe_dict(extend)
        self.extend = extend or ""
        self.host = str(cfg.get("host") or "https://jisuzhuiju.com").rstrip("/")
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/120.0.0.0 Safari/537.36",
            "Referer": self.host + "/",
        }
        try:
            if getattr(self, "session", None) is not None:
                self.session.close()
        except Exception:
            pass
        self.session = requests.Session()
        try:
            self.session.verify = False
        except Exception:
            pass
        self.session.headers.update(self.headers)
        self.line_name_map = {
            "bilibili": "哔哩哔哩线路",
            "qiyi": "爱奇艺线路",
            "qq": "腾讯官方线路",
            "youku": "优酷官方线路",
            "covip": "自建线路",
            "bfzym3u8": "普通线路二",
            "jsm3u8": "普通线路一",
        }
        self._play_cache = {}
        return self

    def destroy(self):
        try:
            self.session.close()
        except Exception:
            pass

    @staticmethod
    def _safe_dict(v):
        if v is None:
            return {}
        if isinstance(v, dict):
            return v
        if isinstance(v, str):
            s = v.strip()
            if not s:
                return {}
            try:
                d = json.loads(s)
                return d if isinstance(d, dict) else {}
            except Exception:
                return {}
        return {}

    @staticmethod
    def _safe_list(v):
        if v is None:
            return []
        if isinstance(v, list):
            return v
        if isinstance(v, tuple):
            return list(v)
        if isinstance(v, str):
            return [v] if v else []
        return [str(v)]

    # ---------------- 首页分类 + 筛选 ----------------
    def homeContent(self, filter=False):
        classes = [
            {"type_id": "1", "type_name": "电视剧"},
            {"type_id": "2", "type_name": "电影"},
            {"type_id": "3", "type_name": "动漫"},
            {"type_id": "4", "type_name": "综艺"},
            {"type_id": "5", "type_name": "短剧"},
        ]
        filters = {c["type_id"]: self._build_filter_objects(c["type_id"]) for c in classes}
        result = {"class": classes, "filters": filters}
        try:
            result["list"] = self.homeVideoContent().get("list", [])
        except Exception:
            result["list"] = []
        return result

    def homeVideoContent(self):
        try:
            rsp = self.session.get(self.host + "/", timeout=10)
            rsp.encoding = "utf-8"
            videos = self._parse_list(rsp.text)
            if not videos:
                rsp = self.session.get(
                    self.host + "/filter",
                    params={"channel": "1", "sort": "hot", "page": "1"},
                    timeout=10,
                )
                rsp.encoding = "utf-8"
                videos = self._parse_list(rsp.text)
            return {"list": videos[:50]}
        except Exception:
            return {"list": []}

    # ---------------- 筛选构建 ----------------
    def _filter_options(self, key):
        """返回某筛选维度的选项列表"""
        if key == "type":
            return [
                {"n": "全部", "v": ""}, {"n": "剧情", "v": "7"},
                {"n": "古装", "v": "9"}, {"n": "战争", "v": "10"},
                {"n": "谍战", "v": "11"}, {"n": "爱情", "v": "12"},
                {"n": "罪案", "v": "13"}, {"n": "悬疑", "v": "14"},
                {"n": "家庭", "v": "15"}, {"n": "军旅", "v": "16"},
                {"n": "喜剧", "v": "17"}, {"n": "都市", "v": "18"},
                {"n": "武侠", "v": "19"}, {"n": "言情", "v": "20"},
                {"n": "偶像", "v": "21"}, {"n": "青春", "v": "22"},
                {"n": "农村", "v": "23"}, {"n": "穿越", "v": "24"},
                {"n": "奇幻", "v": "25"}, {"n": "历史", "v": "26"},
                {"n": "年代", "v": "27"}, {"n": "科幻", "v": "28"},
                {"n": "生活", "v": "29"}, {"n": "励志", "v": "31"},
                {"n": "婚姻", "v": "32"}, {"n": "警匪", "v": "33"},
                {"n": "犯罪", "v": "34"}, {"n": "推理", "v": "35"},
                {"n": "商战", "v": "36"}, {"n": "宫廷", "v": "37"},
                {"n": "仙侠", "v": "38"}, {"n": "神话", "v": "39"},
                {"n": "动作", "v": "40"}, {"n": "复仇", "v": "41"},
                {"n": "惊悚", "v": "42"},
            ]
        if key == "area":
            return [
                {"n": "全部", "v": ""}, {"n": "大陆", "v": "大陆"},
                {"n": "香港", "v": "香港"}, {"n": "台湾", "v": "台湾"},
                {"n": "韩国", "v": "韩国"}, {"n": "日本", "v": "日本"},
                {"n": "美国", "v": "美国"}, {"n": "泰国", "v": "泰国"},
                {"n": "法国", "v": "法国"}, {"n": "英国", "v": "英国"},
                {"n": "德国", "v": "德国"}, {"n": "印度", "v": "印度"},
                {"n": "其他", "v": "其他"},
            ]
        if key == "year":
            return ([{"n": "全部", "v": ""}]
                    + [{"n": str(y), "v": str(y)} for y in range(2026, 2017, -1)]
                    + [{"n": "其他", "v": "-1"}])
        if key == "sort":
            return [{"n": "热度", "v": "hot"},
                    {"n": "时间", "v": "time"},
                    {"n": "评分", "v": "score"}]
        return []

    def _filter_keys_for(self, tid):
        keys = ["area", "year", "sort"]
        if str(tid) == "1":
            keys.insert(0, "type")
        return keys

    def _build_filter_objects(self, tid):
        """★ homeContent 用：list of {key,name,value} 对象"""
        name_map = {"type": "类型", "area": "地区", "year": "年份", "sort": "排序"}
        return [
            {"key": k, "name": name_map[k], "value": self._filter_options(k)}
            for k in self._filter_keys_for(tid)
        ]

    def _build_filters_dict(self, tid):
        """★ categoryContent 用：dict {key: [options]}，与 iysdq1_spider.py 对齐"""
        return {k: self._filter_options(k) for k in self._filter_keys_for(tid)}

    # ---------------- 分类列表 ★ 核心修复 ★ ----------------
    def categoryContent(self, tid="1", pg="1", filter=False, extend=None):
        tid = str(tid or "1")
        try:
            pg_num = int(pg or 1)
        except Exception:
            pg_num = 1
        ext = self._safe_dict(extend)

        params = {
            "channel": tid,
            "type": str(ext.get("type", "") or ""),
            "area": str(ext.get("area", "") or ""),
            "year": str(ext.get("year", "") or ""),
            "sort": str(ext.get("sort", "") or "hot"),
            "page": str(pg_num),
        }
        try:
            rsp = self.session.get(self.host + "/filter", params=params, timeout=10)
            rsp.encoding = "utf-8"
            html = rsp.text
            videos = self._parse_list(html)

            # ★ 修复1：pagecount 用「当前页 + 1」策略，避免 4082 这种超大值让壳不渲染
            has_next = bool(re.search(r'下一页|下页|尾页', html))
            if not has_next and videos:
                has_next = len(videos) >= self.PAGE_SIZE
            pagecount = pg_num + 1 if has_next else pg_num
            # 保险：极端情况也不超过上限
            if pagecount > self.MAX_PAGECOUNT:
                pagecount = self.MAX_PAGECOUNT

            return {
                "list": videos,
                "page": pg_num,
                "pagecount": pagecount,
                "limit": self.PAGE_SIZE,
                "total": pagecount * self.PAGE_SIZE,
                # ★ 修复2：filters 用 dict 格式（{key: [options]}），与 iysdq1 对齐
                "filters": self._build_filters_dict(tid),
            }
        except Exception:
            return {"list": [], "page": pg_num, "pagecount": 1,
                    "limit": 0, "total": 0}

    # ---------------- 详情 ----------------
    @staticmethod
    def _first_id(ids):
        """ids 在手机/安卓端可能是 JSON 数组串 / 逗号串 / 单值，统一取第一个。"""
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

    def detailContent(self, ids=None):
        vod_id = self._first_id(ids)
        if not vod_id:
            return {"list": []}
        try:
            rsp = self.session.get(f"{self.host}/detail/{vod_id}.html", timeout=10)
            rsp.encoding = "utf-8"
            html = rsp.text

            name = pic = desc = year = actor = director = area = ""
            m = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
            if m:
                try:
                    data = json.loads(m.group(1))
                    graph = data.get("@graph") or []
                    # 电影是 Movie、剧集是 TVSeries，动漫/综艺也走这两类，
                    # 原来只认 TVSeries，所以电影全变成「未知影片」
                    for g in graph:
                        t = g.get("@type")
                        if t in ("TVSeries", "Movie", "TVEpisode", "CreativeWork", "VideoObject"):
                            name = g.get("name") or ""
                            pic = g.get("image") or g.get("thumbnailUrl") or ""
                            desc = g.get("description") or ""
                            year = g.get("datePublished") or ""
                            actor = g.get("actor") or ""
                            director = g.get("director") or ""
                            co = g.get("countryOfOrigin")
                            if isinstance(co, dict):
                                area = co.get("name") or ""
                            elif isinstance(co, str):
                                area = co
                            break
                except Exception:
                    pass

            # JSON-LD 没给全时，从页面 meta / 标题兜底，别再出现「未知影片」
            if not name:
                for pat in (r'<meta property="og:title" content="([^"]+)"',
                            r'<h1[^>]*class="[^"]*vod-name[^"]*"[^>]*>([^<]+)</h1>',
                            r'<title>([^<]+)</title>'):
                    mm = re.search(pat, html)
                    if mm:
                        name = re.sub(r'\s*[-_|]\s*极速追剧.*$', "", mm.group(1)).strip()
                        if name:
                            break
            if not pic:
                mm = re.search(r'<meta property="og:image" content="([^"]+)"', html)
                if mm:
                    pic = mm.group(1)

            play_data = self._parse_play_from_html(html, vod_id)
            if not play_data["url"]:
                try:
                    play_html = self.session.get(
                        f"{self.host}/vodplay/{vod_id}-qq-1.html", timeout=10
                    ).text
                    play_data = self._parse_play_from_html(play_html, vod_id)
                except Exception:
                    pass

            return {"list": [{
                "vod_id": vod_id,
                "vod_name": name or "未知影片",
                "vod_pic": pic,
                "vod_year": year,
                "vod_area": area or "中国大陆",
                "vod_actor": actor,
                "vod_director": director,
                "vod_content": desc,
                "vod_play_from": play_data["from"],
                "vod_play_url": play_data["url"],
            }]}
        except Exception:
            return {"list": []}

    # ---------------- 搜索 ----------------
    def searchContent(self, key="", quick=False, pg="1"):
        if not key:
            return {"list": []}
        try:
            pg_num = int(pg or 1)
        except Exception:
            pg_num = 1
        params = {"field": "all", "keyword": key}
        if pg_num > 1:
            params["page"] = str(pg_num)
        try:
            rsp = self.session.get(self.host + "/search", params=params, timeout=10)
            rsp.encoding = "utf-8"
            return {"list": self._parse_search(rsp.text), "page": pg_num}
        except Exception:
            return {"list": []}

    # 安卓壳（FongMi/Pyramid）翻页搜索走这个；不同壳传参个数不一样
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

    # 安卓壳要求的空实现：不走本源的本地代理转发
    def localProxy(self, params):
        return [404, "text/plain", ""]

    def isVideoFormat(self, url):
        return False

    def manualVideoCheck(self):
        return False

    # ---------------- 播放解析 ----------------
    def _play_api(self, vod_id, play_from, index):
        """请求 /api/play-url，只解析用户点的那一条线路。

        限流是令牌桶：平均每 3~10 秒放行 1 次，单次成功率 20~30%，
        429 和成功会交替出现，所以按「截止时间 + 固定间隔」重试几次。
        返回 (data_dict 或 None, 错误说明)
        """
        deadline = time.time() + self.PLAY_DEADLINE
        params = {"vodId": vod_id, "playFrom": play_from, "index": index}
        last = ""
        while True:
            try:
                rsp = self.session.get(self.host + "/api/play-url",
                                       params=params, timeout=15)
            except Exception as e:
                last = "请求异常: %s" % e
            else:
                body = rsp.text or ""
                if body.lstrip().startswith("{"):
                    try:
                        return rsp.json(), ""
                    except Exception:
                        last = "返回不是合法 JSON"
                elif rsp.status_code == 429:
                    last = "接口限流(429)"
                else:
                    last = "HTTP %s" % rsp.status_code
            # 还有时间就按固定间隔再试
            if time.time() + self.RETRY_GAP > deadline:
                break
            time.sleep(self.RETRY_GAP)
        return None, last or "接口无响应"

    def _cache_get(self, key):
        item = self._play_cache.get(key)
        if not item:
            return ""
        url, ts = item
        if time.time() - ts > self.PLAY_CACHE_TTL:
            self._play_cache.pop(key, None)
            return ""
        return url

    def _cache_put(self, key, url):
        # 简单上限，避免长时间运行把内存撑大
        if len(self._play_cache) > 300:
            self._play_cache.clear()
        self._play_cache[key] = (url, time.time())

    def playerContent(self, flag="", id="", vipFlags=None):
        id = str(id or "")
        header = {
            "User-Agent": self.headers["User-Agent"],
            "Referer": self.host + "/",
        }
        parts = id.split("|")
        if len(parts) != 3:
            return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": "id 格式错误"}
        vod_id, play_from, index = parts

        ck = "%s|%s|%s" % (vod_id, play_from, index)
        hit = self._cache_get(ck)
        if hit:
            return {"parse": 0, "playUrl": "", "url": hit, "header": header}

        data, err = self._play_api(vod_id, play_from, index)
        if data is None:
            return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": "解析失败: %s" % err}

        # 源站用 mode 区分：native = 直链，iframe = 需要外部解析页
        mode = str(data.get("mode") or "native").lower()
        play_url = str(data.get("url") or "")
        if not play_url:
            play_url = str((data.get("data") or {}).get("url") or "") \
                if isinstance(data.get("data"), dict) else ""
        if not play_url:
            msg = data.get("msg") or "接口未返回播放地址"
            return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": str(msg)}

        # 源站下发的 headers 优先
        extra = data.get("headers")
        if isinstance(extra, dict):
            for k, v in extra.items():
                if isinstance(k, str) and isinstance(v, str):
                    header[k] = v

        if mode == "iframe":
            # 真需要网页解析的线路才交给壳解析
            return {"parse": 1, "playUrl": "", "url": play_url, "header": header}

        # native：一律直链（bilibili/qiyi/youku 等都是 m3u8，不再按后缀猜）
        self._cache_put(ck, play_url)
        return {"parse": 0, "playUrl": "", "url": play_url, "header": header}

    # ---------------- 解析辅助 ----------------
    def _parse_list(self, html):
        videos = []
        seen = set()
        for block in re.split(r'<div class="col-4 col-md-2">', html)[1:]:
            id_m = re.search(r'href="/detail/(\d+)\.html"', block)
            name_m = re.search(r'<p class="vod-title[^"]*">([^<]+)</p>', block)
            pic_m = re.search(r'<img[^>]+src="([^"]+)"', block)
            rem_m = re.search(r'<span class="vod-badge[^"]*">([^<]+)</span>', block)
            if id_m and name_m and id_m.group(1) not in seen:
                seen.add(id_m.group(1))
                videos.append({
                    "vod_id": id_m.group(1),
                    "vod_name": name_m.group(1).strip(),
                    "vod_pic": pic_m.group(1) if pic_m else "",
                    "vod_remarks": rem_m.group(1).strip() if rem_m else "",
                })
        if not videos:
            pattern = re.compile(r'<a[^>]+href="/detail/(\d+)\.html"[^>]*>(.*?)</a>', re.S)
            for m in pattern.finditer(html):
                vid = m.group(1)
                if vid in seen:
                    continue
                content = m.group(2)
                img_m = re.search(r'<img[^>]+src="([^"]+)"', content)
                title_m = (re.search(r'<p class="vod-title[^"]*">([^<]+)</p>', content)
                           or re.search(r'alt="([^"]+)"', content)
                           or re.search(r'title="([^"]+)"', content))
                if title_m:
                    seen.add(vid)
                    videos.append({
                        "vod_id": vid,
                        "vod_name": title_m.group(1).strip(),
                        "vod_pic": img_m.group(1) if img_m else "",
                        "vod_remarks": "",
                    })
        return videos

    def _parse_search(self, html):
        videos = []
        for block in re.split(r'<div class="search-item">', html)[1:]:
            id_m = re.search(r'<a href="/detail/(\d+)\.html"', block)
            name_m = re.search(r'class="search-item-title[^"]*"[^>]*>([^<]+)</a>', block)
            pic_m = re.search(r'<img src="([^"]+)"', block)
            if id_m and name_m:
                videos.append({
                    "vod_id": id_m.group(1),
                    "vod_name": name_m.group(1).strip(),
                    "vod_pic": pic_m.group(1) if pic_m else "",
                })
        return videos

    @staticmethod
    def _clean_ep_name(name, fallback):
        """选集名里不能出现 $ 和 #，否则会破坏 vod_play_url 的分隔"""
        s = re.sub(r'[\$\#]', " ", str(name or "")).strip()
        s = re.sub(r'\s+', " ", s)
        return s or fallback

    def _parse_play_from_html(self, html, vod_id):
        pattern = re.compile(
            r'<a[^>]+href="/vodplay/' + re.escape(vod_id) +
            r'-([A-Za-z0-9]+)-(\d+)\.html"[^>]*>([^<]+)</a>',
            re.S,
        )
        groups = {}
        for m in pattern.finditer(html):
            key, index, ep_name = m.group(1), m.group(2), m.group(3)
            groups.setdefault(key, []).append((int(index), ep_name))
        sources = []
        for key, eps in groups.items():
            eps.sort(key=lambda x: x[0])
            episodes = []
            for idx, raw in eps:
                ep = self._clean_ep_name(raw, "第%d集" % idx)
                episodes.append("%s$%s|%s|%d" % (ep, vod_id, key, idx))
            sources.append({
                "name": self.line_name_map.get(key, key),
                "episodes": episodes,
            })
        return {
            "from": "$$$".join(s["name"] for s in sources),
            "url": "$$$".join("#".join(s["episodes"]) for s in sources),
        }


# ================= Termux / 桌面本地测试 =================
if __name__ == "__main__":
    spider = Spider()
    spider.init()
    try:
        print("=" * 60)
        print("接口自检（安卓4 壳要求的空实现）")
        print("getName:", spider.getName(), "| getDependence:", spider.getDependence())
        print("localProxy:", spider.localProxy({}))
        print("isVideoFormat:", spider.isVideoFormat("a.mp4"),
              "| manualVideoCheck:", spider.manualVideoCheck())
        print("\n0. homeVideoContent")
        res = spider.homeVideoContent()
        print("首页影片数:", len(res.get("list", [])))

        print("\n1. homeContent")
        res = spider.homeContent(True)
        print("filters 频道:", list(res.get("filters", {}).keys()))
        print("filters[1] 是 list:", isinstance(res["filters"]["1"], list))

        print("\n2. categoryContent · extend=dict")
        res = spider.categoryContent("1", "1", True, {"area": "大陆", "year": "2025"})
        print("影片数:", len(res.get("list", [])),
              "| pagecount:", res.get("pagecount"),
              "| filters 是 dict:", isinstance(res.get("filters"), dict))
        print("filters keys:", list(res.get("filters", {}).keys()))

        print("\n3. categoryContent · extend=JSON字符串")
        res = spider.categoryContent("1", "1", True, '{"area":"大陆","year":"2025"}')
        print("影片数:", len(res.get("list", [])), "| pagecount:", res.get("pagecount"))

        print("\n4. categoryContent · extend=None")
        res = spider.categoryContent("1", "1", True, None)
        print("影片数:", len(res.get("list", [])), "| pagecount:", res.get("pagecount"))

        print("\n5. detailContent · ids=list")
        res = spider.detailContent(["561"])
        print("线路:", res["list"][0]["vod_play_from"] if res.get("list") else "空")

        print("\n6. detailContent · ids=字符串")
        res = spider.detailContent("561")
        print("线路:", res["list"][0]["vod_play_from"] if res.get("list") else "空")

        print("\n7. searchContent")
        res = spider.searchContent("兰香", True)
        print("结果数:", len(res.get("list", [])))

        print("\n7b. searchContentPage")
        res = spider.searchContentPage("兰香", True, "1")
        print("结果数:", len(res.get("list", [])))

        print("\n8. playerContent · 腾讯官方")
        res = spider.playerContent("腾讯官方线路", "561|qq|1", [])
        print("parse:", res.get("parse"), "| msg:", res.get("msg"),
              "| 直链:", str(res.get("url", ""))[:70])

        print("\n9. playerContent · 普通线路二")
        res = spider.playerContent("普通线路二", "561|bfzym3u8|1", [])
        print("parse:", res.get("parse"), "| msg:", res.get("msg"),
              "| 直链:", str(res.get("url", ""))[:70])

        print("\n10. playerContent · 哔哩哔哩（重点：必须 parse=0 直链）")
        res = spider.playerContent("哔哩哔哩线路", "2810|bilibili|1", [])
        print("parse:", res.get("parse"), "| msg:", res.get("msg"),
              "| 直链:", str(res.get("url", ""))[:70])
    finally:
        spider.destroy()