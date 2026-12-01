"""
@header({
  searchable: 1,
  filterable: 1,
  quickSearch: 1,
  title: '热播APP',
  lang: 'hipy'
})
"""

import json
import re
import sys
import time
import html as _html
import requests
from base64 import b64decode, b64encode
from Crypto.Hash import MD5
sys.path.append('..')
from base.spider import Spider


def _plain(text):
    """去 HTML 标签取纯文本（替代 pyquery 的 pq(...).text()）"""
    text = _html.unescape(re.sub(r'<[^>]+>', ' ', str(text or '')))
    return re.sub(r'\s+', ' ', text).strip()

class Spider(Spider):

    def init(self, extend=""):
        pass

    def getName(self):
        pass

    def getProxyUrl(self):
        # 安卓 Pyramid 用这个占位符，外壳会替换成真实本地代理地址
        return 'http://127.0.0.1:UndCover/proxy?do=py'

    def isVideoFormat(self, url):
        pass

    def manualVideoCheck(self):
        pass

    def destroy(self):
        pass

    host='http://v.rbotv.cn'

    headers = {
        'User-Agent': 'okhttp-okgo/jeasonlzy',
        'Accept-Language': 'zh-CN,zh;q=0.8'
    }

    def homeContent(self, filter):
        data=requests.post(f'{self.host}/v3/type/top_type',headers=self.headers,files=self.getfiles({'': (None, '')})).json()
        result = {}
        classes = []
        filters = {}
        for k in data['data']['list']:
            classes.append({
                'type_name': k['type_name'],
                'type_id': k['type_id']
            })
            fts = []
            for i,x in k.items():
                if isinstance(x, list) and len(x)>2:
                    fts.append({
                        'name': i,
                        'key': i,
                        'value': [{'n': j, 'v': j} for j in x if j and j!= '全部']
                    })
            if len(fts):filters[k['type_id']] = fts
        result['class'] = classes
        result['filters'] = filters
        return result

    def homeVideoContent(self):
        data=requests.post(f'{self.host}/v3/type/tj_vod',headers=self.headers,files=self.getfiles({'': (None, '')})).json()
        return {'list':self.getv(data['data']['cai']+data['data']['loop'])}

    def categoryContent(self, tid, pg, filter, extend):
        files = {
            'type_id': (None, tid),
            'limit': (None, '12'),
            'page': (None, pg)
        }
        for k,v in extend.items():
            if k=='extend':k='class'
            files[k] = (None, v)
        data=requests.post(f'{self.host}/v3/home/type_search',headers=self.headers,files=self.getfiles(files)).json()
        result = {}
        result['list'] = self.getv(data['data']['list'])
        result['page'] = pg
        result['pagecount'] = 9999
        result['limit'] = 90
        result['total'] = 999999
        return result

    def detailContent(self, ids):
        data=requests.post(f'{self.host}/v3/home/vod_details',headers=self.headers,files=self.getfiles({'vod_id': (None, ids[0])})).json()
        v=data['data']
        vod = {
            'vod_name': v.get('vod_name'),
            'type_name': v.get('type_name'),
            'vod_year': v.get('vod_year'),
            'vod_area': v.get('vod_area'),
            'vod_remarks': v.get('vod_remarks'),
            'vod_actor': v.get('vod_actor'),
            'vod_director': v.get('vod_director'),
            'vod_content': _plain(v.get('vod_content', '无') or '无')
        }
        n,p=[],[]
        for o,i in enumerate(v['vod_play_list']):
            urls = i.get('urls') or []
            if not urls:
                continue
            parse_urls = i.get('parse_urls') or []
            flag = str(i.get('flag') or '')
            u0 = str(urls[0].get('url') or '')
            # 解析型线路（url 是 NBY-xxx 这种 token）如果解析服务不可用，
            # 这条线路整条都放不出来，直接跳过，免得用户点了首条黑屏。
            if parse_urls and not u0.startswith('http'):
                if not self._line_alive(parse_urls, u0):
                    continue
            n.append(f"线路{len(n)+1}({flag})")
            c=[]
            for j in urls:
                d={'url':j.get('url'),'p':i.get('parse_urls'),'r':i.get('referer'),'u':i.get('ua')}
                c.append(f"{j.get('name')}${self.e64(json.dumps(d))}")
            p.append('#'.join(c))
        # 兜底：万一全被过滤掉，退回原始列表，别让详情页空白
        if not n:
            for o,i in enumerate(v['vod_play_list']):
                urls = i.get('urls') or []
                if not urls:
                    continue
                n.append(f"线路{len(n)+1}({i.get('flag')})")
                c=[]
                for j in urls:
                    d={'url':j.get('url'),'p':i.get('parse_urls'),'r':i.get('referer'),'u':i.get('ua')}
                    c.append(f"{j.get('name')}${self.e64(json.dumps(d))}")
                p.append('#'.join(c))
        vod.update({'vod_play_from':'$$$'.join(n),'vod_play_url':'$$$'.join(p)})
        return {'list':[vod]}

    def _line_alive(self, parse_urls, token):
        """解析型线路探活：解析接口欠费/失效时返回 False"""
        try:
            ok, _ = self._probe_parse(parse_urls[0], token, self.headers, timeout=6)
            return ok
        except Exception:
            return False

    def searchContent(self, key, quick, pg="1"):
        files = {
            'limit': (None, '12'),
            'page': (None, pg),
            'keyword': (None, key),
        }
        data=requests.post(f'{self.host}/v3/home/search',headers=self.headers,files=self.getfiles(files)).json()
        return {'list':self.getv(data['data']['list']),'page':pg}

    def playerContent(self, flag, id, vipFlags):
        ids=json.loads(self.d64(id))
        url=ids['url']
        h={}
        if ids.get('r'):
            h['Referer'] = ids['r']
        if ids.get('u'):
            h['User-Agent'] = ids['u']

        # 直链线路（lz / ff 等）：直接返回，不经过解析接口
        if not (isinstance(ids['p'],list) and len(ids['p'])):
            return {'parse': 0, 'url': url, 'header': h}

        # 需要解析的线路（如 nby）：先本地探一次解析接口。
        # 源站的解析服务会整片挂掉（例如「账户已欠费」），
        # 这种线路返回解析地址只会让电视端黑屏，所以探不通就明确报错，
        # 让壳/用户切到后面的直链线路。
        ok, real = self._probe_parse(ids['p'][0], url, h)
        if ok and real:
            return {'parse': 0, 'url': real, 'header': h}
        return {'parse': 1, 'url': '', 'msg': '该线路解析服务不可用（%s），请切换其它线路' % (real or '无响应')}

    def _probe_parse(self, api, token, header, timeout=8):
        """试探解析接口。返回 (是否可用, 真实地址或错误原因)"""
        try:
            rsp = requests.get(api + token, headers=header or self.headers, timeout=timeout)
        except Exception as e:
            return False, '网络异常: %s' % e
        text = rsp.text or ''
        try:
            data = rsp.json()
        except Exception:
            return False, '返回非 JSON'
        code = str(data.get('code') or '')
        real = data.get('url') or ''
        msg = str(data.get('msg') or '')
        # 正常时 code=200 且 url 是可播放地址；欠费/失效时 code=404、url 指向推广页
        if code not in ('200', '0', '') and '欠费' in msg:
            return False, msg
        if real and real.startswith('http') and '91by.top' not in real:
            return True, real
        return False, msg or ('code=%s' % code)

    def localProxy(self, param):
        data=json.loads(self.d64(param['data']))
        h = {}
        if data.get('r'):
            h['Referer'] = data['r']
        if data.get('u'):
            h['User-Agent'] = data['u']
        res=self.fetch(f"{data['p']}{data['url']}",headers=h).json()
        url=res.get('url') or res['data'].get('url')
        return [302, 'video/MP2T', '', {'Location': url}]

    def liveContent(self, url):
        pass

    def getfiles(self, p=None):
        if p is None:p = {}
        t=str(int(time.time()))
        h = MD5.new()
        h.update(f"7gp0bnd2sr85ydii2j32pcypscoc4w6c7g5spl{t}".encode('utf-8'))
        s = h.hexdigest()
        files = {
            'sign': (None, s),
            'timestamp': (None, t)
        }
        p.update(files)
        return p

    def getv(self,data):
        videos = []
        for i in data:
            if i.get('vod_id') and str(i['vod_id']) != '0':
                videos.append({
                    'vod_id': i['vod_id'],
                    'vod_name': i.get('vod_name'),
                    'vod_pic': i.get('vod_pic') or i.get('vod_pic_thumb'),
                    'vod_year': i.get('tag'),
                    'vod_remarks': i.get('vod_remarks')
                })
        return videos

    def e64(self, text):
        try:
            text_bytes = text.encode('utf-8')
            encoded_bytes = b64encode(text_bytes)
            return encoded_bytes.decode('utf-8')
        except Exception as e:
            return ""

    def d64(self,encoded_text):
        try:
            encoded_bytes = encoded_text.encode('utf-8')
            decoded_bytes = b64decode(encoded_bytes)
            return decoded_bytes.decode('utf-8')
        except Exception as e:
            return ""