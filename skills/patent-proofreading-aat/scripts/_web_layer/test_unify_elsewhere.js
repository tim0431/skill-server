/* 模板「跨处统一条（参照形式）」渲染守卫 —— v4.8.2。
 * 自包含：只依赖 ../../assets/report_template.html，用合成数据跑真实模板 JS。
 * 运行：node test_unify_elsewhere.js   （退出码 0=全过）
 * 背景：G82012900CNA 权10 术语不一致条锚在已正确的权10、建议明说改权11，
 *       旧渲染把它当本地改写，凭空补「多个」并标红参照形式。 */
const fs = require('fs');
const path = require('path');
const tplPath = path.join(__dirname, '..', '..', 'assets', 'report_template.html');
const tpl = fs.readFileSync(tplPath, 'utf8');

const DATA = { case_no: 'TEST', sections: [
  { id: 'claim', title: '权利要求校对', claims: [
    { claim_no: 10, text: '【請求項１０】…', translation: '10. …多个第三晶体管，源极及漏极中的一方连接于所述多个第一布线的所述一端，另一方连接于所述多个第一驱动线；多个第四晶体管，源极及漏极中的一方连接于所述多个第一电阻元件的一端，另一方连接于所述多个第四布线；以及多个第六布线，共通地连接于在所述第二方向上排列的多个所述第三至第五晶体管的栅极。',
      issues: [
        { id: 'X1', type: '术语不一致', source: 'translation', bucket_title: '高影响 · 中确信',
          trans_text: '所述第三至第五晶体管的栅极', src_text: '前記第３から第５トランジスタ',
          suggestion: '权11 改为「多个所述第三至第五晶体管的栅极」，与权10 及全篇「第X至第Y」体例一致。' },
        { id: 'X2', type: '平行句型不一致（通顺性）', source: 'translation', bucket_title: '高影响 · 中确信',
          trans_text: '多个第六布线，共通地连接于在所述第二方向上排列的多个所述第三至第五晶体管的栅极',
          src_text: '前記第６配線',
          suggestion: '统一为「与…的栅极共通地连接」：权10 改为「多个第六布线，与在所述第二方向上排列的多个所述第三至第五晶体管的栅极共通地连接」，权11 同步。' }
      ] },
    { claim_no: 1, text: '【請求項１】…', translation: '1. …所述第四布线和所述第五布线的电压被分别被独立地控制。',
      issues: [
        { id: 'X3', type: '笔误', source: 'translation', bucket_title: '高影响 · 高确信',
          trans_text: '所述第四布线和所述第五布线的电压被分别被独立地控制', src_text: '電圧は、それぞれ独立に制御される',
          suggestion: '将「被分别被独立地控制」改为「被分别独立地控制」' }
      ] }
  ] },
  { id: 'spec', title: '说明书校对', paragraphs: [
    { para_no: 16, original: '【００１６】…', translation: '【0016】…此处为参照形式…',
      issues: [
        { id: 'X4', type: '术语不一致', source: 'translation', bucket_title: '高影响 · 中确信',
          trans_text: '参照形式', src_text: '…', suggestion: '【0020】改为「正确形式」，与【0016】一致。' }
      ] },
    { para_no: 30, original: '【００３０】…', translation: '【0030】…原文自身有笔误…',
      issues: [
        { id: 'X5', type: '原文笔误', source: 'original', bucket_title: '原文待确认',
          trans_text: '原文笔误处', src_text: '…', suggestion: '权11 改为「X」（原文类，不得套译文）' }
      ] }
  ] }
] };

const s0 = tpl.indexOf('const REVIEW_DATA');
const s1 = tpl.indexOf('</script>', s0);
let script = tpl.slice(s0, s1)
  .replace('{{REVIEW_DATA_JSON}}', JSON.stringify(DATA))
  .replace('{{DEFAULT_VIEW}}', 'list');

function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
global.location = { search: '', hash: '' };
global.document = {
  createElement: () => ({ set textContent(v){this._t=v;}, get textContent(){return this._t;}, get innerHTML(){return esc(this._t);} }),
  getElementById: () => null, querySelectorAll: () => [], querySelector: () => null,
  addEventListener: () => {}, body: { classList: { toggle: ()=>false, add:()=>{}, remove:()=>{} } },
};
global.window = global;
eval(script);

let pass = 0, fail = 0;
const ok = (n, c) => { if (c) { pass++; } else { fail++; console.log('  FAIL ' + n); } };
const plain = h => h.replace(/<[^>]+>/g, '');
const all = [];
DATA.sections.forEach(s => {
  (s.claims || []).forEach(c => (c.issues || []).forEach(i => { i.claim_no = c.claim_no; i._ptrans = c.translation || ''; all.push(i); }));
  (s.paragraphs || []).forEach(p => (p.issues || []).forEach(i => { i.para_no = p.para_no; i._ptrans = p.translation || ''; all.push(i); }));
});
const by = id => all.find(i => i.id === id);
const X1 = by('X1'), X2 = by('X2'), X3 = by('X3'), X4 = by('X4'), X5 = by('X5');

// 判定
ok('X1 跨处统一条', isUnifyElsewhere(X1) === true);
ok('X2 本地改写非跨处', isUnifyElsewhere(X2) === false);
ok('X3 词对本地非跨处', isUnifyElsewhere(X3) === false);
ok('X4 段落跨处', isUnifyElsewhere(X4) === true);
ok('X5 原文类不判定', isUnifyElsewhere(X5) === false);
ok('仅 X1/X4 被标记', all.filter(isUnifyElsewhere).length === 2);

// 卡片：X1 参照形式
const f1 = rvFixed(X1);
ok('X1 改后明示统一建议', /统一建议/.test(f1.newHtml));
ok('X1 不伪造「多个」', !/diff-add[^>]*>多个/.test(f1.newHtml));
ok('X1 现译不标红', !/hl-trans/.test(f1.oldHtml));
ok('X1 rvNewText 为空', rvNewText(X1) === '');
// 卡片：X2 本地改写仍正确
const f2 = rvFixed(X2);
ok('X2 改后正确整句', plain(f2.newHtml) === '多个第六布线，与在所述第二方向上排列的多个所述第三至第五晶体管的栅极共通地连接');
ok('X2 绿标在「与」', /diff-add[^>]*>与</.test(f2.newHtml));
// 卡片：X3 词对仍可用
ok('X3 词对重建', rvNewText(X3) === '所述第四布线和所述第五布线的电压被分别独立地控制');

// 表格：权10 要素不丢、参照形式不标绿
let claim = null; DATA.sections.forEach(s => (s.claims || []).forEach(c => { if (c.claim_no === 10) claim = c; }));
claim.issues.forEach(i => { i.claim_no = 10; });
const fc = fixedCell(claim.issues, claim.translation);
const body = fc.split('fitem-extra')[0];
ok('表格保留第四晶体管', plain(fc).indexOf('多个第四晶体管') >= 0);
ok('表格保留第一驱动线', plain(fc).indexOf('第一驱动线') >= 0);
ok('表格参照形式不标绿', !/diff-add/.test(body));
ok('表格挂统一建议附注', /统一建议/.test(fc));

// 合成边界
ok('本地含锚点不判跨处', isUnifyElsewhere({ claim_no: 10, source: 'translation', suggestion: '权10 改为「X」，权11 同步。' }) === false);
ok('仅参照提及不判跨处', isUnifyElsewhere({ claim_no: 10, source: 'translation', suggestion: '统一为「X」，与权11 体例一致。' }) === false);
ok('无锚点不判跨处', isUnifyElsewhere({ source: 'translation', suggestion: '权11 改为「X」。' }) === false);
ok('段落本地不判跨处', isUnifyElsewhere({ para_no: 16, source: 'translation', suggestion: '【0016】改为「X」。' }) === false);

console.log('通过 ' + pass + ' 例' + (fail ? '，失败 ' + fail + ' 例' : '，全部通过'));
process.exit(fail ? 1 : 0);