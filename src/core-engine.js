/**
 * OfflineSheet Core Engine (Public Shared Core — Zero External Dependencies)
 * 兼容：现代浏览器（含 file:// 离线模式）与 Node.js（ESM import / CommonJS require）
 * 严格范围：仅包含读取、编码识别、XLSX/CSV 解析、账目清洗、多表合并与双表对账核心逻辑及 CSV 导出；
 * 严禁包含任何 Pro 专属导出代码。
 */
(function (root, factory) {
  'use strict';
  const api = factory();
  root.OfflineSheetCore = api;
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const FREE_LIMITS = Object.freeze({
    MAX_FILES: 2,
    MAX_ROWS: 50,
    PREVIEW_ROWS: 10,
  });

  const STATUS = Object.freeze({
    REVIEW: 'REVIEW',
    DIFF: 'DIFF',
    ONLY_A: 'ONLY_A',
    ONLY_B: 'ONLY_B',
    MATCH: 'MATCH',
  });

  const STATUS_LABEL = Object.freeze({
    REVIEW: '待人工核对',
    DIFF: '金额不一致',
    ONLY_A: '仅表A存在（表B漏记）',
    ONLY_B: '仅表B存在（表A漏记）',
    MATCH: '完全一致',
  });

  const STATUS_ORDER = Object.freeze({
    REVIEW: 0,
    DIFF: 1,
    ONLY_A: 2,
    ONLY_B: 3,
    MATCH: 4,
  });

  const CURRENCY_SYMBOL = Object.freeze({
    CNY: '¥ ',
    USD: '$ ',
    EUR: '€ ',
    GBP: '£ ',
    HKD: 'HK$ ',
    JPY: 'JP¥ ',
  });

  const EXCEL_ERROR_RE = /^#(?:N\/A|VALUE!|REF!|DIV\/0!|NAME\?|NUM!|NULL!|ERROR!|GETTING_DATA)$/i;
  const SUBTOTAL_KEY_RE = /^(?:合计|总计|小计|本月合计|本年累计|总合计|汇总|total|subtotal|grand\s*total)[:：\s]*$/i;
  const SCIENTIFIC_KEY_RE = /^[+-]?\d+(?:\.\d+)?[eE][+-]?\d+$/;
  const VALID_GROUPED_DECIMAL_RE = /^\d{1,3}(?:,\d{3})+(?:\.\d*)?$/;
  const VALID_PLAIN_DECIMAL_RE = /^(?:\d+(?:\.\d*)?|\.\d+)$/;

  /* ==================== 基础字符串、十进制转分与格式化工具 ==================== */
  function escapeHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function normalizeZero(n) {
    return (n === 0 || Object.is(n, -0)) ? 0 : n;
  }

  function decimalStringToCents(sign, unsignedStr) {
    const clean = String(unsignedStr || '').replace(/,/g, '');
    const parts = clean.split('.');
    if (parts.length > 2) return null;
    const intPart = (parts[0] || '0').replace(/^0+(?=\d)/, '') || '0';
    const fracPart = parts[1] || '';
    if (!/^\d+$/.test(intPart) || (fracPart && !/^\d+$/.test(fracPart))) return null;

    const d1 = fracPart.length > 0 ? fracPart[0] : '0';
    const d2 = fracPart.length > 1 ? fracPart[1] : '0';
    const d3 = fracPart.length > 2 ? fracPart[2] : '0';

    const intVal = Number(intPart);
    if (!Number.isSafeInteger(intVal)) return null;
    let magCents = intVal * 100 + Number(d1 + d2);
    if (!Number.isSafeInteger(magCents)) return null;

    // 对称远离零四舍五入（half away from zero）：+0.125 -> +13, -0.125 -> -13
    if (Number(d3) >= 5) {
      magCents += 1;
      if (!Number.isSafeInteger(magCents)) return null;
    }

    const signed = sign < 0 ? -magCents : magCents;
    return normalizeZero(signed);
  }

  function numberToUnsignedDecimalString(absNum) {
    const s = String(absNum);
    if (!/[eE]/.test(s)) return s;
    return absNum.toFixed(10).replace(/0+$/, '').replace(/\.$/, '');
  }

  function formatMoney(n) {
    if (typeof n !== 'number' || !Number.isFinite(n)) return '-';
    const cents = decimalStringToCents(n < 0 ? -1 : 1, numberToUnsignedDecimalString(Math.abs(n)));
    const val = (cents === null || cents === 0) ? 0 : (cents / 100);
    return val.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function formatCurrency(n, currencies) {
    if (typeof n !== 'number' || !Number.isFinite(n)) return '-';
    const formatted = formatMoney(n);
    if (Array.isArray(currencies) && currencies.length === 1) {
      const sym = CURRENCY_SYMBOL[currencies[0]];
      if (sym) return `${sym}${formatted}`;
      return `${currencies[0]} ${formatted}`;
    }
    return formatted;
  }

  function toHalfWidth(str) {
    return String(str ?? '').replace(/[\uFF01-\uFF5E]/g, (ch) =>
      String.fromCharCode(ch.charCodeAt(0) - 0xFEE0)
    );
  }

  /* ==================== 主键清洗与识别 ==================== */
  function normalizeKey(raw, options = {}) {
    const ignoreCase = Boolean(options.ignoreCase);
    const original = String(raw ?? '');
    let cleaned = original
      .replace(/[\u200B-\u200D\uFEFF\u00AD]/g, '')
      .replace(/[\u3000\t\r\n]+/g, ' ')
      .trim();
    cleaned = cleaned.replace(/^['\u2018\u2019]+/, '').trim();

    const isEmpty = cleaned.length === 0;
    const isSubtotal = !isEmpty && SUBTOTAL_KEY_RE.test(cleaned);
    const isScientific = !isEmpty && SCIENTIFIC_KEY_RE.test(cleaned);
    const matchKey = ignoreCase ? cleaned.toUpperCase() : cleaned;

    return {
      display: cleaned,
      matchKey,
      isEmpty,
      isSubtotal,
      isScientific,
    };
  }

  /* ==================== 金额解析与币种检测（先转半角 + 仅限前/后缀币种 + 严禁内部删字） ==================== */
  const CURRENCY_PREFIX_SYM_RE = /^(US\$|HK\$|JP¥|人民币|美元|港元|港币|欧元|英镑|日元|[¥￥$€£元块])\s*(.*)$/i;
  const CURRENCY_PREFIX_ALPHA_RE = /^(USD|CNY|RMB|EUR|GBP|HKD|JPY)(?=[^A-Za-z]|$)\s*(.*)$/i;
  const CURRENCY_SUFFIX_SYM_RE = /^(.*?)\s*(US\$|HK\$|JP¥|人民币|美元|港元|港币|欧元|英镑|日元|[¥￥$€£元块])$/i;
  const CURRENCY_SUFFIX_ALPHA_RE = /^(.*?)\s*(USD|CNY|RMB|EUR|GBP|HKD|JPY)$/i;

  function tokenToCurrency(token) {
    const t = String(token ?? '').toUpperCase();
    if (t === 'US$' || t === 'USD' || t === '$' || t === '美元') return 'USD';
    if (t === 'HK$' || t === 'HKD' || t === '港币' || t === '港元') return 'HKD';
    if (t === 'JP¥' || t === 'JPY' || t === '日元') return 'JPY';
    if (t === 'EUR' || t === '€' || t === '欧元') return 'EUR';
    if (t === 'GBP' || t === '£' || t === '英镑') return 'GBP';
    if (t === 'CNY' || t === 'RMB' || t === '人民币' || t === '¥' || t === '￥' || t === '元' || t === '块') return 'CNY';
    return null;
  }

  function stripLeadingCurrency(str, foundSet) {
    let m = str.match(CURRENCY_PREFIX_SYM_RE);
    if (m) {
      const code = tokenToCurrency(m[1]);
      if (code) foundSet.add(code);
      return m[2].trim();
    }
    m = str.match(CURRENCY_PREFIX_ALPHA_RE);
    if (m) {
      const code = tokenToCurrency(m[1]);
      if (code) foundSet.add(code);
      return m[2].trim();
    }
    return str;
  }

  function stripTrailingCurrency(str, foundSet) {
    let m = str.match(CURRENCY_SUFFIX_SYM_RE);
    if (m) {
      const code = tokenToCurrency(m[2]);
      if (code) foundSet.add(code);
      return m[1].trim();
    }
    m = str.match(CURRENCY_SUFFIX_ALPHA_RE);
    if (m && !/[A-Za-z]$/.test(m[1])) {
      const code = tokenToCurrency(m[2]);
      if (code) foundSet.add(code);
      return m[1].trim();
    }
    return str;
  }

  function parseAmount(raw) {
    if (typeof raw === 'number') {
      if (!Number.isFinite(raw)) {
        return { valid: false, cents: null, value: null, currency: null, reason: '非有限数值', raw: String(raw) };
      }
      if (raw === 0) {
        return { valid: true, cents: 0, value: 0, currency: null, reason: null, raw: String(raw) };
      }
      const sign = raw < 0 ? -1 : 1;
      const cents = decimalStringToCents(sign, numberToUnsignedDecimalString(Math.abs(raw)));
      if (cents === null) {
        return { valid: false, cents: null, value: null, currency: null, reason: '数值超限', raw: String(raw) };
      }
      return { valid: true, cents, value: normalizeZero(cents / 100), currency: null, reason: null, raw: String(raw) };
    }

    const original = String(raw ?? '');
    const trimmed = original.replace(/[\u200B-\u200D\uFEFF\u3000]/g, ' ').trim();
    if (!trimmed) {
      return { valid: false, cents: null, value: null, currency: null, reason: '空白金额', raw: original };
    }
    if (EXCEL_ERROR_RE.test(trimmed)) {
      return { valid: false, cents: null, value: null, currency: null, reason: `公式错误(${trimmed})`, raw: original };
    }

    // 先统一全角字符与负号，再识别合法前/后缀币种（修复 P0-09）
    let work = toHalfWidth(trimmed).replace(/[\u2212\u2013\u2014]/g, '-').trim();
    const foundCurrencies = new Set();

    // 1. 仅从首尾合法位置剥离外层币种（禁止全局删字，修复 P0-10）
    work = stripLeadingCurrency(work, foundCurrencies);
    work = stripTrailingCurrency(work, foundCurrencies);

    // 2. 识别会计括号负数：(1,200.00) / $(1,200.00) / (¥1,200.00)
    let isParenNeg = false;
    let body = work;
    if (/^\([^()]+\)$/.test(work)) {
      isParenNeg = true;
      body = work.slice(1, -1).trim();
      body = stripLeadingCurrency(body, foundCurrencies);
      body = stripTrailingCurrency(body, foundCurrencies);
    }

    // 3. 剥离合法正负号，并允许负号紧跟前缀币种（如 -¥100 / -$100 / -CNY 100）
    let sign = isParenNeg ? -1 : 1;
    const signMatch = body.match(/^([+-])\s*(.*)$/);
    if (signMatch) {
      if (isParenNeg) {
        return { valid: false, cents: null, value: null, currency: null, reason: `非法金额("${trimmed}")`, raw: original };
      }
      sign = signMatch[1] === '-' ? -1 : 1;
      body = stripLeadingCurrency(signMatch[2].trim(), foundCurrencies);
    }

    // 4. 单笔金额内包含多个冲突币种时直接阻断进入 REVIEW（修复 P0-10）
    if (foundCurrencies.size > 1) {
      const list = Array.from(foundCurrencies).sort().join('/');
      return { valid: false, cents: null, value: null, currency: null, reason: `冲突币种(${list})`, raw: original };
    }
    const currency = foundCurrencies.size === 1 ? Array.from(foundCurrencies)[0] : null;

    // 5. 严格校验千分位分组或纯小数格式，杜绝 "12,34" / "1,,200" / "1元2" 等非法格式
    if (!body || (!VALID_GROUPED_DECIMAL_RE.test(body) && !VALID_PLAIN_DECIMAL_RE.test(body))) {
      return { valid: false, cents: null, value: null, currency, reason: `非法金额("${trimmed}")`, raw: original };
    }

    const cents = decimalStringToCents(sign, body);
    if (cents === null) {
      return { valid: false, cents: null, value: null, currency, reason: `非法金额("${trimmed}")`, raw: original };
    }

    return {
      valid: true,
      cents,
      value: normalizeZero(cents / 100),
      currency,
      reason: null,
      raw: original,
    };
  }

  /* ==================== CSV 解码、解析与导出 ==================== */
  function decodeBytesSmart(buffer) {
    const u8 = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
    if (u8.length >= 3 && u8[0] === 0xEF && u8[1] === 0xBB && u8[2] === 0xBF) {
      return { text: new TextDecoder('utf-8').decode(u8.subarray(3)), encoding: 'UTF-8-BOM' };
    }
    try {
      return { text: new TextDecoder('utf-8', { fatal: true }).decode(u8), encoding: 'UTF-8' };
    } catch (_) {
      try {
        return { text: new TextDecoder('gb18030').decode(u8), encoding: 'GB18030/GBK' };
      } catch (__) {
        return { text: new TextDecoder('utf-8').decode(u8), encoding: 'UTF-8' };
      }
    }
  }

  function detectDelimiter(text) {
    const firstLine = (String(text ?? '').split(/\r?\n/).find((l) => l.trim().length > 0)) || '';
    const commas = (firstLine.match(/,/g) || []).length;
    const tabs = (firstLine.match(/\t/g) || []).length;
    return tabs > commas ? '\t' : ',';
  }

  function normalizeMatrixToTable(matrix) {
    let headerIdx = -1;
    for (let i = 0; i < matrix.length; i++) {
      if (matrix[i] && matrix[i].some((c) => String(c ?? '').trim() !== '')) {
        headerIdx = i;
        break;
      }
    }
    if (headerIdx < 0) return { headers: [], rows: [], headerRowNumber: 1 };

    const rawHeaders = matrix[headerIdx];
    const dataSlice = matrix.slice(headerIdx + 1);
    const maxCols = Math.max(rawHeaders.length, ...dataSlice.map((r) => (r ? r.length : 0)));
    const cols = [];
    const used = new Map();
    for (let c = 0; c < maxCols; c++) {
      let name = String(rawHeaders[c] ?? '').trim();
      if (!name) {
        const hasVal = dataSlice.some((r) => r && String(r[c] ?? '').trim() !== '');
        if (!hasVal) continue;
        name = `未命名列_${c + 1}`;
      }
      const count = used.get(name) || 0;
      used.set(name, count + 1);
      cols.push({ colIdx: c, name: count === 0 ? name : `${name}_${count + 1}` });
    }

    const headers = cols.map((c) => c.name);
    const rows = dataSlice.map((src) => {
      const obj = {};
      for (const c of cols) {
        obj[c.name] = (src || [])[c.colIdx] ?? '';
      }
      return obj;
    });
    return { headers, rows, headerRowNumber: headerIdx + 1 };
  }

  function parseCsvText(text) {
    const delim = detectDelimiter(text);
    const rows = [];
    let row = [];
    let field = '';
    let inQuotes = false;

    for (let i = 0; i < text.length; i++) {
      const ch = text[i];
      if (inQuotes) {
        if (ch === '"') {
          if (text[i + 1] === '"') {
            field += '"';
            i++;
          } else {
            inQuotes = false;
          }
        } else {
          field += ch;
        }
      } else {
        if (ch === '"') {
          inQuotes = true;
        } else if (ch === delim) {
          row.push(field);
          field = '';
        } else if (ch === '\r') {
          if (text[i + 1] === '\n') i++;
          row.push(field);
          rows.push(row);
          row = [];
          field = '';
        } else if (ch === '\n') {
          row.push(field);
          rows.push(row);
          row = [];
          field = '';
        } else {
          field += ch;
        }
      }
    }
    if (field.length > 0 || row.length > 0) {
      row.push(field);
      rows.push(row);
    }
    return normalizeMatrixToTable(rows);
  }

  function buildCsvText(headers, rows) {
    const esc = (v) => {
      const s = String(v ?? '');
      return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    const lines = [headers.map(esc).join(',')];
    for (const r of rows) {
      lines.push(headers.map((h) => esc(r[h])).join(','));
    }
    return '\uFEFF' + lines.join('\r\n');
  }

  function buildCsvBlob(headers, rows) {
    return new Blob([buildCsvText(headers, rows)], { type: 'text/csv;charset=utf-8;' });
  }

  /* ==================== 零依赖跨环境 XML 解析器（Browser + Node.js 一致） ==================== */
  function decodeXmlEntities(str) {
    return String(str ?? '').replace(/&(#x[0-9a-fA-F]+|#\d+|amp|lt|gt|quot|apos);/g, (_, ent) => {
      if (ent === 'amp') return '&';
      if (ent === 'lt') return '<';
      if (ent === 'gt') return '>';
      if (ent === 'quot') return '"';
      if (ent === 'apos') return "'";
      if (ent.startsWith('#x') || ent.startsWith('#X')) {
        const cp = parseInt(ent.slice(2), 16);
        return Number.isFinite(cp) ? String.fromCodePoint(cp) : '';
      }
      if (ent.startsWith('#')) {
        const cp = parseInt(ent.slice(1), 10);
        return Number.isFinite(cp) ? String.fromCodePoint(cp) : '';
      }
      return '';
    });
  }

  function parseXmlAttributes(attrStr) {
    const attrs = {};
    const re = /([A-Za-z_][\w:.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;
    let m;
    while ((m = re.exec(attrStr)) !== null) {
      const val = decodeXmlEntities(m[2] !== undefined ? m[2] : m[3]);
      attrs[m[1]] = val;
      const colon = m[1].indexOf(':');
      if (colon !== -1) {
        const local = m[1].slice(colon + 1);
        if (!(local in attrs)) attrs[local] = val;
      }
    }
    return attrs;
  }

  function parseXmlTree(xml) {
    const root = { name: '#root', local: '#root', attrs: {}, children: [], text: '' };
    const stack = [root];
    const tokenRe = /<!--[\s\S]*?-->|<\?[\s\S]*?\?>|<!\[CDATA\[([\s\S]*?)\]\]>|<(\/)?([A-Za-z_][\w:.-]*)((?:\s+[^<>]*?)?)(\/)?>|([^<]+)/g;
    let m;
    while ((m = tokenRe.exec(xml)) !== null) {
      const top = stack[stack.length - 1];
      if (m[1] !== undefined) {
        top.text += m[1];
      } else if (m[6] !== undefined) {
        top.text += decodeXmlEntities(m[6]);
      } else if (m[3] !== undefined) {
        const isClose = Boolean(m[2]);
        const fullName = m[3];
        const colon = fullName.indexOf(':');
        const local = colon !== -1 ? fullName.slice(colon + 1) : fullName;
        if (isClose) {
          for (let i = stack.length - 1; i > 0; i--) {
            if (stack[i].local === local || stack[i].name === fullName) {
              stack.length = i;
              break;
            }
          }
        } else {
          const node = {
            name: fullName,
            local,
            attrs: parseXmlAttributes(m[4] || ''),
            children: [],
            text: '',
          };
          top.children.push(node);
          if (!m[5]) stack.push(node);
        }
      }
    }
    return root;
  }

  function findAllByLocal(node, localName, out = []) {
    for (const ch of node.children) {
      if (ch.local === localName) out.push(ch);
      findAllByLocal(ch, localName, out);
    }
    return out;
  }

  function findFirstByLocal(node, localName) {
    for (const ch of node.children) {
      if (ch.local === localName) return ch;
      const hit = findFirstByLocal(ch, localName);
      if (hit) return hit;
    }
    return null;
  }

  function collectTextByLocal(node, localName) {
    const parts = [];
    for (const el of findAllByLocal(node, localName)) {
      parts.push(el.text);
    }
    return parts.join('');
  }

  /* ==================== 零依赖 XLSX 读取器（ZIP + workbook.xml + 1900/1904 日期） ==================== */
  async function inflateRawBytes(bytes) {
    if (typeof DecompressionStream !== 'undefined') {
      const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
      const ab = await new Response(stream).arrayBuffer();
      return new Uint8Array(ab);
    }
    throw new Error('当前运行环境不支持离线解压 .xlsx（缺少 DecompressionStream），请升级浏览器或另存为 .csv');
  }

  function toArrayBufferView(input) {
    if (input instanceof Uint8Array) {
      return { u8: input, dv: new DataView(input.buffer, input.byteOffset, input.byteLength) };
    }
    if (input instanceof ArrayBuffer) {
      const u8 = new Uint8Array(input);
      return { u8, dv: new DataView(input) };
    }
    throw new Error('无效的二进制输入，期望 ArrayBuffer 或 Uint8Array');
  }

  async function readZipEntries(input) {
    const { u8, dv } = toArrayBufferView(input);
    let eocdPos = -1;
    const minPos = Math.max(0, u8.length - 65557);
    for (let i = u8.length - 22; i >= minPos; i--) {
      if (dv.getUint32(i, true) === 0x06054b50) {
        eocdPos = i;
        break;
      }
    }
    if (eocdPos < 0) throw new Error('无效的 .xlsx 文件（非标准 ZIP 结构）');

    const cdCount = dv.getUint16(eocdPos + 10, true);
    let pos = dv.getUint32(eocdPos + 16, true);
    const entries = new Map();
    const utf8 = new TextDecoder('utf-8');

    for (let i = 0; i < cdCount; i++) {
      if (pos + 46 > u8.length || dv.getUint32(pos, true) !== 0x02014b50) break;
      const method = dv.getUint16(pos + 10, true);
      const compSize = dv.getUint32(pos + 20, true);
      const nameLen = dv.getUint16(pos + 28, true);
      const extraLen = dv.getUint16(pos + 30, true);
      const commentLen = dv.getUint16(pos + 32, true);
      const localOffset = dv.getUint32(pos + 42, true);
      const name = utf8.decode(u8.subarray(pos + 46, pos + 46 + nameLen)).replace(/\\/g, '/').toLowerCase();
      pos += 46 + nameLen + extraLen + commentLen;

      if (localOffset + 30 > u8.length || dv.getUint32(localOffset, true) !== 0x04034b50) continue;
      const localNameLen = dv.getUint16(localOffset + 26, true);
      const localExtraLen = dv.getUint16(localOffset + 28, true);
      const dataStart = localOffset + 30 + localNameLen + localExtraLen;
      entries.set(name, { method, compSlice: u8.subarray(dataStart, dataStart + compSize) });
    }
    return entries;
  }

  async function readZipText(entries, path) {
    const key = String(path || '').replace(/\\/g, '/').replace(/^\/+/, '').toLowerCase();
    const item = entries.get(key);
    if (!item) return null;
    const raw = item.method === 0 ? item.compSlice : await inflateRawBytes(item.compSlice);
    return new TextDecoder('utf-8').decode(raw);
  }

  function colLettersToIndex(letters) {
    let idx = 0;
    for (let i = 0; i < letters.length; i++) {
      idx = idx * 26 + (letters.charCodeAt(i) - 64);
    }
    return idx - 1;
  }

  function excelSerialToDateStr(serial, is1904) {
    if (!Number.isFinite(serial) || serial < 0 || serial > 2958465) return String(serial);
    const wholeDays = Math.floor(serial);
    let utcMs;
    if (is1904) {
      utcMs = Date.UTC(1904, 0, 1) + wholeDays * 86400000;
    } else if (wholeDays >= 61) {
      utcMs = Date.UTC(1899, 11, 30) + wholeDays * 86400000;
    } else if (wholeDays >= 1) {
      utcMs = Date.UTC(1899, 11, 31) + wholeDays * 86400000;
    } else {
      return String(serial);
    }
    const d = new Date(utcMs);
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())}`;
  }

  function parseDateStyleIndices(stylesXml) {
    const dateIdx = new Set();
    if (!stylesXml) return dateIdx;
    const tree = parseXmlTree(stylesXml);
    const customDateFmtIds = new Set();
    for (const el of findAllByLocal(tree, 'numFmt')) {
      const id = Number(el.attrs.numFmtId);
      const code = String(el.attrs.formatCode || '').replace(/\[[^\]]*\]/g, '').replace(/"[^"]*"/g, '').toLowerCase();
      if (/[ymd]/.test(code) && !/[#0]/.test(code)) customDateFmtIds.add(id);
    }
    const builtinDates = new Set([14, 15, 16, 17, 18, 19, 20, 21, 22, 45, 46, 47]);
    const cellXfs = findFirstByLocal(tree, 'cellXfs');
    if (cellXfs) {
      const xfs = cellXfs.children.filter((c) => c.local === 'xf');
      xfs.forEach((xf, idx) => {
        const fid = Number(xf.attrs.numFmtId);
        if (builtinDates.has(fid) || customDateFmtIds.has(fid)) dateIdx.add(idx);
      });
    }
    return dateIdx;
  }

  function resolveWorkbookTarget(target) {
    const clean = String(target || '').replace(/\\/g, '/');
    if (clean.startsWith('/')) return clean.slice(1).toLowerCase();
    const parts = ('xl/' + clean).split('/');
    const resolved = [];
    for (const part of parts) {
      if (!part || part === '.') continue;
      if (part === '..') resolved.pop();
      else resolved.push(part);
    }
    return resolved.join('/').toLowerCase();
  }

  async function parseXlsxBuffer(input) {
    const entries = await readZipEntries(input);

    const sharedStrings = [];
    const ssXml = await readZipText(entries, 'xl/sharedStrings.xml');
    if (ssXml) {
      const ssTree = parseXmlTree(ssXml);
      for (const si of findAllByLocal(ssTree, 'si')) {
        sharedStrings.push(collectTextByLocal(si, 't'));
      }
    }

    const stylesXml = await readZipText(entries, 'xl/styles.xml');
    const dateStyles = parseDateStyleIndices(stylesXml);

    let is1904 = false;
    let sheetPath = '';
    const wbXml = await readZipText(entries, 'xl/workbook.xml');
    const relsXml = await readZipText(entries, 'xl/_rels/workbook.xml.rels');
    if (wbXml) {
      const wbTree = parseXmlTree(wbXml);
      const wbPr = findFirstByLocal(wbTree, 'workbookPr');
      if (wbPr) {
        const d1904 = String(wbPr.attrs.date1904 || '').toLowerCase();
        is1904 = d1904 === '1' || d1904 === 'true';
      }
      const firstSheet = findFirstByLocal(wbTree, 'sheet');
      const rid = firstSheet ? (firstSheet.attrs['r:id'] || firstSheet.attrs.id) : '';
      if (rid && relsXml) {
        const relsTree = parseXmlTree(relsXml);
        const rel = findAllByLocal(relsTree, 'Relationship').find((r) => r.attrs.Id === rid);
        if (rel && rel.attrs.Target) {
          sheetPath = resolveWorkbookTarget(rel.attrs.Target);
        }
      }
    }
    if (!sheetPath || !entries.has(sheetPath)) {
      sheetPath = Array.from(entries.keys()).find((k) => /^xl\/worksheets\/sheet\d+\.xml$/i.test(k)) || '';
    }
    if (!sheetPath) throw new Error('未在 .xlsx 中找到工作表数据');

    const sheetXml = await readZipText(entries, sheetPath);
    const sheetTree = parseXmlTree(sheetXml);
    const sheetData = findFirstByLocal(sheetTree, 'sheetData');
    const matrix = [];

    if (sheetData) {
      for (const rowEl of sheetData.children) {
        if (rowEl.local !== 'row') continue;
        const rowArr = [];
        let fallbackCol = 0;
        for (const c of rowEl.children) {
          if (c.local !== 'c') continue;
          const ref = c.attrs.r || '';
          const colMatch = ref.match(/^([A-Z]+)/i);
          const colIdx = colMatch ? colLettersToIndex(colMatch[1].toUpperCase()) : fallbackCol;
          fallbackCol = colIdx + 1;

          const t = c.attrs.t || '';
          const sAttr = c.attrs.s;
          let val = '';
          if (t === 's') {
            const vNode = findFirstByLocal(c, 'v');
            val = vNode ? (sharedStrings[Number(vNode.text)] ?? '') : '';
          } else if (t === 'inlineStr') {
            val = collectTextByLocal(c, 't');
          } else if (t === 'b') {
            const vNode = findFirstByLocal(c, 'v');
            val = vNode && vNode.text.trim() === '1' ? 'TRUE' : 'FALSE';
          } else if (t === 'e') {
            const vNode = findFirstByLocal(c, 'v');
            val = (vNode && vNode.text.trim()) ? vNode.text.trim() : '#ERROR!';
          } else if (t === 'str') {
            const vNode = findFirstByLocal(c, 'v');
            val = vNode ? vNode.text : '';
          } else {
            const vNode = findFirstByLocal(c, 'v');
            const rawV = vNode ? vNode.text.trim() : '';
            if (sAttr !== undefined && dateStyles.has(Number(sAttr)) && rawV !== '') {
              val = excelSerialToDateStr(Number(rawV), is1904);
            } else {
              val = rawV;
            }
          }
          rowArr[colIdx] = val;
        }
        matrix.push(rowArr);
      }
    }

    const result = normalizeMatrixToTable(matrix);
    result.dateSystem = is1904 ? 1904 : 1900;
    result.sheetPath = sheetPath;
    return result;
  }

  async function parseUploadedFile(file) {
    const ext = (String(file.name || '').split('.').pop() || '').toLowerCase();
    const buf = await file.arrayBuffer();
    if (ext === 'xlsx') {
      return await parseXlsxBuffer(buf);
    }
    if (ext === 'xls') {
      throw new Error(`「${file.name}」为旧版 .xls 二进制格式，请在 Excel/WPS 中另存为 .xlsx 或 .csv 后再导入`);
    }
    const decoded = decodeBytesSmart(buf);
    const parsed = parseCsvText(decoded.text);
    parsed.encoding = decoded.encoding;
    return parsed;
  }

  /* ==================== 核心业务 1：多表合并与去重（免费模式强制产品上限） ==================== */
  function mergeTables(files, options = {}) {
    const mode = options.mode === 'pro' ? 'pro' : 'free';
    const requestedFiles = Math.max(1, Number(options.maxFiles ?? FREE_LIMITS.MAX_FILES) || FREE_LIMITS.MAX_FILES);
    const requestedRows = Math.max(1, Number(options.maxRows ?? FREE_LIMITS.MAX_ROWS) || FREE_LIMITS.MAX_ROWS);
    const maxFiles = mode === 'free' ? Math.min(FREE_LIMITS.MAX_FILES, requestedFiles) : Infinity;
    const maxRows = mode === 'free' ? Math.min(FREE_LIMITS.MAX_ROWS, requestedRows) : Infinity;

    const addSource = options.addSource !== false;
    const trimClean = options.trim !== false;
    const rawDedup = options.dedupCol;
    const dedupCol = (rawDedup === undefined) ? '__ALL__' : String(rawDedup);
    const doDedup = dedupCol !== '__NONE__' && dedupCol !== '';

    const list = Array.isArray(files) ? files : [];
    const effectiveFiles = mode === 'free' ? list.slice(0, maxFiles) : list;
    const filesCapped = mode === 'free' && list.length > maxFiles;

    const headers = [];
    const hSet = new Set();
    if (addSource) {
      headers.push('来源文件');
      hSet.add('来源文件');
    }
    for (const f of effectiveFiles) {
      for (const h of (f.headers || [])) {
        if (!hSet.has(h)) {
          hSet.add(h);
          headers.push(h);
        }
      }
    }

    let rawCount = 0;
    let emptyRemoved = 0;
    let dupRemoved = 0;
    const seenKeys = new Set();
    const allOut = [];

    for (const f of effectiveFiles) {
      for (const srcRow of (f.rows || [])) {
        rawCount++;
        const cleanRow = {};
        let hasContent = false;
        for (const h of headers) {
          if (h === '来源文件' && addSource) {
            cleanRow[h] = f.name || '';
            continue;
          }
          let v = srcRow[h] ?? '';
          if (trimClean) v = String(v).trim();
          if (String(v).trim() !== '') hasContent = true;
          cleanRow[h] = v;
        }
        if (trimClean && !hasContent) {
          emptyRemoved++;
          continue;
        }
        if (doDedup) {
          const key = dedupCol === '__ALL__'
            ? headers.filter((h) => h !== '来源文件').map((h) => String(cleanRow[h] ?? '')).join('\u0001')
            : normalizeKey(cleanRow[dedupCol]).display;
          if (key !== '') {
            if (seenKeys.has(key)) {
              dupRemoved++;
              continue;
            }
            seenKeys.add(key);
          }
        }
        allOut.push(cleanRow);
      }
    }

    const rowsCapped = mode === 'free' && allOut.length > maxRows;
    const rows = rowsCapped ? allOut.slice(0, maxRows) : allOut;

    return {
      mode,
      headers,
      rows,
      totalValidRows: allOut.length,
      rawCount,
      emptyRemoved,
      dupRemoved,
      usedFilesCount: effectiveFiles.length,
      totalFilesCount: list.length,
      filesCapped,
      rowsCapped,
      canExportCsv: true,
      canExportXlsx: mode === 'pro',
    };
  }

  /* ==================== 核心业务 2：双表自动对账（保守财务口径 + 免费上限强制执行） ==================== */
  function reconcile(tableA, tableB, options = {}) {
    const keyA = options.keyA || (tableA?.headers?.[0] ?? '');
    const keyB = options.keyB || (tableB?.headers?.[0] ?? '');
    const valA = options.valA ?? '__NONE__';
    const valB = options.valB ?? '__NONE__';
    const compareAmt = valA !== '__NONE__' && valB !== '__NONE__' && valA !== '' && valB !== '';
    const tol = Math.max(0, Number(options.tol ?? 0.01) || 0);
    const tolCents = Math.round(tol * 100);
    const ignoreCase = Boolean(options.ignoreCase);
    const mode = options.mode === 'free' ? 'free' : 'pro';
    const requestedPreview = Math.max(1, Number(options.previewLimit ?? FREE_LIMITS.PREVIEW_ROWS) || FREE_LIMITS.PREVIEW_ROWS);
    const previewLimit = mode === 'free' ? Math.min(FREE_LIMITS.PREVIEW_ROWS, requestedPreview) : requestedPreview;
    const filter = options.filter || 'ALL';

    const emptyKeys = [];
    const excluded = [];
    const warnings = [];
    const scientificKeys = [];
    const allCurrencies = new Set();

    function aggregateSide(table, side, keyCol, valCol) {
      const map = new Map();
      const baseHeaderRow = Number(table?.headerRowNumber || 1);
      const srcRows = table?.rows || [];

      for (let i = 0; i < srcRows.length; i++) {
        const r = srcRows[i] || {};
        const rowNumber = baseHeaderRow + 1 + i;
        const nk = normalizeKey(r[keyCol], { ignoreCase });

        if (nk.isEmpty) {
          emptyKeys.push({
            side,
            rowNumber,
            rawAmount: compareAmt ? String(r[valCol] ?? '') : '',
            row: r,
          });
          continue;
        }
        if (nk.isSubtotal) {
          excluded.push({
            side,
            rowNumber,
            key: nk.display,
            reason: '合计/汇总行已自动排除',
            rawAmount: compareAmt ? String(r[valCol] ?? '') : '',
            row: r,
          });
          continue;
        }
        if (nk.isScientific) {
          scientificKeys.push({ side, rowNumber, key: nk.display });
        }

        let amtInfo = { valid: true, cents: 0, value: 0, currency: null, reason: null, raw: '' };
        if (compareAmt) {
          amtInfo = parseAmount(r[valCol]);
          if (amtInfo.currency) allCurrencies.add(amtInfo.currency);
        }

        if (!map.has(nk.matchKey)) {
          map.set(nk.matchKey, {
            displayKey: nk.display,
            count: 1,
            sumCents: amtInfo.valid ? amtInfo.cents : 0,
            hasInvalid: !amtInfo.valid,
            invalidReasons: amtInfo.valid ? [] : [`表${side}第${rowNumber}行:${amtInfo.reason}`],
            currencies: new Set(amtInfo.currency ? [amtInfo.currency] : []),
          });
        } else {
          const item = map.get(nk.matchKey);
          item.count++;
          if (amtInfo.valid) {
            item.sumCents = normalizeZero(item.sumCents + amtInfo.cents);
          } else {
            item.hasInvalid = true;
            item.invalidReasons.push(`表${side}第${rowNumber}行:${amtInfo.reason}`);
          }
          if (amtInfo.currency) item.currencies.add(amtInfo.currency);
        }
      }
      return map;
    }

    const mapA = aggregateSide(tableA, 'A', keyA, valA);
    const mapB = aggregateSide(tableB, 'B', keyB, valB);
    const allMatchKeys = new Set([...mapA.keys(), ...mapB.keys()]);

    const currencies = Array.from(allCurrencies).sort();
    const mixedCurrency = compareAmt && currencies.length > 1;
    if (mixedCurrency) {
      warnings.push(`检测到混合币种（${currencies.join(' / ')}），已禁止跨币种直接汇总与净差额计算，请先按币种分表后再对账。`);
    }
    if (emptyKeys.length > 0) {
      warnings.push(`发现 ${emptyKeys.length} 行主键单号为空，未参与对账汇总（请核查原始表行号：${emptyKeys.slice(0, 6).map((e) => `表${e.side}#${e.rowNumber}`).join('、')}${emptyKeys.length > 6 ? ' 等' : ''}）。`);
    }
    if (excluded.length > 0) {
      warnings.push(`已自动识别并排除 ${excluded.length} 行合计/总计行（${excluded.map((e) => `表${e.side}#${e.rowNumber}:${e.key}`).join('、')}），避免重复拉高总额。`);
    }
    if (scientificKeys.length > 0) {
      warnings.push(`发现 ${scientificKeys.length} 笔单号在源文件中已呈科学计数法（如 ${scientificKeys[0].key}），可能已发生精度损失，请从原系统重新按文本导出。`);
    }

    const allRows = [];
    let totalACents = 0;
    let totalBCents = 0;
    let invalidKeyCount = 0;
    let sideAHasInvalid = false;
    let sideBHasInvalid = false;

    for (const mk of allMatchKeys) {
      const a = mapA.get(mk);
      const b = mapB.get(mk);
      const displayKey = (a && a.displayKey) || (b && b.displayKey) || mk;

      const aInvalid = Boolean(a && a.hasInvalid);
      const bInvalid = Boolean(b && b.hasInvalid);
      const rowInvalid = aInvalid || bInvalid;
      if (aInvalid) sideAHasInvalid = true;
      if (bInvalid) sideBHasInvalid = true;
      if (rowInvalid) invalidKeyCount++;

      // 追踪同侧混币与跨侧币种冲突
      const aCurrencies = a ? Array.from(a.currencies).sort() : [];
      const bCurrencies = b ? Array.from(b.currencies).sort() : [];
      const aMixed = compareAmt && aCurrencies.length > 1;
      const bMixed = compareAmt && bCurrencies.length > 1;
      const rowCurrencies = new Set([...aCurrencies, ...bCurrencies]);
      const rowCurrencyConflict = compareAmt && (aMixed || bMixed || rowCurrencies.size > 1);

      if (compareAmt && !mixedCurrency) {
        if (a && !aInvalid && !aMixed) totalACents += a.sumCents;
        if (b && !bInvalid && !bMixed) totalBCents += b.sumCents;
      }

      let statusCode = STATUS.MATCH;
      let diffVal = 0;
      let note = '核对通过';

      if (rowInvalid) {
        statusCode = STATUS.REVIEW;
        diffVal = '';
        const reasons = [...(a ? a.invalidReasons : []), ...(b ? b.invalidReasons : [])];
        if (aMixed) reasons.push(`表A同单号混合币种(${aCurrencies.join('/')})`);
        if (bMixed) reasons.push(`表B同单号混合币种(${bCurrencies.join('/')})`);
        note = reasons.join('；');
      } else if (rowCurrencyConflict) {
        statusCode = STATUS.REVIEW;
        diffVal = '';
        const parts = [];
        if (aMixed) parts.push(`表A同单号混合币种(${aCurrencies.join('/')})`);
        if (bMixed) parts.push(`表B同单号混合币种(${bCurrencies.join('/')})`);
        if (!aMixed && !bMixed) parts.push(`币种不一致（${Array.from(rowCurrencies).sort().join(' vs ')}）`);
        note = parts.join('；');
      } else if (a && !b) {
        statusCode = STATUS.ONLY_A;
        diffVal = compareAmt ? normalizeZero(a.sumCents / 100) : 0;
        note = STATUS_LABEL.ONLY_A;
      } else if (!a && b) {
        statusCode = STATUS.ONLY_B;
        diffVal = compareAmt ? normalizeZero(-b.sumCents / 100) : 0;
        note = STATUS_LABEL.ONLY_B;
      } else if (compareAmt) {
        const diffCents = normalizeZero(a.sumCents - b.sumCents);
        diffVal = normalizeZero(diffCents / 100);
        if (Math.abs(diffCents) > tolCents) {
          statusCode = STATUS.DIFF;
          note = `差额 ${diffVal > 0 ? '+' : ''}${formatMoney(diffVal)}`;
        } else if (diffCents !== 0) {
          note = `容差内一致（差额 ${diffVal > 0 ? '+' : ''}${formatMoney(diffVal)}）`;
        }
      }

      const rowObj = {
        _s: statusCode,
        '对账状态': STATUS_LABEL[statusCode],
        '主键单号': displayKey,
        '表A笔数': a ? a.count : 0,
        '表B笔数': b ? b.count : 0,
      };
      if (compareAmt) {
        rowObj['表A金额'] = !a
          ? ''
          : (aInvalid
            ? '待人工核对'
            : (aMixed ? `混合币种(${aCurrencies.join('/')})` : normalizeZero(a.sumCents / 100)));
        rowObj['表B金额'] = !b
          ? ''
          : (bInvalid
            ? '待人工核对'
            : (bMixed ? `混合币种(${bCurrencies.join('/')})` : normalizeZero(b.sumCents / 100)));
        rowObj['差额(A-B)'] = diffVal;
      }
      rowObj['备注说明'] = note;
      allRows.push(rowObj);
    }

    if (invalidKeyCount > 0) {
      warnings.push(`发现 ${invalidKeyCount} 笔单号包含空白、非数字、非法千分位或公式错误金额，已隔离标记为「待人工核对」，未按 0 处理，净差额已暂停计算。`);
    }

    allRows.sort((x, y) =>
      STATUS_ORDER[x._s] - STATUS_ORDER[y._s] ||
      String(x['主键单号']).localeCompare(String(y['主键单号']))
    );

    const stats = { ALL: allRows.length, REVIEW: 0, DIFF: 0, ONLY_A: 0, ONLY_B: 0, MATCH: 0 };
    for (const r of allRows) {
      if (r._s in stats) stats[r._s]++;
    }

    // 保守财务口径：存在混合币种或任意待人工核对未知金额时，绝不把未知金额隐式当作 0 制造虚假净差额
    const hasUnknownAmount = compareAmt && invalidKeyCount > 0;
    const totalA = (!compareAmt || mixedCurrency || sideAHasInvalid) ? null : normalizeZero(totalACents / 100);
    const totalB = (!compareAmt || mixedCurrency || sideBHasInvalid) ? null : normalizeZero(totalBCents / 100);
    const net = (!compareAmt || mixedCurrency || hasUnknownAmount) ? null : normalizeZero((totalACents - totalBCents) / 100);

    // 免费版核心层强制锁定异常优先前 previewLimit（最大 10）条，rows 与 preview 均不泄露超出记录
    const lockedPool = mode === 'free' ? allRows.slice(0, previewLimit) : allRows;
    const preview = filter === 'ALL'
      ? lockedPool.slice()
      : lockedPool.filter((r) => r._s === filter);
    const fullFilteredCount = filter === 'ALL' ? allRows.length : (stats[filter] || 0);

    return {
      mode,
      compareAmt,
      tol,
      tolCents,
      blocked: mixedCurrency,
      hasUnknownAmount,
      currencies,
      stats,
      totalA,
      totalB,
      net,
      rows: mode === 'free' ? lockedPool.slice() : allRows,
      preview,
      previewLimit,
      lockedPreviewCount: lockedPool.length,
      fullFilteredCount,
      emptyKeys,
      excluded,
      warnings,
      canExport: mode === 'pro',
    };
  }

  return Object.freeze({
    VERSION: '1.1.2',
    FREE_LIMITS,
    STATUS,
    STATUS_LABEL,
    STATUS_ORDER,
    escapeHtml,
    formatMoney,
    formatCurrency,
    normalizeKey,
    parseAmount,
    decodeBytesSmart,
    parseCsvText,
    buildCsvText,
    buildCsvBlob,
    normalizeMatrixToTable,
    parseXlsxBuffer,
    parseUploadedFile,
    mergeTables,
    reconcile,
  });
});
