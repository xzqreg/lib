/**
 * dns-worker.js —— 抗 DNS 污染的 DoH 解析服务（Cloudflare Workers）
 *
 * 核心优势：查询发生在 Cloudflare 边缘节点，不经过你本地被污染的链路，
 * 污染从根上不存在。同时多上游交叉比对，防止单一解析商返回假结果。
 *
 * 端点：
 *   GET  /health                              健康检查
 *   GET  /resolve?name=<域名>&type=<A|AAAA>    详细比对 JSON（含各上游结果）
 *   GET  /dns-query?name=<域名>&type=<A|AAAA>  标准 DoH（JSON 格式）
 *   POST /dns-query   body=DNS 报文            标准 DoH（二进制 wire format）
 *
 * 部署：见同目录 wrangler.toml 与 README 说明。
 */

const UPSTREAMS = [
  { name: 'Cloudflare', url: 'https://cloudflare-dns.com/dns-query' },
  { name: 'Google',     url: 'https://dns.google/resolve' },
  { name: '腾讯',       url: 'https://doh.pub/dns-query' },
  { name: '阿里',       url: 'https://dns.alidns.com/resolve' },
];

const TTL = 300;
const TYPE_NUM = { A: 1, AAAA: 28 };
const TYPE_NAME = { 1: 'A', 28: 'AAAA' };

// ---------- 字节工具（不依赖 Node Buffer） ----------
const readU16 = (b, o) => (b[o] << 8) | b[o + 1];
const readU32 = (b, o) => ((b[o] << 24) | (b[o + 1] << 16) | (b[o + 2] << 8) | b[o + 3]) >>> 0;
function writeU16(b, o, v) { b[o] = (v >> 8) & 0xff; b[o + 1] = v & 0xff; }
function writeU32(b, o, v) { b[o] = (v >>> 24) & 0xff; b[o + 1] = (v >>> 16) & 0xff; b[o + 2] = (v >>> 8) & 0xff; b[o + 3] = v & 0xff; }

function concatBytes(chunks) {
  let len = 0;
  for (const c of chunks) len += c.length;
  const out = new Uint8Array(len);
  let p = 0;
  for (const c of chunks) { out.set(c, p); p += c.length; }
  return out;
}

// ---------- DNS 报文解析（支持压缩指针） ----------
function readName(buf, off) {
  const parts = [];
  let jumped = false;
  let ret = off;
  let p = off;
  while (true) {
    const len = buf[p];
    if (len === 0) { if (!jumped) ret = p + 1; break; }
    if ((len & 0xc0) === 0xc0) {
      const ptr = ((len & 0x3f) << 8) | buf[p + 1];
      if (!jumped) ret = p + 2;
      p = ptr; jumped = true; continue;
    }
    parts.push(String.fromCharCode(...buf.subarray(p + 1, p + 1 + len)));
    p += 1 + len;
  }
  return { name: parts.join('.'), next: ret };
}

function parseQuery(buf) {
  if (buf.length < 12) return null;
  const id = readU16(buf, 0);
  const flags = readU16(buf, 2);
  const qdcount = readU16(buf, 4);
  if (qdcount < 1) return null;
  let p = 12;
  let qname = '';
  let qtype = 0;
  for (let i = 0; i < qdcount; i++) {
    const r = readName(buf, p);
    if (i === 0) qname = r.name;
    p = r.next;
    qtype = readU16(buf, p);
    p += 4;
  }
  return { id, flags, qdcount, qname, qtype, qEnd: p };
}

function ipv6ToBytes(str) {
  const [head, tail] = str.split('::');
  const h = head ? head.split(':') : [];
  const t = tail ? tail.split(':') : [];
  const missing = 8 - h.length - t.length;
  if (missing < 0) throw new Error('非法 IPv6: ' + str);
  const groups = [...h, ...Array(missing).fill('0'), ...t];
  const out = new Uint8Array(16);
  groups.forEach((g, i) => writeU16(out, i * 2, parseInt(g || '0', 16)));
  return out;
}

function buildWireResponse(q, ips, buf, rcode = 0) {
  const answers = ips.map(ip => {
    const rdata = q.qtype === 28
      ? ipv6ToBytes(ip)
      : new Uint8Array(ip.split('.').map(Number));
    const rec = new Uint8Array(12 + rdata.length);
    rec[0] = 0xc0; rec[1] = 0x0c;          // 压缩指针 → 偏移 12（问题段）
    writeU16(rec, 2, q.qtype);
    writeU16(rec, 4, 1);                    // CLASS = IN
    writeU32(rec, 6, TTL);
    writeU16(rec, 10, rdata.length);
    rec.set(rdata, 12);
    return rec;
  });

  const header = new Uint8Array(12);
  writeU16(header, 0, q.id);
  writeU16(header, 2, 0x8180 | (q.flags & 0x0100) | rcode); // QR=1, RA=1
  writeU16(header, 4, q.qdcount);
  writeU16(header, 6, answers.length);

  return concatBytes([header, buf.subarray(12, q.qEnd), ...answers]);
}

// ---------- 多上游查询 + 加权投票 ----------
async function queryUpstreams(name, type) {
  const results = await Promise.all(UPSTREAMS.map(async (u) => {
    try {
      const url = new URL(u.url);
      url.searchParams.set('name', name);
      url.searchParams.set('type', type);
      const res = await fetch(url, { headers: { accept: 'application/dns-json' } });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
      const ips = (data.Answer || [])
        .filter(a => a.type === TYPE_NUM[type])
        .map(a => a.data);
      return ips.length ? { name: u.name, ips } : null;
    } catch {
      return null;
    }
  }));
  return results.filter(Boolean);
}

function clusterVote(results) {
  const groups = new Map();
  for (const r of results) {
    const key = [...r.ips].sort().join(',');
    const g = groups.get(key) || { names: [], weight: 0 };
    g.names.push(r.name);
    g.weight += 1;
    groups.set(key, g);
  }
  const total = [...groups.values()].reduce((s, g) => s + g.weight, 0);
  let best = null;
  for (const g of groups.values()) if (!best || g.weight > best.weight) best = g;
  const winnerKey = [...groups.entries()].find(([, g]) => g === best)[0];
  const allSame = groups.size === 1;
  return {
    authoritative: winnerKey.split(','),
    allSame,
    note: allSame
      ? `${results.length}/${results.length} 家解析器结果一致，可信`
      : (best.weight / total >= 0.5
          ? `结果存在分歧（${groups.size} 种），已加权采信多数方`
          : `结果严重分歧（${groups.size} 种），不可靠`),
  };
}

async function resolve(name, type) {
  const results = await queryUpstreams(name, type);
  if (!results.length) return { ok: false, note: '所有上游解析器都无应答' };
  return { ok: true, ...clusterVote(results), results };
}

// ---------- HTTP 处理 ----------
function jsonOut(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: {
      'content-type': 'application/json; charset=utf-8',
      'access-control-allow-origin': '*',
    },
  });
}

export default {
  async fetch(request) {
    const url = new URL(request.url);

    if (request.method === 'OPTIONS') {
      return new Response(null, {
        headers: {
          'access-control-allow-origin': '*',
          'access-control-allow-methods': 'GET, POST, OPTIONS',
          'access-control-allow-headers': 'content-type, accept',
        },
      });
    }

    if (url.pathname === '/health') {
      return jsonOut({ status: 'ok', service: 'dns-resolve-worker' });
    }

    if (url.pathname === '/resolve') {
      const name = (url.searchParams.get('name') || '').trim().toLowerCase();
      const type = (url.searchParams.get('type') || 'A').trim().toUpperCase();
      if (!TYPE_NUM[type]) return jsonOut({ error: 'type 只支持 A / AAAA' }, 400);
      if (!name) return jsonOut({ error: '缺少 name 参数' }, 400);
      const r = await resolve(name, type);
      return jsonOut({
        domain: name,
        type,
        results: r.ok
          ? {
              ok: true,
              authoritative: r.authoritative,
              allSame: r.allSame,
              note: r.note,
              resolvers: r.results.map(x => ({ name: x.name, ips: x.ips })),
            }
          : { ok: false, note: r.note },
      });
    }

    if (url.pathname === '/dns-query') {
      const accept = request.headers.get('accept') || '';

      // 二进制 DoH（wire format）
      if (request.method === 'POST' && accept.includes('application/dns-message')) {
        const raw = new Uint8Array(await request.arrayBuffer());
        const q = parseQuery(raw);
        if (!q || !TYPE_NAME[q.qtype]) {
          const h = new Uint8Array(12);
          writeU16(h, 0, raw.length >= 2 ? readU16(raw, 0) : 0);
          writeU16(h, 2, 0x8181);            // FORMERR
          return new Response(h, { headers: { 'content-type': 'application/dns-message' } });
        }
        const r = await resolve(q.qname, TYPE_NAME[q.qtype]);
        const resp = r.ok
          ? buildWireResponse(q, r.authoritative, raw)
          : buildWireResponse(q, [], raw, 2); // SERVFAIL
        return new Response(resp, { headers: { 'content-type': 'application/dns-message' } });
      }

      // JSON DoH（兼容 dns.google 格式）
      const name = (url.searchParams.get('name') || '').trim().toLowerCase();
      const type = (url.searchParams.get('type') || 'A').trim().toUpperCase();
      if (!TYPE_NUM[type]) return jsonOut({ error: 'type 只支持 A / AAAA' }, 400);
      if (!name) return jsonOut({ error: '缺少 name 参数' }, 400);
      const r = await resolve(name, type);
      return jsonOut({
        Status: r.ok ? 0 : 3,
        TC: false, RD: true, RA: true, AD: false, CD: false,
        Question: [{ name, type: TYPE_NUM[type] }],
        Answer: r.ok
          ? r.authoritative.map(ip => ({ name, type: TYPE_NUM[type], data: ip, TTL }))
          : [],
      });
    }

    return jsonOut({
      error: '未知路径',
      usage: 'GET /health | GET /resolve?name=x.com&type=A | GET/POST /dns-query',
    }, 404);
  },
};
