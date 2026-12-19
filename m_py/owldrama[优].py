# -*- coding: utf-8 -*-
"""
夜貓追劇 owldrama.com —— TVBox / FongMi / OK影视 Python 爬虫源

适配：py接口规范.md v2 + 安卓四依赖.txt（Python 3.8 / Chaquopy，仅 requests + 标准库）
站点：Next.js RSC + Cloudflare，内部接口：
    /api/suggest?q=                搜索建议（无需特殊头）
    /api/lines/{workId}            线路 + 分集播放地址（需 Sec-Fetch-Mode: cors + Sec-Fetch-Site: same-origin）
    /api/episodes/{workId}         仅分集名（兜底）
    /__fortress/play-session       POST 建立播放会话，下发 fp_ps cookie
    /api/play/{id}/{season}/{idx}?src=xxx 或 ?line=official%3Ab&exact=1  返回真实 m3u8

播放 id 约定：
    http 开头           -> 直链 m3u8/mp4，parse=0
    P + /api/play/...   -> 需会话解析，playerContent 内 POST play-session 后取真实地址

兜底链：
    列表：卡片正则 -> RSC flight 解码 -> 空
    详情：/api/lines -> 详情页内嵌 preview.lines -> /api/episodes -> JSON-LD 单独成片
    播放：直链 -> 会话解析 -> 重建会话 -> parse=1 交给壳嗅探
    图片：getProxyUrl 本地代理 -> 直连
"""

import re
import json
import time
import threading

import requests
from urllib.parse import quote, unquote

# ===== TVBox / Termux 兼容层 =====
try:
    from base.spider import Spider as BaseSpider
    RUN_IN_TVBOX = True
except Exception:
    RUN_IN_TVBOX = False

    class BaseSpider(object):
        def init(self, extend=""):
            pass

        def getName(self):
            return "owldrama"

        def getDependence(self):
            return []

        def destroy(self):
            pass
# =================================


UA_PC = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

HOME_HEADERS = {
    "User-Agent": UA_PC,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,zh-CN;q=0.8,en;q=0.7",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Dest": "document",
    "Upgrade-Insecure-Requests": "1",
}


class Spider(BaseSpider):
    HOST = "https://www.owldrama.com"
    PAGE_SIZE = 36
    MAX_PAGECOUNT = 999
    TIMEOUT = 15

    # 分类：type_id 即站点路径首段
    CLASSES = [
        {"type_id": "duanju", "type_name": "短剧"},
        {"type_id": "movie", "type_name": "电影"},
        {"type_id": "tv", "type_name": "电视剧"},
        {"type_id": "anime", "type_name": "动漫"},
        {"type_id": "variety", "type_name": "综艺"},
        {"type_id": "documentary", "type_name": "纪录片"},
        {"type_id": "rank", "type_name": "排行榜"},
        {"type_id": "schedule", "type_name": "追剧日历"},
        {"type_id": "live", "type_name": "直播"},
    ]

    GENRES = {
        "duanju": ["古裝", "年代", "懸疑", "戰神", "漫劇", "甜寵", "穿越", "逆襲", "都市", "重生"],
        "movie": ["動作", "喜劇", "愛情", "科幻", "懸疑", "驚悚", "恐怖", "犯罪", "劇情", "戰爭",
                  "冒險", "奇幻", "動畫", "武俠", "古裝", "傳記", "災難"],
        "tv": ["都市", "愛情", "古裝", "懸疑", "犯罪", "科幻", "動作", "喜劇", "家庭", "戰爭",
               "武俠", "歷史", "諜戰", "青春", "奇幻", "驚悚"],
        "anime": ["熱血", "冒險", "奇幻", "搞笑", "戀愛", "校園", "科幻", "治癒", "運動", "懸疑",
                  "兒童", "古風", "武俠", "玄幻"],
        "variety": ["真人秀", "競技", "脫口秀", "音樂", "旅行", "美食", "訪談", "親子", "晚會",
                    "喜劇", "戀愛"],
        "documentary": ["自然", "歷史", "傳記", "戰爭", "犯罪", "運動"],
    }

    REGIONS = [("CN", "中國大陸"), ("TW", "台灣"), ("HK", "香港"), ("JP", "日本"),
               ("KR", "韓國"), ("US", "美國"), ("GB", "英國"), ("TH", "泰國")]

    YEARS = ["2026", "2025", "2024", "2023", "2022", "2021", "2010s", "older"]

    def __init__(self):
        self.session = None
        self.lock = threading.Lock()
        self.id_cache = {}          # path -> workId
        self._rank_sub = "tv"       # 排行榜当前类型（筛选联动用）
        self._rank_html = {}        # 榜单页缓存  sub -> (html, 时间)
        self.session_at = 0         # 播放会话建立时间

    # ================= 生命周期 =================
    def init(self, extend=""):
        self.session = requests.Session()
        self.session.headers.update(HOME_HEADERS)
        self.session_at = 0
        return self

    def destroy(self):
        try:
            if self.session is not None:
                self.session.close()
        except Exception:
            pass

    def getName(self):
        return "夜貓追劇"

    def getDependence(self):
        # 安卓4 壳无 pip，requests 已内置，声明空避免安装动作
        return []

    # ================= 兼容工具 =================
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

    def _sess(self):
        if self.session is None:
            self.init()
        return self.session

    def _get(self, url, params=None, headers=None, timeout=None, allow_redirects=True):
        s = self._sess()
        h = dict(HOME_HEADERS)
        if headers:
            h.update(headers)
        r = s.get(url, params=params, headers=h, timeout=timeout or self.TIMEOUT,
                  allow_redirects=allow_redirects)
        try:
            r.encoding = "utf-8"
        except Exception:
            pass
        return r

    # ================= API 请求（Cloudflare 需要 Sec-Fetch） =================
    @staticmethod
    def _hdr_safe(v):
        """requests 只允许 latin-1 头；中文路径的 Referer 要转义"""
        try:
            v.encode("latin-1")
            return v
        except Exception:
            return quote(v, safe=":/?#[]@!$&'()*+,;=%~-._")

    def _api_headers(self, referer=None):
        return {
            "User-Agent": UA_PC,
            "Accept": "*/*",
            "Accept-Language": "zh-TW,zh;q=0.9",
            "Referer": self._hdr_safe(referer or (self.HOST + "/")),
            "Origin": self.HOST,
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        }

    def _api_json(self, path, referer=None, retry=True):
        """调站点 /api/* 接口；失败时换一组头重试一次"""
        url = path if path.startswith("http") else (self.HOST + path)
        for attempt in (0, 1):
            try:
                r = self._get(url, headers=self._api_headers(referer), timeout=self.TIMEOUT)
                if r.status_code == 200:
                    txt = (r.text or "").strip()
                    if txt[:1] in ("{", "["):
                        return json.loads(txt)
                elif r.status_code in (403, 429) and attempt == 0 and retry:
                    # 换一套最小头再试一次
                    hh = {"User-Agent": UA_PC, "Accept": "*/*",
                          "Referer": self.HOST + "/", "Sec-Fetch-Mode": "cors"}
                    r2 = self._get(url, headers=hh, timeout=self.TIMEOUT)
                    if r2.status_code == 200 and (r2.text or "").strip()[:1] in ("{", "["):
                        return json.loads(r2.text)
                    continue
            except Exception:
                if attempt == 0:
                    time.sleep(0.4)
                    continue
                return None
        return None

    def _ensure_play_session(self, force=False):
        """POST /__fortress/play-session 拿 fp_ps cookie"""
        now = time.time()
        if not force and self.session_at and (now - self.session_at) < 18000:
            return True
        try:
            body = {"wd": False, "ts": int(now * 1000)}
            r = self._get(self.HOST + "/__fortress/play-session",
                          headers=self._api_headers(self.HOST + "/"),
                          timeout=self.TIMEOUT)
            # 有些环境 GET 不通，改用 POST
            if r.status_code != 200:
                s = self._sess()
                h = self._api_headers(self.HOST + "/")
                h["Content-Type"] = "application/json"
                r = s.post(self.HOST + "/__fortress/play-session",
                           data=json.dumps(body), headers=h, timeout=self.TIMEOUT)
            if r.status_code == 200:
                self.session_at = now
                return True
        except Exception:
            pass
        # 最后尝试真正的 POST
        try:
            s = self._sess()
            h = self._api_headers(self.HOST + "/")
            h["Content-Type"] = "application/json"
            r = s.post(self.HOST + "/__fortress/play-session",
                       data=json.dumps({"wd": False, "ts": int(time.time() * 1000)}),
                       headers=h, timeout=self.TIMEOUT)
            if r.status_code == 200:
                self.session_at = time.time()
                return True
        except Exception:
            pass
        return False

    # ================= 首页 =================
    def homeContent(self, filter=False):
        filters = {}
        for c in self.CLASSES:
            filters[c["type_id"]] = self._build_filter_objects(c["type_id"])
        return {"class": self.CLASSES, "filters": filters}

    def _filter_options(self, tid, key):
        if key == "genre":
            return [{"n": "全部", "v": ""}] + [{"n": g, "v": g} for g in self.GENRES.get(tid, [])]
        if key == "region":
            return [{"n": "全部", "v": ""}] + [{"n": n, "v": v} for v, n in self.REGIONS]
        if key == "year":
            out = [{"n": "全部", "v": ""}]
            for y in self.YEARS:
                out.append({"n": ("2010年代" if y == "2010s" else ("更早" if y == "older" else y)), "v": y})
            return out
        if key == "sort":
            return [{"n": "最近更新", "v": ""}, {"n": "最熱", "v": "hot"}, {"n": "高分", "v": "rating"}]
        if key == "sub":
            return [{"n": n, "v": v} for v, n in self._rank_sub_options()]
        if key == "board":
            # 榜单维度随「类型」联动：电影页给电影榜，剧集页给剧集榜
            return [{"n": n, "v": v} for v, n in self._rank_boards(self._rank_sub_current(tid))]
        if key == "day":
            return [{"n": "全部", "v": ""}, {"n": "今日更新", "v": "today"},
                    {"n": "明日", "v": "1"}, {"n": "未来两天", "v": "2"}]
        if key == "group":
            return [{"n": "全部", "v": ""}] + \
                [{"n": g, "v": g} for g in
                 ["央視", "衛視", "香港", "台灣", "體育", "4K超清"]]
        return []

    def _filter_keys_for(self, tid):
        if tid == "rank":
            return ["sub", "board"]
        if tid == "schedule":
            return ["day"]
        if tid == "live":
            return ["group"]
        keys = ["genre"]
        if tid != "duanju":
            keys.append("region")
        keys.append("year")
        keys.append("sort")
        return keys

    def _build_filter_objects(self, tid):
        name_map = {"genre": "類型", "region": "地區", "year": "年份", "sort": "排序",
                    "sub": "类型", "board": "榜单", "day": "日期", "group": "分组"}
        return [{"key": k, "name": name_map.get(k, k), "value": self._filter_options(tid, k)}
                for k in self._filter_keys_for(tid)]

    def _build_filters_dict(self, tid):
        return {k: self._filter_options(tid, k) for k in self._filter_keys_for(tid)}

    def homeVideoContent(self):
        """OK影视 首页必须实现"""
        videos = []
        try:
            r = self._get(self.HOST + "/", timeout=self.TIMEOUT)
            if r.status_code == 200:
                videos = self._parse_cards(r.text)
        except Exception:
            videos = []
        if not videos:
            try:
                videos = self._parse_flight_cards(self._get(self.HOST + "/").text)
            except Exception:
                videos = []
        if not videos:
            videos = self.categoryContent("duanju", "1", False, None).get("list", [])
        return {"list": videos[:60]}

    # ================= 分类 =================
    def categoryContent(self, tid="duanju", pg="1", filter=False, extend=None):
        tid = str(tid or "duanju")
        try:
            pg_num = int(pg or 1)
        except Exception:
            pg_num = 1
        if pg_num < 1:
            pg_num = 1
        ext = self._safe_dict(extend)

        if tid == "rank":
            self._rank_sub = str(ext.get("sub", "") or "") or "tv"
            return self._rank_content(pg_num, tid, ext)
        if tid == "schedule":
            return self._schedule_content(pg_num, ext)
        if tid == "live":
            return self._live_content(pg_num, ext)

        params = {"page": str(pg_num)}
        genre = str(ext.get("genre", "") or "").strip()
        region = str(ext.get("region", "") or "").strip()
        year = str(ext.get("year", "") or "").strip()
        sort = str(ext.get("sort", "") or "").strip()
        if genre:
            params["genre"] = genre
        if region:
            params["region"] = region
        if year:
            params["year"] = year
        if sort:
            params["sort"] = sort
        if pg_num <= 1:
            params.pop("page", None)

        videos = []
        try:
            r = self._get(self.HOST + "/" + tid, params=params, timeout=self.TIMEOUT)
            if r.status_code == 200:
                videos = self._parse_cards(r.text)
                if not videos:
                    videos = self._parse_flight_cards(r.text)
        except Exception:
            videos = []

        has_next = len(videos) >= 12
        pagecount = min(pg_num + 1 if has_next else pg_num, self.MAX_PAGECOUNT)
        return {
            "list": videos,
            "page": pg_num,
            "pagecount": pagecount,
            "limit": self.PAGE_SIZE,
            "total": pagecount * self.PAGE_SIZE,
            "filters": self._build_filters_dict(tid),
        }

    def _rank_content(self, pg_num, tid="rank", extend=None):
        """排行榜：单一分类，用「榜单」筛选切板块。
        数据源 /rank/{sub}，一次请求拿整页（6 个 tab 共 200 条），本地切 tab。
        子榜页自带 46x69 封面，无需补图。"""
        ext = self._safe_dict(extend)
        sub = str(ext.get("sub", "") or "") or "tv"
        board = str(ext.get("board", "") or "0")
        if sub not in ("tv", "movie", "anime", "variety"):
            sub = "tv"
        valid = set(str(v) for v, _n in self._rank_boards(sub))
        if board not in valid:
            board = "0"
        videos = []
        html = self._rank_html_get(sub)
        if html:
            videos = self._parse_rank_panel(html, sub, board)
        if not videos:
            try:
                r = self._get(self.HOST + "/rank/" + sub, timeout=self.TIMEOUT)
                if r.status_code == 200:
                    self._rank_html[sub] = (r.text, time.time())
                    videos = self._parse_rank_panel(r.text, sub, board)
            except Exception:
                videos = []
        if not videos:
            # 子页失败：退回总榜 /rank 对应板块
            try:
                r2 = self._get(self.HOST + "/rank", timeout=self.TIMEOUT)
                if r2.status_code == 200:
                    videos = self._parse_rank_all(r2.text, sub)
            except Exception:
                videos = []
        return {
            "list": videos,
            "page": pg_num,
            "pagecount": 1,
            "limit": self.PAGE_SIZE,
            "total": len(videos),
            "filters": self._build_filters_dict("rank"),
        }

    def _rank_html_get(self, sub):
        """榜单页缓存 10 分钟（页面 394KB，下载占绝大部分耗时；榜单本身变化很慢）"""
        hit = self._rank_html.get(sub)
        if hit and (time.time() - hit[1]) < 600:
            return hit[0]
        return ""

    def _rank_boards(self, sub):
        """各榜单页的真实 tab（写死比抓取稳，抓错会串数据）"""
        return {
            "tv": [("0", "總榜"), ("1", "陸劇"), ("2", "韓劇"), ("3", "美劇"),
                   ("4", "日劇"), ("5", "港劇")],
            "movie": [("0", "總榜"), ("1", "熱門"), ("2", "華語"), ("3", "歐美"),
                      ("4", "韓國"), ("5", "日本")],
            "anime": [("0", "總榜"), ("1", "陸漫"), ("2", "日漫新番")],
            "variety": [("0", "總榜"), ("1", "大陸綜藝"), ("2", "韓國綜藝")],
        }.get(sub, [])

    def _rank_sub_current(self, tid="rank"):
        """筛选栏构建时拿不到 extend，用上次选择的类型；默认电视剧"""
        sub = getattr(self, "_rank_sub", "") or "tv"
        if sub not in ("tv", "movie", "anime", "variety"):
            sub = "tv"
        return sub

    def _rank_sub_options(self):
        return [("tv", "電視劇"), ("movie", "電影"), ("anime", "動漫"), ("variety", "綜藝")]

    def _rank_item(self, href, seg):
        pic_m = re.search(r'<img[^>]+src="([^"]+)"', seg)
        name_m = re.search(r'font-medium[^"]*"[^>]*>([^<]+)<', seg)
        if not name_m:
            name_m = re.search(r'alt="([^"]+?)海報"', seg)
        meta_m = re.search(r'text-sm text-muted"[^>]*>(.*?)</span>', seg, re.S)
        year = ""
        remarks = ""
        score = ""
        if meta_m:
            raw = meta_m.group(1)
            ym = re.search(r'((?:19|20)\d{2})', raw)
            if ym:
                year = ym.group(1)
            rm = re.search(r'·\s*([^<·]+)', raw)
            if rm:
                remarks = rm.group(1).strip()
            sm = re.search(r'★\s*(?:<!-- -->)?\s*([\d.]+)', raw)
            if sm:
                score = sm.group(1)
        if score:
            remarks = ("%s  ★%s" % (remarks, score)).strip()
        name = name_m.group(1).strip() if name_m else unquote(href.split("/")[-1])
        return {
            "vod_id": href,
            "vod_name": name,
            "vod_pic": self._pic(pic_m.group(1) if pic_m else ""),
            "vod_remarks": remarks,
            "vod_year": year,
        }

    def _parse_rank_panel(self, html, sub, board="0"):
        """从整页里切出指定 tabpanel，解析条目（自带封面）"""
        videos = []
        seen = set()
        valid = set(str(v) for v, _n in self._rank_boards(sub))
        if board not in valid:
            board = "0"
        panel_id = "chart-%s-panel-%s" % (sub, board)
        m = re.search(r'id="' + re.escape(panel_id) + r'"[^>]*>(.*?)(?=<div role="tabpanel"|</section>|$)',
                      html, re.S)
        body = m.group(1) if m else ""
        for im in re.finditer(
                r'<li><a class="group flex items-center gap-3[^"]*"\s+href="([^"]+)"[^>]*>(.*?)</a></li>',
                body, re.S):
            href, seg = im.group(1), im.group(2)
            if href in seen:
                continue
            seen.add(href)
            videos.append(self._rank_item(href, seg))
        if not videos and not body:
            # 结构完全变化才整页扫（保底不空）
            for im in re.finditer(
                    r'<li><a class="group flex items-center gap-3[^"]*"\s+href="([^"]+)"[^>]*>(.*?)</a></li>',
                    html, re.S):
                href, seg = im.group(1), im.group(2)
                if href in seen:
                    continue
                seen.add(href)
                videos.append(self._rank_item(href, seg))
        return videos

    def _parse_rank_all(self, html, sub=""):
        """总榜 /rank 兜底：section 里是紧凑结构（无图）"""
        videos = []
        seen = set()
        for m in re.finditer(r'<section aria-labelledby="chart-([a-z0-9]+)"(.*?)</section>',
                             html, re.S):
            sid, body = m.group(1), m.group(2)
            if sub and sid != sub:
                continue
            for im in re.finditer(
                    r'<li><a class="group flex items-center gap-3[^"]*"\s+href="([^"]+)"[^>]*>(.*?)</a></li>',
                    body, re.S):
                href, seg = im.group(1), im.group(2)
                if href in seen:
                    continue
                seen.add(href)
                name_m = re.search(r'truncate text-sm[^"]*"[^>]*>([^<]+)<', seg) or \
                    re.search(r'>([^<>]{2,60})<', seg)
                rem_m = re.findall(r'truncate text-xs[^"]*"[^>]*>([^<]+)<', seg)
                videos.append({
                    "vod_id": href,
                    "vod_name": name_m.group(1).strip() if name_m
                    else unquote(href.split("/")[-1]),
                    "vod_pic": "",
                    "vod_remarks": rem_m[-1].strip() if rem_m else "",
                    "vod_year": "",
                })
        return videos

    # ================= 追剧日历 =================
    def _schedule_content(self, pg_num, ext=None):
        """追剧日历 /schedule：今日最新更新 + 未来 14 天"""
        ext = self._safe_dict(ext)
        day = str(ext.get("day", "") or "").strip()
        videos = []
        try:
            r = self._get(self.HOST + "/schedule", timeout=self.TIMEOUT)
            if r.status_code == 200:
                videos = self._parse_schedule(r.text, day)
        except Exception:
            videos = []
        return {
            "list": videos,
            "page": pg_num,
            "pagecount": 1,
            "limit": self.PAGE_SIZE,
            "total": len(videos),
            "filters": self._build_filters_dict("schedule"),
        }

    def _parse_schedule(self, html, day=""):
        """追剧日历：按 h2 日期分块。
        块1「今日最新更新快訊」= 今日更新；后面每块是一个未来日期。"""
        videos = []
        seen = set()
        if not html:
            return videos
        parts = re.split(r'<h2[^>]*>', html)
        today = time.strftime("%m月%d日", time.localtime()).lstrip("0")
        for part in parts[1:]:
            cut = part.find("</h2>")
            if cut < 0:
                continue
            title = re.sub(r"<[^>]+>", "", part[:cut])
            title = title.replace("<!-- -->", "").strip()
            body = part[cut:]
            is_today = ("今日" in title)
            dm = re.search(r"(\d{1,2})月(\d{1,2})日", title)
            daylabel = dm.group(0) if dm else ("今日" if is_today else title[:12])
            if day == "today" and not is_today:
                continue
            blocks = re.split(r'<a class="flex gap-3 rounded-xl bg-surface', body)
            for block in blocks[1:]:
                hm = re.match(r'[^>]*href="([^"]+)"', block)
                if not hm:
                    continue
                href = hm.group(1)
                if href in seen:
                    continue
                seg = href.split("/")[1] if "/" in href[1:] else ""
                if seg not in ("duanju", "movie", "tv", "anime", "variety", "documentary"):
                    continue
                seen.add(href)
                pic_m = re.search(r'<img[^>]+src="([^"]+)"', block)
                name_m = re.search(r'<p class="truncate font-medium">([^<]+)<', block)
                rem_m = re.search(r'class="[^"]*text-sm text-accent[^"]*">([^<]+)<', block)
                meta_m = re.search(r'class="text-xs text-faint">(.*?)</p>', block, re.S)
                meta = re.sub(r"<[^>]+>", "", meta_m.group(1)) if meta_m else ""
                meta = meta.replace("<!-- -->", "").strip()
                rem = rem_m.group(1).strip() if rem_m else ""
                videos.append({
                    "vod_id": href,
                    "vod_name": name_m.group(1).strip() if name_m
                    else unquote(href.split("/")[-1]),
                    "vod_pic": self._pic(pic_m.group(1) if pic_m else ""),
                    "vod_remarks": ("%s %s" % (daylabel, rem)).strip(),
                    "vod_content": meta,
                })
        return videos

    # ================= 直播 =================
    def _live_content(self, pg_num, ext=None):
        ext = self._safe_dict(ext)
        group = str(ext.get("group", "") or "").strip()
        chans = self._live_channels()
        if group:
            chans = [c for c in chans if c.get("group") == group]
        return {
            "list": chans,
            "page": pg_num,
            "pagecount": 1,
            "limit": self.PAGE_SIZE,
            "total": len(chans),
            "filters": self._build_filters_dict("live"),
        }

    def _live_channels(self):
        """从 /live 页面内嵌 JSON 提取频道（转义形式）。
        每个频道可能有多个源：hls 桥接 / youtube，按可用性排序全部带上。"""
        out = []
        try:
            r = self._get(self.HOST + "/live", timeout=self.TIMEOUT)
            if r.status_code != 200:
                return out
            plain = r.text.replace('\\"', '"')
            start = plain.find('"channels":[{')
            if start < 0:
                return out
            k = plain.find("[", start)
            depth = 0
            begin = None
            end = None
            for i in range(k, min(len(plain), k + 400000)):
                c = plain[i]
                if c == "[":
                    depth += 1
                    if begin is None:
                        begin = i
                elif c == "]":
                    depth -= 1
                    if depth == 0:
                        end = i + 1
                        break
            if not begin or not end:
                return out
            arr = json.loads(plain[begin:end])
        except Exception:
            return out
        for c in arr if isinstance(arr, list) else []:
            if not isinstance(c, dict):
                continue
            name = str(c.get("name") or "").strip()
            if not name:
                continue
            urls = []
            yt = []
            for s in (c.get("sources") or []):
                if not isinstance(s, dict):
                    continue
                t = str(s.get("type") or "")
                u = str(s.get("url") or "").strip()
                if t == "hls" and u:
                    urls.append(u)
                elif t == "youtube":
                    vid = str(s.get("videoId") or "").strip()
                    if vid:
                        yt.append("https://www.youtube.com/watch?v=" + vid)
            urls.extend(yt)
            if not urls:
                continue
            out.append({
                "vod_id": "live:" + str(c.get("id") or name),
                "vod_name": name,
                "vod_pic": "",
                "vod_remarks": str(c.get("group") or ""),
                "vod_play_from": "直播",
                "vod_play_url": "#".join(
                    ["线路%d$%s" % (i + 1, u) for i, u in enumerate(urls)]),
                "group": str(c.get("group") or ""),
            })
        return out

    def liveContent(self):
        """壳的直播接口：按分组返回频道与多线路"""
        chans = self._live_channels()
        groups = {}
        for c in chans:
            groups.setdefault(c.get("group") or "其他", []).append(c)
        result = []
        for gname, items in groups.items():
            chs = []
            for it in items:
                urls = [x.split("$")[-1] for x in it.get("vod_play_url", "").split("#")
                        if "$" in x]
                if not urls:
                    continue
                chs.append({"name": it["vod_name"], "urls": urls})
            if chs:
                result.append({"group": gname, "channels": chs})
        return {"class": [{"type_id": g["group"], "type_name": g["group"]} for g in result],
                "list": result}

    def detailContent(self, ids=None):
        ids = self._safe_list(ids)
        if not ids:
            return {"list": []}
        key = str(ids[0]).strip()
        if not key:
            return {"list": []}

        work_id = key if key.isdigit() else None
        path = "" if key.isdigit() else key
        html = ""
        meta = {}

        # 1) 抓详情页（拿 workId + JSON-LD）
        if path:
            try:
                if not path.startswith("/"):
                    path = "/" + path
                r = self._get(self.HOST + path, timeout=self.TIMEOUT)
                if r.status_code == 200:
                    html = r.text
            except Exception:
                html = ""

        if html:
            if work_id is None:
                work_id = self._extract_work_id(html)
            meta = self._parse_detail_meta(html, path)

        if not work_id:
            # 没有 id 只能给壳一个网页，让 WebView 嗅探
            return {"list": [self._fallback_detail(key, path, meta)]}

        self.id_cache[path or key] = work_id

        # 2) 取线路 + 分集
        lines = []
        data = self._api_json("/api/lines/%s" % work_id, referer=self.HOST + (path or "/"))
        if isinstance(data, dict) and isinstance(data.get("lines"), list):
            lines = data["lines"]
        if not lines and html:
            lines = self._lines_from_html(html)
        if not lines:
            lines = self._lines_from_episodes(work_id)

        play_from, play_url = self._build_play(lines, work_id, meta)

        vod = {
            "vod_id": path or str(work_id),
            "vod_name": meta.get("name") or "未知影片",
            "vod_pic": self._pic(meta.get("pic", "")),
            "vod_year": meta.get("year", ""),
            "vod_area": meta.get("area", ""),
            "vod_lang": meta.get("lang", ""),
            "vod_remarks": meta.get("remarks", ""),
            "vod_actor": meta.get("actor", ""),
            "vod_director": meta.get("director", ""),
            "vod_content": meta.get("content", ""),
            "vod_play_from": play_from,
            "vod_play_url": play_url,
        }
        return {"list": [vod]}

    def _fallback_detail(self, key, path, meta):
        return {
            "vod_id": key,
            "vod_name": meta.get("name") or key,
            "vod_pic": self._pic(meta.get("pic", "")),
            "vod_year": meta.get("year", ""),
            "vod_content": meta.get("content", "") or "线路接口暂不可用，已回退网页解析。",
            "vod_remarks": meta.get("remarks", ""),
            "vod_play_from": "网页解析",
            "vod_play_url": "正片$" + (self.HOST + (path or "/")),
        }

    def _extract_work_id(self, html):
        """详情页里 RSC 数据是转义形式：\\"id\\":155658,\\"kind\\":\\"tv\\" """
        pats = [
            r'window\.__kpEarlyLines\s*=\s*\{\s*"id"\s*:\s*(\d+)',
            r'\\"id\\":(\d+),\\"kind\\":\\"(?:short|movie|tv|anime|variety|documentary)\\"',
            r'"id":(\d+),"kind":"(?:short|movie|tv|anime|variety|documentary)"',
            r'\\"warmLinesId\\":(\d+)',
            r'"warmLinesId":(\d+)',
            r'search-card-(\d+)',
        ]
        for p in pats:
            m = re.search(p, html)
            if m:
                return m.group(1)
        return None

    def _parse_detail_meta(self, html, path):
        meta = {"name": "", "pic": "", "year": "", "area": "", "lang": "",
                "remarks": "", "actor": "", "director": "", "content": ""}
        # JSON-LD
        for m in re.finditer(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S):
            raw = m.group(1)
            try:
                data = json.loads(raw)
            except Exception:
                continue
            graphs = data.get("@graph") if isinstance(data, dict) else None
            if not isinstance(graphs, list):
                graphs = [data] if isinstance(data, dict) else []
            for g in graphs:
                if not isinstance(g, dict):
                    continue
                t = g.get("@type")
                if t not in ("TVSeries", "Movie", "TVSeason", "CreativeWork", "VideoObject"):
                    continue
                if not meta["name"]:
                    meta["name"] = str(g.get("name") or "")
                if not meta["pic"]:
                    img = g.get("image")
                    if isinstance(img, list):
                        img = img[0] if img else ""
                    if isinstance(img, dict):
                        img = img.get("url", "")
                    meta["pic"] = str(img or "")
                if not meta["content"]:
                    meta["content"] = str(g.get("description") or "")
                if not meta["actor"]:
                    actors = g.get("actor") or []
                    names = []
                    for a in actors if isinstance(actors, list) else []:
                        if isinstance(a, dict) and a.get("name"):
                            names.append(str(a["name"]))
                    meta["actor"] = " / ".join(names)
                if not meta["director"]:
                    ds = g.get("director") or []
                    names = []
                    for a in ds if isinstance(ds, list) else []:
                        if isinstance(a, dict) and a.get("name"):
                            names.append(str(a["name"]))
                    meta["director"] = " / ".join(names)
                if not meta["area"]:
                    cos = g.get("countryOfOrigin") or []
                    names = []
                    for a in cos if isinstance(cos, list) else []:
                        if isinstance(a, dict) and a.get("name"):
                            names.append(str(a["name"]))
                    meta["area"] = " / ".join(names)
                genres = g.get("genre") or []
                if genres and not meta.get("genre"):
                    meta["genre"] = " / ".join([str(x) for x in genres if x])
                if not meta["remarks"]:
                    num = g.get("numberOfEpisodes")
                    if isinstance(num, int) and num > 0:
                        meta["remarks"] = "全%d集" % num
                if not meta["year"]:
                    dm = str(g.get("datePublished") or g.get("dateModified") or "")
                    ym = re.search(r'(19|20)\d{2}', dm)
                    if ym:
                        meta["year"] = ym.group(0)
                if not meta["lang"]:
                    meta["lang"] = str(g.get("inLanguage") or "")

        # 页面补充：RSC 数据是转义形式，统一反转义后再找
        plain = html.replace('\\"', '"')
        if not meta["year"]:
            m = re.search(r'"year"\s*:\s*((?:19|20)\d{2})', plain)
            if m:
                meta["year"] = m.group(1)
        if not meta["remarks"]:
            m = re.search(r'"latestLabel"\s*:\s*"([^"]+)"', plain) or \
                re.search(r'"status"\s*:\s*"([^"]+)"', plain)
            if m:
                meta["remarks"] = m.group(1)
        if not meta["actor"]:
            m = re.search(r'"label"\s*:\s*"主演"\s*,\s*"value"\s*:\s*"([^"]+)"', plain)
            if m:
                meta["actor"] = m.group(1)
        if not meta["director"]:
            m = re.search(r'"label"\s*:\s*"導演"\s*,\s*"value"\s*:\s*"([^"]+)"', plain) or \
                re.search(r'"label"\s*:\s*"导演"\s*,\s*"value"\s*:\s*"([^"]+)"', plain)
            if m:
                meta["director"] = m.group(1)
        if not meta["content"]:
            m = re.search(r'"overview"\s*:\s*"([^"]{4,600})"', plain)
            if m:
                meta["content"] = m.group(1)
        if not meta["name"] and path:
            meta["name"] = unquote(path.rstrip("/").split("/")[-1])
        # 简介兜底
        extra = []
        if meta.get("genre"):
            extra.append("类型：" + meta["genre"])
        if meta["area"]:
            extra.append("地区：" + meta["area"])
        if meta["actor"]:
            extra.append("主演：" + meta["actor"])
        if meta["director"]:
            extra.append("导演：" + meta["director"])
        if extra:
            head = meta["content"] or ""
            meta["content"] = ("\n".join(extra) + ("\n\n" + head if head else "")).strip()
        return meta

    def _lines_from_html(self, html):
        """详情页内嵌 preview.lines（只有分集名，没有地址）；RSC 数据是转义形式"""
        cand = []
        for pat in (r'\\"preview\\":\{\\"lines\\":(\[.*?\])\}',
                    r'"preview"\s*:\s*\{\s*"lines"\s*:\s*(\[.*?\])\s*\}'):
            m = re.search(pat, html, re.S)
            if not m:
                continue
            raw = m.group(1)
            try:
                arr = json.loads(raw.replace('\\"', '"'))
            except Exception:
                try:
                    arr = json.loads(raw)
                except Exception:
                    continue
            if isinstance(arr, list) and arr:
                cand = arr
                break
        out = []
        for L in cand:
            if not isinstance(L, dict):
                continue
            names = L.get("names") or []
            eps = []
            for n in (names if isinstance(names, list) else []):
                eps.append({"name": str(n), "url": ""})
            if not eps:
                continue
            out.append({
                "sourceId": L.get("sourceId"),
                "sourceName": L.get("sourceName"),
                "season": L.get("season") or 1,
                "remarks": L.get("remarks"),
                "episodes": eps,
            })
        return out

    def _lines_from_episodes(self, work_id):
        """兜底：/api/episodes/{id} 只有分集名，地址自己拼 /api/play 路径"""
        data = self._api_json("/api/episodes/%s" % work_id)
        if not isinstance(data, dict):
            return []
        out = []
        for L in (data.get("lines") or []):
            if not isinstance(L, dict):
                continue
            season = L.get("season") or 1
            src = L.get("sourceId") or ""
            count = int(L.get("count") or 0)
            names = L.get("names")
            if not isinstance(names, list) or not names:
                names = ["第%d集" % (i + 1) for i in range(count)]
            eps = []
            for i, n in enumerate(names):
                eps.append({"name": str(n),
                            "url": "/api/play/%s/%d/%d?src=%s" % (work_id, int(season), i + 1, src)})
            out.append({"sourceId": src, "sourceName": L.get("sourceName"),
                        "season": season, "remarks": L.get("remarks"), "episodes": eps})
        return out

    # 采集线路最多保留几条（用户要求：只要前两条）
    MAX_COLLECT_LINES = 2

    def _build_play(self, lines, work_id, meta):
        """线路 -> vod_play_from / vod_play_url
        规则：
          1) 官方无广告线路（sourceId 以 official: 开头 / preferred=true）全部保留，排最前
          2) 采集线路只保留前 MAX_COLLECT_LINES 条
          3) 官方线路一条都没有时，采集线路放宽到 4 条兜底
        """
        official = []
        collect = []
        for L in lines:
            if not isinstance(L, dict):
                continue
            eps = L.get("episodes") or []
            if not isinstance(eps, list) or not eps:
                continue
            season = L.get("season") or 1
            try:
                season = int(season)
            except Exception:
                season = 1
            src = str(L.get("sourceId") or "")
            is_off = src.startswith("official:") or L.get("preferred") is True
            (official if is_off else collect).append((L, eps, season, src, is_off))

        if not official:
            collect = collect[:max(self.MAX_COLLECT_LINES, 4)]
        else:
            collect = collect[:self.MAX_COLLECT_LINES]
        groups = official + collect
        if not groups:
            return "", ""

        season_set = set()
        src_seasons = {}
        for L, eps, season, src, _off in groups:
            season_set.add(season)
            src_seasons.setdefault(src, set()).add(season)

        multi_season = len(season_set) > 1
        froms = []
        urls = []
        used = {}
        for L, eps, season, src, is_off in groups:
            base = str(L.get("sourceName") or src or "線路")
            if is_off:
                # 官方线路显式标注，方便用户一眼区分
                if not base.startswith("官方"):
                    base = "官方·" + base
            name = base
            if multi_season and len(src_seasons.get(src, set())) > 1:
                name = "%s S%d" % (name, season)
            remarks = L.get("remarks")
            if remarks and str(remarks) not in name:
                name = "%s·%s" % (name, remarks)
            cnt = used.get(name, 0)
            used[name] = cnt + 1
            if cnt:
                name = "%s(%d)" % (name, cnt + 1)

            items = []
            for i, ep in enumerate(eps):
                if isinstance(ep, dict):
                    ename = str(ep.get("name") or ("第%d集" % (i + 1)))
                    eurl = str(ep.get("url") or "")
                else:
                    ename = "第%d集" % (i + 1)
                    eurl = str(ep)
                if not eurl:
                    eurl = "/api/play/%s/%d/%d?src=%s" % (work_id, season, i + 1, src)
                pid = eurl if eurl.startswith("http") else ("P" + eurl)
                items.append("%s$%s" % (ename.replace("$", " ").replace("#", " "), pid))
            if not items:
                continue
            froms.append(name)
            urls.append("#".join(items))

        return "$$$".join(froms), "$$$".join(urls)

    # ================= 搜索 =================
    def searchContent(self, key="", quick=False, pg="1"):
        key = (key or "").strip()
        if not key:
            return {"list": []}
        videos = self._search_suggest(key)
        if not videos:
            videos = self._search_page(key)
        return {"list": videos}

    def searchContentPage(self, key="", quick=False, pg="1"):
        return self.searchContent(key, quick, pg)

    def _search_suggest(self, key):
        videos = []
        seen = set()
        data = self._api_json("/api/suggest?q=%s" % quote(key, safe=""), retry=False)
        if not isinstance(data, list):
            return videos
        for it in data:
            if not isinstance(it, dict):
                continue
            href = str(it.get("href") or "")
            if not href.startswith("/"):
                continue
            if href.split("/")[1] not in ("duanju", "movie", "tv", "anime", "variety", "documentary"):
                continue
            href = href.split("#")[0]
            if href in seen:
                continue
            seen.add(href)
            name = str(it.get("name") or "")
            if not name:
                continue
            videos.append({
                "vod_id": href,
                "vod_name": name,
                "vod_pic": self._pic(str(it.get("poster") or "")),
                "vod_remarks": str(it.get("label") or it.get("kindLabel") or ""),
                "vod_year": str(it.get("year") or ""),
            })
        return videos

    def _search_page(self, key):
        videos = []
        try:
            r = self._get(self.HOST + "/search", params={"q": key}, timeout=self.TIMEOUT)
            if r.status_code != 200:
                return videos
            html = r.text
        except Exception:
            return videos
        seen = set()
        for m in re.finditer(r'<article id="search-card-(\d+)"(.*?)</article>', html, re.S):
            body = m.group(2)
            hm = re.search(r'href="(/(?:duanju|movie|tv|anime|variety|documentary)/[^"#]+)', body)
            if not hm:
                continue
            href = hm.group(1)
            if href in seen:
                continue
            seen.add(href)
            nm = re.search(r'<img[^>]+src="([^"]+)"[^>]*alt="([^"]*)"', body) or \
                re.search(r'alt="([^"]*)"[^>]*src="([^"]+)"', body)
            pic = ""
            name = ""
            if nm:
                if nm.lastindex == 2:
                    a, b = nm.group(1), nm.group(2)
                    if a.startswith("http"):
                        pic, name = a, b
                    else:
                        name, pic = a, b
            if not name:
                nm2 = re.search(r'class="[^"]*truncate[^"]*text-base[^"]*"[^>]*>(.*?)</a>', body, re.S)
                if nm2:
                    name = re.sub(r"<[^>]+>", "", nm2.group(1)).strip()
            rem = re.search(r'>((?:全|更新至|第)\d+[^<]*)<', body)
            videos.append({
                "vod_id": href,
                "vod_name": name or unquote(href.split("/")[-1]),
                "vod_pic": self._pic(pic),
                "vod_remarks": rem.group(1).strip() if rem else "",
            })
        return videos

    # ================= 播放 =================
    def playerContent(self, flag="", id="", vipFlags=None):
        pid = str(id or "").strip()
        if not pid:
            return {"parse": 1, "url": "", "msg": "空 id"}

        header = {
            "User-Agent": UA_PC,
            "Referer": self.HOST + "/",
            "Accept": "*/*",
        }

        # 1) 直链（部分线路接口直接给 CDN 地址）
        if pid.startswith("http"):
            return self._play_result(pid, header, "")

        # 2) 站内虚拟播放路径
        if pid.startswith("P"):
            path = pid[1:]
        elif pid.startswith("/"):
            path = pid
        else:
            return {"parse": 1, "url": pid, "header": header}

        if not path.startswith("/"):
            path = "/" + path

        url, kind = self._resolve_play(path)
        if not url:
            # 2.1 重建播放会话再试
            self._ensure_play_session(force=True)
            url, kind = self._resolve_play(path)
        if not url:
            # 2.2 同集跨线路兜底：这条线没源，换别的线
            url, kind = self._cross_line(path)
        if url:
            return self._play_result(url, header, kind)

        # 3) 全失败：交给壳 WebView 嗅探
        m = re.search(r'/api/play/(\d+)/(\d+)/(\d+)', path)
        if m:
            web = "%s/?play=1&ep=%s" % (self.HOST, m.group(3))
            return {"parse": 1, "url": web, "header": header, "msg": "解析失败，回退网页"}
        return {"parse": 1, "url": self.HOST + "/", "header": header, "msg": "解析失败"}

    def _resolve_play(self, path):
        """调 /api/play/... 拿真实地址，返回 (url, kind)"""
        try:
            self._ensure_play_session()
            data = self._api_json(path, referer=self.HOST + "/")
            if isinstance(data, dict):
                u = data.get("url")
                if isinstance(u, str) and u.startswith("http"):
                    return u, str(data.get("kind") or "")
        except Exception:
            pass
        return None, ""

    def _cross_line(self, path):
        """同集换线路：/api/play/{id}/{season}/{idx}?src=xxx -> 遍历该作品所有线路"""
        m = re.search(r'/api/play/(\d+)/(\d+)/(\d+)', path)
        if not m:
            return None, ""
        work_id, season, idx = m.group(1), int(m.group(2)), int(m.group(3))
        data = self._api_json("/api/lines/%s" % work_id)
        if not isinstance(data, dict):
            return None, ""
        lines = data.get("lines") or []
        if not isinstance(lines, list):
            return None, ""
        tried = set()
        # 先同季，再其它季
        ordered = [L for L in lines if isinstance(L, dict) and int(L.get("season") or 1) == season]
        ordered += [L for L in lines if isinstance(L, dict) and int(L.get("season") or 1) != season]
        for L in ordered:
            eps = L.get("episodes") or []
            if not isinstance(eps, list) or len(eps) < idx:
                continue
            ep = eps[idx - 1] if idx - 1 < len(eps) else None
            if not isinstance(ep, dict):
                continue
            cand = str(ep.get("url") or "")
            if not cand or cand in tried:
                continue
            tried.add(cand)
            if cand.startswith("http"):
                return cand, ""
            p = cand if cand.startswith("/") else ("/" + cand)
            u, k = self._resolve_play(p)
            if u:
                return u, k
        return None, ""

    def _play_result(self, url, header, kind=""):
        low = url.lower()
        kind = (kind or "").lower()
        direct = (kind in ("hls", "mp4", "flv", "m3u8")) or \
            any(k in low for k in (".m3u8", ".mp4", ".flv", ".mkv", "video/tos",
                                   "mime_type=video", "/play/", "playlist"))
        if direct:
            h = dict(header)
            # 头条/字节系 CDN 偶尔要 UA，不带 Referer 更稳
            if "toutiaovod" in low or "bytetos" in low or "onewsvod" in low:
                h.pop("Referer", None)
            return {"parse": 0, "url": url, "header": h}
        return {"parse": 1, "url": url, "header": header}

    def isVideoFormat(self, url):
        u = (url or "").lower()
        for k in (".m3u8", ".mp4", ".flv", ".mkv", ".ts"):
            if k in u:
                return True
        return False

    def manualVideoCheck(self):
        return False

    # ================= 列表解析 =================
    def _parse_cards(self, html):
        """列表页卡片：<a class="group block min-w-0" href="/xxx/yyy">…</a>"""
        videos = []
        seen = set()
        if not html:
            return videos
        blocks = re.split(r'<a class="group block min-w-0"', html)
        for block in blocks[1:]:
            hm = re.match(r'\s*href="([^"]+)"', block)
            if not hm:
                continue
            href = hm.group(1)
            if not href.startswith("/"):
                continue
            seg = href.split("/")[1] if "/" in href[1:] else ""
            if seg not in ("duanju", "movie", "tv", "anime", "variety", "documentary"):
                continue
            if href in seen:
                continue
            name_m = re.search(r'class="pc-name"[^>]*>([^<]+)<', block)
            pic_m = re.search(r'<img[^>]+src="([^"]+)"', block)
            tag_m = re.search(r'class="pc-tag"[^>]*>([^<]+)<', block)
            meta_m = re.search(r'class="pc-meta"[^>]*>(.*?)</p>', block, re.S)
            if not name_m:
                alt_m = re.search(r'alt="([^"]+)"', block)
                if not alt_m:
                    continue
                name = alt_m.group(1)
            else:
                name = name_m.group(1)
            name = name.strip()
            if not name:
                continue
            seen.add(href)
            year = ""
            score = ""
            if meta_m:
                raw = meta_m.group(1)
                ym = re.search(r'((?:19|20)\d{2})', raw)
                if ym:
                    year = ym.group(1)
                sm = re.search(r'★\s*(?:<!-- -->)?\s*([\d.]+)', raw)
                if sm:
                    score = sm.group(1)
            remarks = tag_m.group(1).strip() if tag_m else ""
            if score:
                remarks = ("%s  ★%s" % (remarks, score)).strip()
            videos.append({
                "vod_id": href,
                "vod_name": name,
                "vod_pic": self._pic(pic_m.group(1) if pic_m else ""),
                "vod_remarks": remarks,
                "vod_year": year,
            })
        return videos

    def _parse_flight_cards(self, html):
        """兜底：解码 Next.js RSC flight 里的卡片（HTML 结构变化时用）"""
        videos = []
        if not html:
            return videos
        buf = []
        for m in re.finditer(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', html, re.S):
            raw = m.group(1)
            try:
                buf.append(json.loads('"' + raw + '"'))
            except Exception:
                buf.append(raw)
        data = "".join(buf)
        if not data:
            return videos
        seen = set()
        pat = re.compile(
            r'"href":"(/(?:duanju|movie|tv|anime|variety|documentary)/[^"]+)"[^}]*?'
            r'"warmLinesId":(\d+)', re.S)
        for m in pat.finditer(data):
            href = m.group(1)
            if href in seen:
                continue
            seen.add(href)
            # 在 href 附近找图片与片名
            start = m.start()
            seg = data[start:start + 1400]
            pic_m = re.search(r'"src":"(https://[^"]+\.(?:jpg|png|webp)[^"]*)"', seg)
            name_m = re.search(r'"className":"pc-name","children":"([^"]+)"', seg) or \
                re.search(r'"alt":"([^"]+?)海報"', seg)
            tag_m = re.search(r'"className":"pc-tag","children":"([^"]+)"', seg)
            videos.append({
                "vod_id": href,
                "vod_name": name_m.group(1) if name_m else unquote(href.split("/")[-1]),
                "vod_pic": self._pic(pic_m.group(1) if pic_m else ""),
                "vod_remarks": tag_m.group(1) if tag_m else "",
            })
        return videos

    # ================= 图片 =================
    def _pic(self, url):
        url = (url or "").strip()
        if not url:
            return ""
        if url.startswith("//"):
            url = "https:" + url
        if not url.startswith("http"):
            return url
        # 安卓4：壳的 Glide 走自己的网络，本地代理更稳
        try:
            gp = getattr(self, "getProxyUrl", None)
            if callable(gp):
                base = gp(True)
                if base and isinstance(base, str) and base.startswith("http"):
                    sep = "&" if "?" in base else "?"
                    return base + sep + "url=" + quote(url, safe="") + "&type=img"
        except Exception:
            pass
        return url

    def localProxy(self, param):
        """壳的本地代理：图片/清单下载，返回 [status, ctype, body, headers]"""
        p = param
        if isinstance(p, str):
            p = self._safe_dict(p)
            if not p and "url=" in str(param):
                try:
                    p = {k: v[0] for k, v in
                         __import__("urllib.parse", fromlist=["parse"]).parse_qs(
                             str(param).split("?", 1)[-1]).items()}
                except Exception:
                    p = {}
        if not isinstance(p, dict):
            return [404, "text/plain", b"", {}]
        url = p.get("url") or p.get("u") or ""
        if isinstance(url, list):
            url = url[0] if url else ""
        url = unquote(str(url or ""))
        if not url.startswith("http"):
            return [404, "text/plain", b"", {}]
        ctype = "image/jpeg"
        body = b""
        try:
            r = self._get(url, headers={
                "User-Agent": "okhttp/3.12.0",
                "Accept": "image/avif,image/webp,image/*,*/*;q=0.8",
                "Referer": self.HOST + "/",
            }, timeout=20)
            if r.status_code == 200 and r.content:
                body = r.content
                ctype = r.headers.get("content-type") or "image/jpeg"
        except Exception:
            body = b""
        if not body:
            # 换 UA 再试
            try:
                r = self._get(url, headers={"User-Agent": UA_PC}, timeout=20)
                if r.status_code == 200 and r.content:
                    body = r.content
                    ctype = r.headers.get("content-type") or "image/jpeg"
            except Exception:
                body = b""
        if not body:
            return [404, "text/plain", b"", {}]
        return [200, ctype, body, {}]


# ================= Termux / 桌面本地测试 =================
if __name__ == "__main__":
    spider = Spider()
    spider.init()
    try:
        hv = spider.homeVideoContent().get("list", [])
        print("0. homeVideoContent:", len(hv), hv[0]["vod_name"] if hv else "-")

        hc = spider.homeContent(True)
        print("1. 分类:", len(hc.get("class", [])),
              [c["type_name"] for c in hc["class"]])

        res = spider.categoryContent("duanju", "1", True, {"sort": "hot"})
        print("2. categoryContent pagecount:", res.get("pagecount"),
              "| filters 是 dict:", isinstance(res.get("filters"), dict),
              "| 条数:", len(res.get("list", [])))

        res2 = spider.categoryContent("movie", "1", True, '{"genre":"動作","year":"2025"}')
        print("3. extend=JSON字符串 条数:", len(res2.get("list", [])))

        res3 = spider.categoryContent("tv", "2", True, None)
        print("4. extend=None page2 条数:", len(res3.get("list", [])))

        sr = spider.searchContent("婚")
        print("5. searchContent 条数:", len(sr.get("list", [])))

        if hv:
            vid = hv[0]["vod_id"]
            d1 = spider.detailContent([vid]).get("list", [])
            print("6. detailContent ids=list:", len(d1))
            d2 = spider.detailContent(vid).get("list", [])
            if d2:
                froms = d2[0]["vod_play_from"].split("$$$")
                urls = d2[0]["vod_play_url"].split("$$$")
                print("7. 线路数", len(froms),
                      "| 官方", len([f for f in froms if f.startswith("官方")]),
                      "| 采集", len([f for f in froms if not f.startswith("官方")]))
                ok = 0
                for f, u in list(zip(froms, urls))[:3]:
                    pid = u.split("#")[0].split("$")[-1]
                    if spider.playerContent(f, pid).get("parse") == 0:
                        ok += 1
                print("8. playerContent 前3线直链:", ok, "/3")

        print("9. 排行榜（单分类 + 类型/榜单筛选）")
        for ext in (None, {"sub": "movie"}, {"sub": "movie", "board": "2"},
                    {"sub": "anime", "board": "2"}, {"sub": "variety", "board": "1"}):
            t0 = time.time()
            rr = spider.categoryContent("rank", "1", True, ext)
            nopic = len([x for x in rr["list"] if not x["vod_pic"]])
            print("     %-34s 条数 %2d 无图 %d %.1fs" %
                  (str(ext), len(rr["list"]), nopic, time.time() - t0))

        sc = spider.categoryContent("schedule", "1", True, None)
        print("10. 追剧日历 条数:", len(sc.get("list", [])))

        lv = spider.categoryContent("live", "1", True, None)
        print("11. 直播 频道:", len(lv.get("list", [])),
              "| 分组:", len(spider.liveContent().get("class", [])))
    finally:
        spider.destroy()
