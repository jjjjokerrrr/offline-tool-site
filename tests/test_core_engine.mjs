// Run with: node tests/test_core_engine.mjs
// No build, browser, installed packages, files written, or network requests.
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';

const engineUrl = new URL('../src/core-engine.js', import.meta.url);
const scenarioUrl = new URL('../content/scenarios.json', import.meta.url);
const { scenarios } = JSON.parse(readFileSync(scenarioUrl, 'utf8'));
const dataset = slug => structuredClone(scenarios.find(item => item.slug === slug).demo_dataset);
const longId = '001234567890123456';

// P0-1 integration boundary. Bind to production entry points here only.
// Do not compute totals, clean keys, sort, filter, or cap rows in the test adapter.
function bindEngine(core) {
  const limits = { maxFiles: 2, maxRows: 50, previewLimit: 10 };
  const keys = { keyA: 'id', keyB: 'id', valA: 'amount', valB: 'amount' };
  return {
    reconcile(a, b, opts = {}) {
      return core.reconcile(a, b, { ...keys, ...limits, tol: 0, mode: 'pro', ...opts });
    },
    merge(files, opts = {}) {
      return core.mergeTables(files, { ...limits, mode: 'free', ...opts });
    },
    async parse(bytes) {
      const buffer = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
      return core.parseXlsxBuffer(buffer);
    },
  };
}

function table(pairs, name = 'A.csv') {
  return {
    name,
    headers: ['id', 'amount'],
    rows: pairs.map(([id, amount]) => ({ id, amount })),
  };
}

function registerCases(core, test) {
  const engine = bindEngine(core);
  const compare = (left, right, opts) =>
    engine.reconcile(table(left), table(right, 'B.csv'), opts);
  const amounts = (a, b, opts) => compare([['R', a]], [['R', b]], opts);

  function onlyRow(report) {
    assert.equal(report.rows.length, 1, 'expected exactly one reconciliation row');
    return report.rows[0];
  }

  function expectReview(report) {
    const row = onlyRow(report);
    assert.equal(row['对账状态'], '待人工核对');
    assert.notEqual(row._s, 'MATCH');
  }

  test('GBK demo bytes decode, parse, and round-trip as UTF-8 BOM CSV', () => {
    const demo = dataset('csv-gbk-fix');
    const bytes = Uint8Array.from(Buffer.from(demo.csv_base64, 'base64'));
    const decoded = core.decodeBytesSmart(bytes);
    assert.match(decoded.encoding, /GB18030|GBK/i);
    assert.ok(!decoded.text.includes('\uFFFD'));
    const parsed = core.parseCsvText(decoded.text);
    const [sample] = demo.mergeFiles;
    assert.deepEqual(parsed.headers, sample.headers);
    assert.deepEqual(parsed.rows, sample.rows);
    const merged = engine.merge([{ name: sample.name, ...parsed }], {
      dedupCol: demo.dedupCol, addSource: demo.addSource,
    });
    const csv = core.buildCsvText(merged.headers, merged.rows);
    const utf8 = core.decodeBytesSmart(new TextEncoder().encode(csv));
    assert.equal(utf8.encoding, 'UTF-8-BOM');
    const output = core.parseCsvText(utf8.text);
    assert.deepEqual(output.rows, sample.rows);
    assert.deepEqual(output.rows.map(row => row['订单号']),
                     [longId, '202612140000000001', '202612140000000002']);
  });

  test('same ID with conflicting currencies is REVIEW in both editions', () => {
    for (const mode of ['free', 'pro']) {
      const report = amounts('CNY 10', 'USD 10', { mode });
      const row = report.preview[0];
      assert.equal(row._s, 'REVIEW');
      assert.equal(report.stats.REVIEW, 1);
      assert.equal(report.stats.MATCH, 0);
      assert.match(row['备注说明'], /币种/);
      assert.equal(row['差额(A-B)'], '');
      assert.deepEqual([report.totalA, report.totalB, report.net], [null, null, null]);
    }
  });

  // P0-09: full-width USD must stay valid. P0-10: malformed amounts must stay unknown.
  for (const [left, right, issue] of [
    ['ＵＳＤ １００', 'CNY 100', 'P0-09'],
    ['＄100', 'CNY 100', 'P0-09'],
    ['1元2', 'CNY 12', 'P0-10'],
    ['USD 100 CNY', 'USD 100', 'P0-10'],
  ]) {
    test(`${issue} ${left} vs ${right} requires review and no net in both editions`, () => {
      const parsed = core.parseAmount(left);
      if (issue === 'P0-09') {
        assert.equal(parsed.valid, true);
        assert.equal(parsed.currency, 'USD');
        assert.equal(parsed.cents, 10000);
      } else {
        assert.equal(parsed.valid, false);
        assert.equal(parsed.cents, null);
      }
      for (const mode of ['free', 'pro']) {
        const report = amounts(left, right, { mode });
        expectReview(report);
        const row = onlyRow(report);
        assert.equal(row._s, 'REVIEW');
        assert.equal(row['差额(A-B)'], '');
        assert.equal(report.stats.REVIEW, 1);
        assert.equal(report.stats.MATCH, 0);
        assert.equal(report.net, null);
        assert.equal(report.totalA, null);
        if (issue === 'P0-09') {
          assert.equal(report.totalB, null);
          assert.deepEqual(report.currencies, ['CNY', 'USD']);
        } else {
          assert.equal(row['表A金额'], '待人工核对');
        }
      }
    });
  }

  test('split payments in two currencies must not produce a numeric subtotal', () => {
    const split = [['K', 'CNY 8'], ['K', 'USD 7']];
    const single = [['K', 'CNY 15']];
    for (const side of ['A', 'B']) {
      const report = side === 'A' ? compare(split, single) : compare(single, split);
      expectReview(report);
      const value = onlyRow(report)['表' + side + '金额'];
      assert.ok(!Number.isFinite(value), 'mixed ' + side + ' subtotal was ' + value);
    }
  });

  test('a pending amount cannot create a one-sided net difference', () => {
    const report = compare([['X', '待核'], ['Y', '30']], [['X', '50'], ['Y', '30']]);
    assert.equal(report.stats.REVIEW, 1);
    assert.ok(report.net === null || report.net === 0,
              'pending amount treated as zero in net: ' + report.net);
  });

  test('invalid digit grouping cannot silently match a different amount', () => {
    expectReview(amounts('12,34', '1234'));
    expectReview(amounts('1,,200', '1200'));
    assert.equal(onlyRow(amounts('1,234.00', '1234'))['对账状态'], '完全一致');
  });

  test('sub-cent amounts away from ties round consistently', () => {
    for (const [input, expected] of [['1.234', 123], ['1.236', 124], ['-1.236', -124]]) {
      assert.equal(core.parseAmount(input).cents, expected);
      assert.equal(core.parseAmount(Number(input)).cents, expected);
    }
  });

  test('a charge and its exact reversal cancel at a half-cent tie', () => {
    for (const amount of ['0.125', '1.005', '2.675']) {
      const report = compare([['X', amount], ['X', '-' + amount]], [['X', '0']]);
      assert.equal(report.net, 0, 'net for +/-' + amount + ' was ' + report.net);
      assert.equal(onlyRow(report)._s, 'MATCH');
    }
  });

  test('negative zero is displayed as zero in the ledger', () => {
    for (const raw of ['-0.00', '(0.00)', '-0.004', -0]) {
      const report = amounts(raw, '0');
      const row = onlyRow(report);
      assert.equal(row._s, 'MATCH');
      assert.equal(core.formatMoney(row['表A金额']), core.formatMoney(0),
                   'formatted ' + String(raw) + ' as ' + core.formatMoney(row['表A金额']));
    }
  });

  test('free report keeps full counts but exposes only the ten locked rows', () => {
    const rows = Array.from({ length: 14 }, (_, i) => ['N' + i, i < 2 ? '待核' : '1']);
    const report = compare(rows, [], { mode: 'free' });
    assert.equal(report.stats.ALL, 14);
    assert.equal(report.preview.length, 10);
    const reviews = compare(rows, [], { mode: 'free', filter: 'REVIEW' });
    assert.deepEqual(reviews.preview, report.preview.filter(r => r._s === 'REVIEW'));
    assert.ok(report.rows.length <= 10, 'free rows contains ' + report.rows.length + ' records');
  });

  test('free reconciliation respects the product ceiling when given larger limits', () => {
    const rows = Array.from({ length: 14 }, (_, i) => ['K' + i, '1']);
    const report = compare(rows, [], { mode: 'free', previewLimit: 20 });
    assert.ok(report.preview.length <= 10, 'free preview contained ' + report.preview.length);
  });

  test('free merge respects both product ceilings when given larger limits', () => {
    const files = ['A', 'B', 'C'].map(name => table(
      Array.from({ length: 30 }, (_, i) => [name + i, '1']), name + '.csv'));
    const result = engine.merge(files, { mode: 'free', maxFiles: 4, maxRows: 100 });
    assert.ok(result.usedFilesCount <= 2 && result.rows.length <= 50,
              'free merge used ' + result.usedFilesCount + ' files and returned ' + result.rows.length + ' rows');
  });

  for (const value of ['待核', '', '   ', '#N/A']) {
    test('invalid amount ' + JSON.stringify(value) + ' vs zero', () => {
      expectReview(amounts(value, '0'));
      expectReview(amounts('0', value));
    });
  }

  test('invalid entry in a split payment cannot disappear into the sum', () => {
    expectReview(compare([['R', '9.99'], ['R', '待核']], [['R', '9.99']]));
  });

  test('zero and negative amounts are valid', () => {
    for (const [text, expected] of [['0', 0], ['(1,200.00)', -1200], ['－100', -100]]) {
      const report = amounts(text, String(expected));
      assert.equal(onlyRow(report)['对账状态'], '完全一致');
      assert.equal(report.totalA, expected);
      assert.equal(report.totalB, expected);
    }
  });

  test('blank IDs retain original side and spreadsheet row numbers', () => {
    const result = compare([['X', '1'], ['', '3'], ['  ', '4']], [['', '5'], ['X', '1']]);
    assert.equal(result.emptyKeys.length, 3);
    assert.deepEqual(result.emptyKeys.map(r => [r.side, r.rowNumber]).sort(),
                     [['A', 3], ['A', 4], ['B', 2]]);
    assert.equal(result.totalA, 1);
    assert.equal(result.totalB, 1);
  });

  test('subtotal lines excluded once, both source records retained', () => {
    const result = compare([['N', '6'], ['合计', '6']], [['N', '6'], ['总计', '6']]);
    assert.equal(result.totalA, 6);
    assert.equal(result.totalB, 6);
    assert.equal(onlyRow(result)['主键单号'], 'N');
    assert.deepEqual(result.excluded.map(r => [r.side, r.rowNumber]).sort(), [['A', 3], ['B', 3]]);
  });

  test('currencies cannot be added or compared across ledgers', () => {
    for (const result of [
      compare([['X', 'CNY 8'], ['Y', 'USD 7']], [['X', 'CNY 8']]),
      amounts('CNY 10', 'USD 10'),
    ]) {
      assert.match(JSON.stringify(result.warnings ?? []), /混合币种|币种不一致|多币种|mixed.currency/i);
      assert.ok(result.net == null, 'mixed-currency net must be unavailable');
      assert.ok(result.totalA == null || result.totalB == null || result.blocked === true,
                'cross-currency aggregation must be blocked');
    }
  });

  test('leading apostrophe, zero-width and full-width whitespace', () => {
    const result = compare([["\u3000'AB\u200B-01\u3000", '2']], [['AB-01', '2']]);
    const row = onlyRow(result);
    assert.equal(row['主键单号'], 'AB-01');
    assert.equal(row['对账状态'], '完全一致');
  });

  test('case folding is opt-in', () => {
    const a = [['Aa-7', '8']];
    const b = [['AA-7', '8']];
    const separate = compare(a, b);
    assert.deepEqual(separate.rows.map(row => row['主键单号']).sort(), ['AA-7', 'Aa-7']);
    assert.equal(onlyRow(compare(a, b, { ignoreCase: true }))['对账状态'], '完全一致');
  });

  test('leading zeros and 18-digit keys differing in the last digit', () => {
    const ids = [longId, '1234567890123456', '202612140000000001', '202612140000000002'];
    const pairs = ids.map(id => [id, '1']);
    const result = compare(pairs, pairs.toReversed());
    assert.deepEqual(result.rows.map(r => r['主键单号']).sort(), ids.toSorted());
    assert.ok(result.rows.every(r => r['对账状态'] === '完全一致'));
  });

  test('scientific notation needs a precision warning', () => {
    const result = compare([['2.02612E+17', '4']], [['202612140000000001', '4']]);
    assert.match(JSON.stringify(result.warnings ?? []), /科学计数|精度|scientific|precision/i);
    assert.ok(result.rows.every(r => r['对账状态'] !== '完全一致'));
  });

  test('cent arithmetic for split payments and grand totals', () => {
    const split = compare([['K', '0.10'], ['K', '0.20']], [['K', '0.30']]);
    assert.equal(onlyRow(split)['对账状态'], '完全一致');
    assert.equal(split.totalA, 0.30);
    const rows = Array.from({ length: 100 }, (_, i) => [String(i), '0.01']);
    const report = compare(rows, rows);
    assert.equal(report.totalA, 1);
    assert.equal(report.totalB, 1);
    assert.equal(report.net, 0);
  });

  test('tolerance is inclusive, symmetric and can be zero', () => {
    for (const [a, b] of [['10.01', '10'], ['10', '10.01']]) {
      const within = amounts(a, b, { tol: 0.01 });
      assert.equal(onlyRow(within)['对账状态'], '完全一致');
      assert.equal(Math.abs(within.net), 0.01);
      assert.equal(onlyRow(amounts(a, b, { tol: 0 }))['对账状态'], '金额不一致');
    }
    assert.equal(onlyRow(amounts('10.02', '10', { tol: 0.01 }))['对账状态'], '金额不一致');
  });

  test('reconciliation demo distinguishes all four exceptions and two matches', () => {
    const { recA, recB, ...options } = dataset('reconcile');
    const report = engine.reconcile(recA, recB, options);
    const byId = new Map(report.rows.map(row => [row['主键单号'], row]));
    assert.equal(byId.size, 6);
    for (const id of ['SG-101', 'SG-106']) assert.equal(byId.get(id)['对账状态'], '完全一致');
    assert.equal(byId.get('SG-102')['差额(A-B)'], 8);
    assert.match(byId.get('SG-103')['对账状态'], /仅表A|表B漏记/);
    assert.match(byId.get('SG-104')['对账状态'], /仅表B|表A漏记/);
    assert.equal(byId.get('SG-105')['对账状态'], '待人工核对');
  });

  test('same production statistics for free and Pro, preview locked before filtering', () => {
    const pairs = (prefix, count, value) =>
      Array.from({ length: count }, (_, i) => [prefix + i, value]);
    const common = pairs('M', 12, '5');
    const a = [...common, ...pairs('D', 11, '6'), ...pairs('A', 4, '9')];
    const b = [...common, ...pairs('D', 11, '5'), ...pairs('B', 6, '3')];
    const pro = compare(a, b, { mode: 'pro' });
    const free = compare(a, b, { mode: 'free' });
    assert.equal(pro.rows.length, 33);
    assert.equal(pro.totalA, 162);
    assert.equal(pro.totalB, 133);
    assert.equal(pro.net, 29);
    assert.ok(pro.stats && Object.keys(pro.stats).length > 0, 'missing statistics');
    for (const key of ['stats', 'totalA', 'totalB', 'net']) assert.deepEqual(free[key], pro[key]);
    const ids = rows => rows.map(row => row['主键单号']);
    const visible = ids(free.preview);
    assert.equal(new Set(visible).size, 10);
    assert.equal(visible.length, 10);
    assert.ok(free.preview.every(row => row['对账状态'] !== '完全一致'));
    assert.deepEqual(visible, ids(pro.rows.slice(0, 10)));
    for (const filter of ['DIFF', 'ONLY_A', 'ONLY_B', 'MATCH', 'ALL']) {
      const filtered = compare(a, b, { mode: 'free', filter });
      const expected = free.preview.filter(row => filter === 'ALL' || row._s === filter);
      assert.deepEqual(ids(filtered.preview), ids(expected), 'filter ' + filter);
    }
    assert.equal(free.canExport, false);
    assert.equal(pro.canExport, true);
  });

  test('align headers, trim, ignore blank row and deduplicate across files', () => {
    const { mergeFiles, ...options } = dataset('merge-dedup');
    const result = engine.merge(mergeFiles, options);
    assert.deepEqual(result.rows.map(row => row['订单号']).sort(),
                     ['MD-201', 'MD-202', 'MD-203', 'MD-204', 'MD-205']);
    const fourth = result.rows.find(row => row['订单号'] === 'MD-204');
    assert.equal(fourth['商品'], '标签贴');
    assert.equal(String(fourth['数量']), '8');
  });

  test('merge caps files independently from the export row limit', () => {
    const inputs = ['a', 'b', 'c'].map(id => table([[id, '1']], id + '.csv'));
    const free = engine.merge(inputs);
    assert.deepEqual(free.rows.map(r => r.id), ['a', 'b']);
    assert.equal(engine.merge(inputs, { mode: 'pro' }).rows.length, 3);
    const many = table(Array.from({ length: 51 }, (_, i) => ['K' + i, '1']));
    const capped = engine.merge([many]);
    assert.equal(capped.rows.length, 50);
    assert.equal(capped.rows.at(-1).id, 'K49');
    assert.equal(engine.merge([many], { mode: 'pro' }).rows.length, 51);
  });

  for (const [epoch, date] of [[1900, '1900-03-01'], [1904, '1904-01-02']]) {
    test('XLSX workbook order, formula error and ' + epoch + ' dates', async () => {
      const bytes = Buffer.from(fixtures[epoch], 'base64');
      const parsed = await engine.parse(bytes);
      assert.deepEqual(parsed.headers, ['id', 'amount', 'date']);
      assert.equal(parsed.rows.length, 1);
      assert.equal(parsed.rows[0].id, longId, 'read ZIP order instead of workbook order');
      assert.equal(parsed.rows[0].date, date);
      expectReview(engine.reconcile(parsed, table([[longId, '0']], 'B.csv')));
    });
  }
}

// Two fixed XLSX input files. In both ZIPs, sheet1.xml (id WRONG) precedes
// sheet2.xml, but the workbook's first r:id selects sheet2. Its second row
// contains the 18-digit text ID, a cached #N/A error (t="e"), and a date cell
// with built-in number format 14. The date serials are 61 and 1 respectively.
const fixtures = {
  1900:
    'UEsDBBQAAAAIAAAAIQAbgXZV6QAAAPgCAAATAAAAW0NvbnRlbnRfVHlwZXNdLnhtbLWSvU4DMRCEX+XkNoo3pKBAuTRACxS8' +
    'wOLby1nnP3k34fL2+ExEgUIQUqhW9s7MN5a8eT0m4mbyLnCrBpF0B8BmII+sY6JQNn3MHqUc8w4SmhF3BOvV6hZMDEJBljJn' +
    'qO3mgXrcO2kep3LNNoZWZXKsmvtP4cxqFabkrEEpeziE7htleSLo4qwaHmziRREoOEuYNz8DTr7nA+VsO2peMMsT+qKCycF7' +
    'zONbjKO+HHKmZex7a6iLZu+LRXPKhB0PROKdrlN7tGFxmc9ydMTXptfQX8jzy6uBoY6bK5f4yv9jj/V/94D64bcfUEsDBBQA' +
    'AAAIAAAAIQD+W4ZyigAAAPAAAAALAAAAX3JlbHMvLnJlbHONzzEOwjAMBdCrVD5AXRgYUNqJpSviAiZ12qpNHDlBlNuTsSAG' +
    'Rut/vS+bK6+UZwlpmmOqNr+G1MKUczwjJjuxp1RL5FASJ+opl1NHjGQXGhmPTXNC3RvQmb1Z9UML2g8HqG6vyP/Y4txs+SL2' +
    '4TnkHxNfjSKTjpxb2FZ8ii53kaUuKGBn8OPB7g1QSwMEFAAAAAgAAAAhAO3QG3KuAAAAKwEAAA8AAAB4bC93b3JrYm9vay54' +
    'bWyNjssOgjAQRX+lmQ+wQIyJBFi5YaU715UO0EA7zUyNfr74wLh0Na8z997qRjxdiCZ193OQGsaUYqm1dCN6IxuKGJZLT+xN' +
    'WkYetERGY2VETH7WRZbttDcuwFuh5H80qO9dhwfqrh5DeoswziY5CjK6KNBUa7ITK2sS5vtsW0MGuqle3vKpKhiPNRzZIguo' +
    '1661NRSguHRLw60tvl8f+swUhh84/4HzJ6xXD73GaB5QSwMEFAAAAAgAAAAhACM/LsikAAAA/QEAABoAAAB4bC9fcmVscy93' +
    'b3JrYm9vay54bWwucmVsc72RzwqCQBCHX0X2ARw16BDqqYvX6AWWdXRF9w87E+XbtxSVgUSH6DT8ZuD7fTDlASfJg7OkB0/J' +
    'xUyWKqGZ/Q6AlEYjKXUebbx0LhjJMYYevFSj7BGKLNtCWDJEXS6ZSdNWIjRtLpLj7PEbtuu6QeHeqZNByysVcHZhJI3IESpD' +
    'j1yJ54rgNvI0UgWsyxR/lik+yWx+KUM8T0gvk3t+1MPbt+srUEsDBBQAAAAIAAAAIQAynO1ViQAAALMAAAANAAAAeGwvc3R5' +
    'bGVzLnhtbF2OQQvCMAyF/0rpDzB1iAdZdxx42cWL17plVmja0mSw/Xs7EQRvyfde3kvLsgW8eURRK4XIVnuRfAHg0SM5PqSM' +
    'sSpzKuSkruUJnAu6ifcjCtAYcwZyr6i7dsQQ7jOrMS1RrG4qWmcVF+pJrpPVRsMfOZ60cjmHbVjogaX/1FS8G+EbV6ffm90b' +
    'UEsDBBQAAAAIAAAAIQDD8zZlzQAAAJoBAAAYAAAAeGwvd29ya3NoZWV0cy9zaGVldDEueG1sdZFBb8IwDIX/SpVd4ILbHjgg' +
    '11IHErdOggPnqE3XaE1SJV7Zz1+gqAKJ3uzn96xPNl6d/wmdUpz8md6GQnTMww4g1J0yMmzcoGyctM4bybH13xAGr2RzD5ke' +
    '8jTdgpHaCsK7dpAsCb27Jr4QWVTrW1FmIuFCaNtrq87so64DIZNuEJgQbh3UD/fnklsa92v5TWK/lGgkq1c/RLYZMJ8B84UF' +
    'l9NXdXzHOAVUNLZUlas1Qks40kcFJcL4zBadYbrFSNtsHk4g8HQ1mN9B/1BLAwQUAAAACAAAACEAOyDT3dMAAACnAQAAGAAA' +
    'AHhsL3dvcmtzaGVldHMvc2hlZXQyLnhtbHWRwW6DMAyGXwWll+0yA2vpNhlLrD330ieIIJRoJEGJR/f4TUuFOqnc7N//b32y' +
    '8ez8T+iU4uTP9DaUomMevgBC3Skjw5sblI2T1nkjObb+BGHwSja3kOkhT9MCjNRWEN60vWRJ6N058aXIolpfiyoTCZdC215b' +
    'dWQfdR0ImXSDwIRw7aC+u7+X3NK4X8tPErulRCNZ/fdDZJsB8xkwX1iQpln+vt4U24/Pe/UMeEqrmGrpUL28IrSEI60OUCGM' +
    'j6DRGabDjFRk83CigocTwvwbugBQSwECFAAUAAAACAAAACEAG4F2VekAAAD4AgAAEwAAAAAAAAAAAAAAgAEAAAAAW0NvbnRl' +
    'bnRfVHlwZXNdLnhtbFBLAQIUABQAAAAIAAAAIQD+W4ZyigAAAPAAAAALAAAAAAAAAAAAAACAARoBAABfcmVscy8ucmVsc1BL' +
    'AQIUABQAAAAIAAAAIQDt0BtyrgAAACsBAAAPAAAAAAAAAAAAAACAAc0BAAB4bC93b3JrYm9vay54bWxQSwECFAAUAAAACAAA' +
    'ACEAIz8uyKQAAAD9AQAAGgAAAAAAAAAAAAAAgAGoAgAAeGwvX3JlbHMvd29ya2Jvb2sueG1sLnJlbHNQSwECFAAUAAAACAAA' +
    'ACEAMpztVYkAAACzAAAADQAAAAAAAAAAAAAAgAGEAwAAeGwvc3R5bGVzLnhtbFBLAQIUABQAAAAIAAAAIQDD8zZlzQAAAJoB' +
    'AAAYAAAAAAAAAAAAAACAATgEAAB4bC93b3Jrc2hlZXRzL3NoZWV0MS54bWxQSwECFAAUAAAACAAAACEAOyDT3dMAAACnAQAA' +
    'GAAAAAAAAAAAAAAAgAE7BQAAeGwvd29ya3NoZWV0cy9zaGVldDIueG1sUEsFBgAAAAAHAAcAxgEAAEQGAAAAAA==',
  1904:
    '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',
};

async function main() {
  if (!existsSync(engineUrl)) {
    console.error('[BLOCKED] src/core-engine.js missing. Waiting for P0-1. No engine tests executed.');
    process.exitCode = 2;
    return;
  }
  const module = await import(engineUrl.href);
  const core = module.default ?? module.OfflineSheetCore ?? globalThis.OfflineSheetCore ?? module;
  const cases = [];
  registerCases(core, (name, run) => cases.push({ name, run }));
  let failures = 0;
  for (const { name, run } of cases) {
    try {
      await run();
      console.log('[PASS]', name);
    } catch (error) {
      failures++;
      console.error('[FAIL]', name, error.message);
    }
  }
  console.log('Ran %d tests: failures=%d', cases.length, failures);
  if (failures) process.exitCode = 1;
}

await main();
