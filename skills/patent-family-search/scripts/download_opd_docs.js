const { chromium } = require('playwright-core');
const fs = require('fs');
const path = require('path');
const https = require('https');
const http = require('http');
const { URL } = require('url');


function safeName(name) {
  return name.replace(/[\\/:*?"<>|]/g, '_').substring(0, 80);
}


function getDisplayName(docName, country) {
  if (!docName) return 'doc';
  if (country === 'JP') {
    // 日本文档：使用日文名（括号前的部分）
    const m = docName.match(/^(.+?)\s*（/);
    return m ? m[1].trim() : docName;
  }
  // 其他国家（US/EP 等）：使用英文名（括号内的部分，或原名）
  const m = docName.match(/（\s*([^）]+?)\s*）/);
  return m ? m[1].trim() : docName;
}


function log(...args) {
  console.log(...args);
}


function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}


async function savePage(page, prefix, outputDir) {
  // 默认不保存调试截图和 HTML，避免占用磁盘并加快执行
  return;
}


async function retry(fn, maxRetries, delayMs, label) {
  for (let attempt = 1; attempt <= maxRetries; attempt++) {
    try {
      return await fn();
    } catch (e) {
      log(`  ${label} failed (attempt ${attempt}/${maxRetries}): ${e.message}`);
      if (attempt < maxRetries) {
        log(`  Retrying in ${delayMs}ms...`);
        await sleep(delayMs);
      } else {
        throw e;
      }
    }
  }
}


function getCountryFromFamilyLine(line) {
  // 同族头部格式：JP\tJP.2023541467.A\t...
  const m = line.match(/^([A-Z]{2})\t/);
  return m ? m[1] : null;
}


// 失败的照会不覆盖此前成功的 download_report.json：另存为 download_report.failed-<时间>.json，
// 并在原报告里记下最近一次失败，方便区分「没有同族文件」和「这次查询失败/超时」。
function writeReport(outputDir, report) {
  const dest = path.join(outputDir, 'download_report.json');
  if (!report.success && fs.existsSync(dest)) {
    let prev = null;
    try { prev = JSON.parse(fs.readFileSync(dest, 'utf8')); } catch (e) { prev = null; }
    if (prev && prev.success) {
      const stamp = new Date().toISOString().replace(/[-:]/g, '').replace(/\..*$/, '');
      const failName = `download_report.failed-${stamp}.json`;
      fs.writeFileSync(path.join(outputDir, failName), JSON.stringify(report, null, 2));
      prev.lastFailedAttempt = { file: failName, query: report.query || null, errors: report.errors || [] };
      fs.writeFileSync(dest, JSON.stringify(prev, null, 2));
      log(`Previous successful download_report.json kept; this failed attempt saved as ${failName}`);
      return;
    }
  }
  fs.writeFileSync(dest, JSON.stringify(report, null, 2));
}


// JP 国内段階の PCT 出願（JP WO2023282235A1 / JPWO2023282235A1 / WO2023/282235）は JP に独立の番号がない。
// JP 照会ではなく WO 公開番号で照会し、同族の JP 行を拾う。
function normalizeQuery(country, number) {
  const c = String(country || '').toUpperCase();
  const raw = String(number || '').toUpperCase().replace(/[\s\-\/.,]/g, '');
  const m = raw.match(/^(?:JP)?WO(\d{4})(\d{6})(?:A\d)?$/);
  if ((c === 'JP' || c === 'WO') && m) {
    return { country: 'WO', number: `${m[1]}${m[2]}`, rewritten: c === 'JP', original: `${c} ${number}` };
  }
  return { country: c, number, rewritten: false };
}


function normalizeAppNo(value) {
  // JP.2022196778.A / JP2022196778A / JP 2022-196778 → JP2022196778A
  const raw = String(value || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
  return raw;
}


function parseDocumentsByFamily(expandedText, defaultCountry) {
  // 解析 expanded text，按同族分组，返回 { family, appNo, docs: [{ name, date, appNo }] }[]
  const lines = expandedText.split('\n');
  const families = [];
  let currentFamily = defaultCountry;
  let currentAppNo = '';        // v2.4.2：同族头部里的申请号，用于按申请排除（分案）
  let currentDocs = [];


  function pushCurrent() {
    if (currentDocs.length > 0) {
      families.push({ family: currentFamily, appNo: currentAppNo, docs: currentDocs });
      currentDocs = [];
      currentAppNo = '';
    }
  }


  for (const line of lines) {
    const family = getCountryFromFamilyLine(line);
    if (family) {
      // 新同族开始：头部形如「JP\tJP.2022196778.A\t...」
      pushCurrent();
      currentFamily = family;
      const cols = line.split('\t');
      currentAppNo = cols.length > 1 ? normalizeAppNo(cols[1]) : '';
      continue;
    }
    // 文件记录格式：\tYYYY-MM-DD\t文件名\t文件组
    const docMatch = line.match(/^\t(\d{4}-\d{2}-\d{2})\t(.+?)\t(.+)$/);
    if (docMatch) {
      currentDocs.push({
        date: docMatch[1],
        name: docMatch[2].trim(),
        group: docMatch[3].trim(),
        appNo: currentAppNo
      });
    }
  }
  pushCurrent();
  return families;
}


/**
 * 从 OPD 展开文本中提取同族元数据（申请号、公开号、授权号等）。
 * 格式：JP\tJP.2023-054678.A\t...\tJP 2023-054678\t...
 * 返回 { JP: { appNo, pubNo, regNo }, ... }
 */
function extractFamilyMetadata(expandedText) {
  const metadata = {};
  const lines = expandedText.split('\n');
  for (const line of lines) {
    const fields = line.split('\t');
    if (fields.length < 2) continue;
    // 同族头部行：第一列为国家代码，第二列为公开号格式
    const countryCode = fields[0].trim();
    if (!/^[A-Z]{2}$/.test(countryCode)) continue;
    if (!/^[A-Z]{2}\./.test(fields[1] || '')) continue;


    const info = {};
    // fields[1]: 公开号 (如 JP.2023-054678.A)
    const pubNoMatch = fields[1].match(/^([A-Z]{2})\.(.+?)\.([A-Z]\d*)?$/);
    if (pubNoMatch) {
      info.pubNo = pubNoMatch[2];
    }


    // 搜索后续字段中的申请号和授权号
    for (let i = 2; i < fields.length; i++) {
      const f = fields[i].trim();
      if (!info.appNo && f.match(/^[A-Z]{2}\s*\d/)) {
        // 可能包含申请号或注册号
        const numMatch = f.match(/([A-Z]{2})\s*(\d[\d-]+)/);
        if (numMatch && !info.appNo) {
          info.appNo = numMatch[2];
        } else if (numMatch && !info.regNo) {
          info.regNo = numMatch[2];
        }
      }
      // 查找特許番号或 Patent No.
      if (f.includes('特許') || /patent\s*no/i.test(f) || /registration/i.test(f)) {
        const numMatch = f.match(/(\d[\d,]+)/);
        if (numMatch) {
          info.regNo = numMatch[1].replace(/,/g, '');
        }
      }
    }


    metadata[countryCode] = info;
  }
  return metadata;
}


/**
 * 跨平台文件下载（替换 curl，Windows 也可用）。
 * @param {string} fileUrl - 要下载的 URL
 * @param {string} destPath - 目标文件路径
 * @param {number} timeoutMs - 超时毫秒数
 * @returns {Promise<number>} 文件大小（bytes）
 */
function downloadFile(fileUrl, destPath, timeoutMs = 120000) {
  return new Promise((resolve, reject) => {
    const parsed = new URL(fileUrl);
    const mod = parsed.protocol === 'https:' ? https : http;
    const options = {
      hostname: parsed.hostname,
      port: parsed.port,
      path: parsed.pathname + parsed.search,
      method: 'GET',
      headers: {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': '*/*',
        'Accept-Language': 'ja,en-US;q=0.9,en;q=0.8',
      },
      timeout: timeoutMs,
    };


    const req = mod.request(options, (res) => {
      // 处理重定向
      if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
        downloadFile(res.headers.location, destPath, timeoutMs)
          .then(resolve)
          .catch(reject);
        return;
      }
      if (res.statusCode !== 200) {
        reject(new Error(`HTTP ${res.statusCode} for ${fileUrl}`));
        return;
      }


      const file = fs.createWriteStream(destPath);
      res.pipe(file);
      file.on('finish', () => {
        file.close(() => resolve(fs.statSync(destPath).size));
      });
      file.on('error', (err) => {
        fs.unlink(destPath, () => reject(err));
      });
    });


    req.on('error', reject);
    req.on('timeout', () => {
      req.destroy();
      reject(new Error(`Download timeout after ${timeoutMs}ms: ${fileUrl}`));
    });
    req.end();
  });
}


const USED_FILENAMES = new Set();

async function downloadDocument(context, link, docInfo, outputDir) {
  try {
    const country = docInfo.family || 'XX';
    const dateClean = (docInfo.date || 'nodate').replace(/-/g, '');
    const displayName = getDisplayName(docInfo.name, country);
    let filenameBase = `${country}_${dateClean}_${safeName(displayName)}`;
    // 同一次运行里同日同名的文书（EP 常见）各存一份：第二份起加 _2、_3
    if (USED_FILENAMES.has(filenameBase)) {
      let k = 2;
      while (USED_FILENAMES.has(`${filenameBase}_${k}`)) k++;
      filenameBase = `${filenameBase}_${k}`;
    }
    USED_FILENAMES.add(filenameBase);
    // 既に取得済みならスキップ（--include で後から追加取得する際の重複を防ぐ）
    const existing = path.join(outputDir, `${filenameBase}.pdf`);
    if (fs.existsSync(existing) && fs.statSync(existing).size > 1000) {
      log(`  Skipped (already exists): ${filenameBase}.pdf`);
      return { success: true, type: 'pdf', filename: `${filenameBase}.pdf`, size: fs.statSync(existing).size, skipped: true };
    }
    log(`  Downloading ${country}: ${filenameBase}...`);


    const [viewerPage] = await Promise.all([
      context.waitForEvent('page', { timeout: 30000 }),
      link.click()
    ]);
    // 不等 networkidle（该站有持续后台请求，实测每件白等 10 秒以上）：等 PDF 嵌入元素出现即可，最多 20 秒。
    await viewerPage.waitForLoadState('domcontentloaded').catch(() => {});
    await viewerPage.waitForFunction(() => {
      const e = document.querySelector('embed#h0400_imgPdfObj');
      return !!(e && e.src) || /\.pdf(\?|$)/.test(location.href);
    }, null, { timeout: 20000, polling: 300 }).catch(async () => {
      await viewerPage.waitForLoadState('networkidle', { timeout: 15000 }).catch(() => {});
    });


    // 尝试多种方式获取 PDF URL
    let pdfUrl = await viewerPage.evaluate(() => {
      const embed = document.querySelector('embed#h0400_imgPdfObj');
      if (embed && embed.src) return embed.src;
      const iframe = document.querySelector('iframe');
      if (iframe && iframe.src) return iframe.src;
      const object = document.querySelector('object');
      if (object && object.data) return object.data;
      return null;
    });


    // 如果页面 URL 本身就是 PDF，也接受
    if (!pdfUrl) {
      const viewerUrl = viewerPage.url();
      if (viewerUrl && (viewerUrl.endsWith('.pdf') || viewerUrl.includes('.pdf?'))) {
        pdfUrl = viewerUrl;
      }
    }


    if (pdfUrl) {
      const dest = path.join(outputDir, `${filenameBase}.pdf`);
      const fileSize = await downloadFile(pdfUrl, dest, 120000);
      log(`    Saved PDF: ${filenameBase}.pdf (${fileSize} bytes)`);
      await viewerPage.close();
      return { success: true, type: 'pdf', filename: `${filenameBase}.pdf`, size: fileSize };
    } else {
      const htmlDest = path.join(outputDir, `${filenameBase}_viewer.html`);
      fs.writeFileSync(htmlDest, await viewerPage.content());
      log(`    Saved viewer HTML: ${filenameBase}_viewer.html`);
      await viewerPage.close();
      return { success: true, type: 'html', filename: `${filenameBase}_viewer.html` };
    }
  } catch (e) {
    log(`    Error downloading [${docInfo.name || ''}]: ${e.message}`);
    return { success: false, error: e.message };
  }
}


function isFinalDispositionDocument(docName, country) {
  // 最终审查结果（授权/驳回决定等）：只报告结果，不下载
  const finalPatterns = {
    JP: [
      { pattern: /特許査定/, status: 'granted', label: '特許査定' },
      { pattern: /拒絶査定/, status: 'rejected', label: '拒絶査定' },
    ],
    US: [
      { pattern: /notice\s+of\s+allowance/i, status: 'allowed', label: 'Notice of Allowance' },
      { pattern: /issue\s+notification/i, status: 'issued', label: 'Issue Notification' },
      { pattern: /egrant/i, status: 'issued', label: 'eGrant' },
      { pattern: /patent\s+issued/i, status: 'issued', label: 'Patent Issued' },
      { pattern: /notice\s+of\s+patent/i, status: 'issued', label: 'Notice of Patent' },
      { pattern: /express\s+abandonment/i, status: 'withdrawn', label: 'Express Abandonment' },
      { pattern: /notice\s+of\s+abandonment/i, status: 'abandoned', label: 'Notice of Abandonment' },
    ],
    EP: [
      { pattern: /decision\s+to\s+grant/i, status: 'granted', label: 'Decision to grant a European patent' },
      { pattern: /communication\s+about\s+intention\s+to\s+grant/i, status: 'intended-to-grant', label: 'Communication about intention to grant' },
      { pattern: /intention\s+to\s+grant/i, status: 'intended-to-grant', label: 'Intention to grant a European patent' },
      { pattern: /rule\s+71\s*\(3\)/i, status: 'intended-to-grant', label: 'Rule 71(3) EPC' },
      { pattern: /decision\s+to\s+refuse/i, status: 'refused', label: 'Decision to refuse' },
      { pattern: /deemed\s+to\s+be\s+withdrawn/i, status: 'deemed-withdrawn', label: 'Application deemed to be withdrawn' },
      { pattern: /withdrawal\s+of\s+(?:the\s+)?(?:european\s+(?:patent\s+)?)?application/i, status: 'withdrawn', label: 'Withdrawal of the application' },
    ],
    KR: [
      { pattern: /decision\s+on\s+registration|decision\s+to\s+grant/i, status: 'granted', label: 'Written Decision on Registration' },
      { pattern: /decision\s+(?:on|of)\s+rejection|decision\s+to\s+reject|decision\s+of\s+refusal/i, status: 'rejected', label: 'Decision of Rejection' },
    ],
    CN: [
      { pattern: /notification\s+to\s+grant|授予发明专利权通知/i, status: 'granted', label: 'Notification to Grant Patent Right' },
      { pattern: /decision\s+(?:of|on)\s+rejection|驳回决定/i, status: 'rejected', label: 'Decision of Rejection' },
    ],
  };


  const patterns = finalPatterns[country] || [];
  for (const p of patterns) {
    if (p.pattern.test(docName)) {
      return p;
    }
  }
  return null;
}


let includeRegexes = [];


const US_CLAIMS_REPLY_RE = /amendment\/request\s+for\s+reconsideration|response\s+after\s+final|amendment\s+submitted\/entered\s+with\s+filing|response\s+to\s+election\s*\/\s*restriction/i;


function matchesInclude(docName) {
  if (!includeRegexes.length) return false;
  return includeRegexes.some(re => re.test(docName || ''));
}


function isWantedDocument(docName, country) {
  // 最终审查结果文件不下载（只报告结果）
  if (isFinalDispositionDocument(docName, country)) return false;


  // 全局跳过词（行政/杂项文件，任何国家都跳过）
  const skipPatterns = [
    /acknowledgment\s*receipt/i, /fee\s*(worksheet|payment)/i, /electronic\s*fee/i,
    /ids\s*form/i, /information\s*disclosure/i,
    /filing\s*receipt/i, /welcome\s*letter/i, /notice\s*of\s*publication/i,
    /bibliographic\s*data/i, /index\s*of\s*claims/i,
    /search\s*information/i, /examiner's\s*search/i, /search\s*strategy/i,
    /foreign\s*reference/i, /list\s*of\s*references/i, /other\s*reference/i,
    /right-claiming\s*document/i, /instructions/i, /placeholder/i,
    /publication\s*pamphlet/i, /translation\s*of\s*the\s*international/i,
    /copy\s*of\s*the\s*international/i, /search\s*started/i,
    /information\s*on\s*search/i, /examination\s*started/i,
    /change\s*to\s*the\s*title/i, /\(electronic\)\s*receipt/i,
    /transmission\s*of\s*the\s*certificate/i,
    /priority\s*documents?\s*electronically/i,
    /international\s+publication\s+pamphlet/i,
    /copy\s+of\s+the\s+translated\s+international\s+search\s+report/i,
    /copy\s+of\s+the\s+international\s+search\s+report/i,
    /copy\s+of\s+the\s+international\s+preliminary\s+report/i,
    /translation\s+of\s+the\s+international\s+preliminary\s+report/i,
    /request\s+for\s+entry\s+into\s+the\s+european\s+phase/i,
    /request\s+for\s+a\s+change\s+to\s+the\s+title/i,
    /text\s+intended\s+for\s+grant/i,
    /intention\s+to\s+grant\s+\(signatures\)/i,
    /annex\s+to\s+the\s+communication\s+about\s+intention\s+to\s+grant/i,
    /bibliographic\s+data\s+of\s+the\s+european\s+patent\s+application/i,
    /filing\s+of\s+the\s+translations\s+of\s+the\s+claims/i,
    /french\s+translation\s+of\s+claims/i,
    /german\s+translation\s+of\s+the\s+claims/i,
    /transmission\s+of\s+the\s+certificate/i,
    /drawings?(-other\s+than\s+black\s+and\s+white\s+line\s+drawings)?/i,
    /description\s*$/i, /claims\s*$/i, /abstract\s*$/i, /specification\s*$/i,
    /power\s+of\s+attorney/i,
    /preliminary\s+amendment/i,
    /fee\s+worksheet/i,
    /priority\s+documents?\s+electronically\s+retrieved/i,
    /electronic\s+filing\s+system\s+acknowledgment\s+receipt/i,
    /electronic\s+fee\s+payment/i,
    /welcome\s+letter/i,
    /notice\s+of\s+publication/i,
    /examiner\s+interview\s+summary/i,
    /issue\s+information/i,
    /claims\s+amended\s+in\s+accordance\s+with\s+article\s+28/i,
    /attached\s+drawings\s+of\s+the\s+specification\s+modified/i,
    /statement\s+amended\s+in\s+accordance\s+with\s+article\s+28/i,
    /declaration\s+or\s+statement\s+amended/i,
    /request\s+for\s+substantive\s+examination/i,
    /first\s+search/i,
    /instructions/i,
    /right-claiming\s+document/i,
    /attached\s+document/i,
    /drawings/i,
    /description/i,
    /明細書/i, /図面/i, /要約書/i, /添付書類/i, /優先権書類/i,
    /日本語国際公開要約/i, /日本語国際公開/i, /国際公開/i,
    /国内書面/i, /出願審査請求/i, /特許性に関する国際予備報告/i, /国際調査報告/i,
    /受理書類/i, /出願書類/i,
    /分類情報/i, /引用情報/i, /ノート\/サーチ/i, /開示書類/i, /不明/i,
    /request\s+for\s+correction\/amendment\s+of\s+the\s+text\s+proposed\s+for\s+grant/i,
    /request\s+for\s+correction\s+of\s+the\s+text\s+proposed\s+for\s+grant/i,
    /letter\s+accompanying\s+subsequently\s+filed\s+items/i,
    /amended\s+description\s+with\s+annotations/i,
    /amended\s+claims\s+filed\s+after\s+receipt\s+of\s+\(european\)\s+search\s+report/i,
    /amended\s+description\s+filed\s+after\s+receipt\s+of\s+\(european\)\s+search\s+report/i,
    /request\s+for\s+correction\s+of\s+the\s+text\s+proposed\s+for\s+grant/i,
    /filing\s+of\s+the\s+translations\s+of\s+the\s+claims/i,
    /french\s+translation\s+of\s+claims/i,
    /german\s+translation\s+of\s+the\s+claims/i,
    /transmission\s+of\s+the\s+certificate\s+for\s+a\s+european\s+patent/i,
  ];


  // 保留词（仅审查通知书 + 申请人答复，排除行政/申请文件和最终审查结果）
  const keepPatterns = [
    // US 通知书
    /non-final\s+rejection/i, /final\s+rejection/i,
    /restriction\s+requirement/i, /advisory\s+action/i, /ex\s+parte\s+quayle/i,
    // US 答复（仅针对OA的答复）
    /amendment\/request\s+for\s+reconsideration/i, /response\s+after\s+final/i,
    /applicant\s+arguments/i,
    // US 复审
    /appeal\s+brief/i, /examiner's\s+answer/i, /ptab\s+decision/i,
    // EP 通知书
    /european\s+search\s+report/i, /european\s+search\s+opinion/i,
    /supplementary\s+european\s+search\s+report/i,
    /decision\s+to\s+refuse/i,
    /communication\s+regarding\s+the\s+transmission\s+of\s+the\s+european\s+search\s+report/i,
    // EP 答复（仅针对审查意见的修改）
    /amended\s+claims\s*$/i, /amended\s+description\s*$/i,
    // Amendments received before examination 实为针对检索意见的答复意见书；标记版权利要求显示修改处
    /amendments?\s+received\s+before\s+examination/i, /amended\s+claims\s+with\s+annotations/i,
    /reply\s+to\s+communication\s+from\s+the\s+examining\s+division/i,
    // EP 实审通知书（Art.94(3)）
    /communication\s+from\s+the\s+examining\s+division/i, /^annex\s+to\s+the\s+communication\s*$/i,
    // EP 复审
    /notice\s+of\s+appeal/i, /grounds\s+of\s+appeal/i,
    // JP 通知书（仅官方通知书）
    // 注：拒絶査定/特許査定 是最终处分，内容上等同「审查结论」，此前漏在保留词外，
    //     导致審判请求案件拿不到査定文本，补入。
    /拒絶理由通知/i, /拒絶査定/i, /特許査定/i,
    // 検索報告書（登録調査機関作成）内含审查员实际参照的引例，对答复有参考价值，补入。
    /検索報告書/i,
    // JP 答复（仅针对通知书的答复）
    /意見書/i, /補正書/i, /審判請求/i, /審決/i,
    // KR 通知书 / 答复
    /request\s+for\s+the\s+submission\s+of\s+an\s+opinion/i,
    /notification\s+of\s+reason\s+for\s+refusal/i,
    /^written\s+opinion\b/i,
    /amendment\s+including\s+specification/i,
    // CN 通知书
    /first\s+notice\s+of\s+examination\s+opinion/i,
    /审查意见通知/i, /驳回决定/i, /授予专利权通知/i,
    // CN 答复
    /意见陈述/i, /修改\s*文件/i, /补正/i,
  ];


  for (const sp of skipPatterns) {
    if (sp.test(docName)) return false;
  }
  for (const kp of keepPatterns) {
    if (kp.test(docName)) return true;
  }
  return false;
}


function docCategory(docName, country) {
  // 书类性质分类，用于前端高亮：office=通知书 / response=意见陈述 / amendment=修改·补正 / other
  // 判定顺序很重要：先把「意见陈述」挑出来，否则 Amendment/Request for Reconsideration
  // 这类含 amendment 字样的答复文书会被误判成修改文件。
  const n = docName || '';

  // ⓪ 申请人侧的「请求书」——名称里带 examination/請求，但性质是申请人自己提交的请求，
  //    不是审查通知书。必须先于 ③ 判定：③ 的 examination 会把它抓成 office，
  //    于是「只看通知书／答复／修改」筛选里会冒出申请人自己的请求书。
  //    （出願審査請求 在 isWantedDocument 的 skipPatterns 里本就不下载，分类应与之一致。）
  if (/出願審査請求/.test(n) ||
      /request\s+for\s+(substantive\s+)?examination\b/i.test(n)) {
    return 'other';
  }

  // ① 意见陈述（申请人答复）
  //   審判請求書 也归这里：它是申请人提交的、含请求理由的书面文件，且
  //   isWantedDocument 的 keepPatterns 明确把它算作要下载的「答复」。
  //   若归 other，会出现「带★却显示灰色」——筛选一开就被自己藏掉。
  if (/意見書|上申書|応答書|審判請求書/.test(n) ||
      /^written\s+opinion\b/i.test(n) ||
      /amendment\s*\/\s*request\s+for\s+reconsideration/i.test(n) ||
      /reply\s+to\s+communication/i.test(n) ||
      /amendments?\s+received\s+before\s+examination/i.test(n) ||
      /applicant\s+arguments|remarks|response\s+after\s+final|observations|written\s+submission|arguments/i.test(n)) {
    return 'response';
  }

  // ①' 官方「命令・提醒」类文书：发文人是专利局，但名称里可能带 補正/amendment 字样，
  //     必须先于 ② 判定，否则会被 補正 或 /amend/i 误抓成申请人提交的修改文件。
  if (/補正命令|訂正命令|方式指令/.test(n) || /^reminder\b/i.test(n)) {
    return 'office';
  }

  // ② 修改 / 补正
  if (/補正|訂正/.test(n) || /amend/i.test(n)) {
    return 'amendment';
  }

  // ③ 通知书 / 官方文书
  if (/拒絶理由|拒絶査定|特許査定|審決|登録異議|検索報告書|審査前置移管通知/.test(n) ||
      /submission\s+of\s+an\s+opinion|reason\s+for\s+refusal/i.test(n) ||
      /rejection|requirement|advisory|quayle|search\s+report|search\s+opinion|communication|notification|invitation|summons|decision|notice|reminder|examination|report/i.test(n)) {
    return 'office';
  }

  return 'other';
}


async function waitForResultReady(resultPage, timeout) {
  // 等结果页真正可用：同族表已渲染，或出现「无数据」提示。
  // 不用 waitForLoadState('networkidle')——该站有持续后台请求，networkidle 会白等 20 秒以上。
  await resultPage.waitForLoadState('domcontentloaded').catch(() => {});
  const deadline = Date.now() + Math.min(timeout || 60000, 45000);
  let txt = '';
  while (Date.now() < deadline) {
    txt = await resultPage.locator('body').innerText().catch(() => '');
    if (txt.includes('書類グループ') || txt.includes('ファミリー件数') ||
        txt.includes('該当するデータ') || txt.includes('見つかりません') ||
        txt.includes('表示できません') || txt.includes('キャプチャ認証')) {
      return txt;
    }
    await sleep(300);
  }
  return txt;
}


async function run(options) {
  const { outputDir, families: familiesRaw, maxDocs, headless, timeout, maxRetries, dryRun, includeFinal, excludeApps: excludeAppsRaw, onlyOffice } = options;
  const _q = normalizeQuery(options.country, options.number);
  const country = _q.country;
  const number = _q.number;
  if (_q.rewritten) {
    log(`JP 国内段階の WO 番号 ${_q.original} → WO ${number} で照会します（JP 同族は WO の同族一覧から取得）`);
  }


  const mode = options.mode || 'simple';


  const targetFamilies = new Set(
    (familiesRaw || '')
      .split(',')
      .map(s => s.trim().toUpperCase())
      .filter(Boolean)
  );
  // 默认：如果用户没指定，仅下载查询国同族
  const defaultDownloadFamilies = targetFamilies.size === 0;
  if (defaultDownloadFamilies) {
    targetFamilies.add(country);
    if (_q.rewritten) targetFamilies.add('JP');
  }
  // v2.4.2：按申请号排除（用户选「不含分案」时，把推定分案的申请号传进来）
  const excludeApps = new Set(
    String(excludeAppsRaw || '')
      .split(',')
      .map(x => normalizeAppNo(x))
      .filter(Boolean)
  );


  if (!fs.existsSync(outputDir)) {
    fs.mkdirSync(outputDir, { recursive: true });
  }


  // 复用磁盘 profile：/p0000 门户页冷加载实测 16~36 秒，profile 热起来后仅约 2~4 秒。
  // 传 --profile-dir 时使用持久化上下文，让 HTTP 缓存与 Cookie 跨任务保留。
  const UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36';
  let browser;
  let context;
  if (options.profileDir) {
    fs.mkdirSync(options.profileDir, { recursive: true });
    context = await chromium.launchPersistentContext(options.profileDir, {
      headless,
      userAgent: UA,
      acceptDownloads: true
    });
    browser = context; // 持久化上下文本身即 browser，close() 语义一致
  } else {
    browser = await chromium.launch({ headless });
    context = await browser.newContext({ userAgent: UA, acceptDownloads: true });
  }
  const page = context.pages().length > 0 ? context.pages()[0] : await context.newPage();


  const report = {
    country,
    number,
    families: Array.from(targetFamilies),
    excludeApps: Array.from(excludeApps),
    dryRun,
    startTime: new Date().toISOString(),
    success: false,
    finalOutcomes: {},
    documents: [],
    errors: []
  };


  try {
    log('Opening J-PlatPat OPD...');
    await retry(
      () => page.goto('https://www.j-platpat.inpit.go.jp/p0000', { waitUntil: 'domcontentloaded', timeout }),
      maxRetries,
      5000,
      'Open J-PlatPat OPD'
    );
    // 不要用 waitUntil:'networkidle'：门户页存在持续后台请求，networkidle 实测白等 20 秒以上。
    // 改为等照会目标控件就绪即可。
    await retry(
      () => page.waitForSelector('#p00_rdoSearchTargetButton_1-input', { state: 'attached', timeout }),
      maxRetries,
      2000,
      'Wait for OPD form ready'
    );
    await savePage(page, '01_homepage', outputDir);


    log('Selecting OPD照会...');
    await retry(
      () => page.locator('#p00_rdoSearchTargetButton_1-input').click(),
      maxRetries,
      2000,
      'Select OPD照会'
    );
    await sleep(1000);
    await savePage(page, '02_opd_selected', outputDir);


    // 选择国家
    log(`Selecting country: ${country}...`);
    await retry(
      () => page.locator('#p00_srchCondtn_btnOpdNoInputCountry').click(),
      maxRetries,
      2000,
      'Open country selector'
    );
    await sleep(800);
    await savePage(page, '03_country_selector', outputDir);


    const countryText = countryMap(country);
    await retry(
      async () => {
        const el = page.locator(`text=${countryText}`).first();
        if (!await el.isVisible().catch(() => false)) throw new Error('Country option not visible');
        await el.click({ force: true });
      },
      maxRetries,
      2000,
      `Select country ${countryText}`
    );
    log(`Selected ${countryText}`);
    await sleep(500);


    // 输入号码
    log(`Filling number: ${number}`);
    await page.locator('#p00_srchCondtn_txtOpdNoInputNo').fill(number);
    await savePage(page, '04_form_filled', outputDir);


    // 点击照会
    log('Clicking 照会...');
    let resultPage;
    try {
      [resultPage] = await Promise.all([
        context.waitForEvent('page', { timeout: 30000 }),
        page.locator('#p00_searchBtn_btnOpdInquiry').click()
      ]);
      await retry(
        () => resultPage.waitForLoadState('domcontentloaded'),
        maxRetries,
        3000,
        'Wait for result page'
      );
      await waitForResultReady(resultPage, timeout);
    } catch (e) {
      await savePage(page, '05_search_error', outputDir);
      throw new Error(`Failed to open result page: ${e.message}`);
    }


    await savePage(resultPage, '06_result_page', outputDir);
    const resultText = await resultPage.locator('body').innerText();
    fs.writeFileSync(path.join(outputDir, 'document_list.txt'), resultText);
    log('Result page saved.');


    // 反爬限流：J-PlatPat 会返回图形验证码页。必须显式识别，
    // 否则会被当成「0 件」静默返回，看起来像号码查不到。
    if (resultText.includes('キャプチャ認証') || resultText.includes('画像に表示されている数字')) {
      log('BLOCKED: J-PlatPat returned a CAPTCHA (キャプチャ認証).');
      report.success = false;
      report.blocked = true;
      report.errors.push(
        'J-PlatPat 返回图形验证码（キャプチャ認証），本次被反爬限流拦截。'
        + '原因通常是短时间内照会次数过多（含反复重试）。请等待一段时间后再试，'
        + '并避免连续批量查询。');
      writeReport(outputDir, report);
      await browser.close();
      return report;
    }

    // 官方定期维护：停服期间照会结果页会被重定向到静态页 /mainte.html，
    // 页面只有「メンテナンス情報／本機能は現在サービスを停止しております」，
    // 既不含「該当するデータ」也不含任何书类。若不显式识别，会被下面的
    // 「0 件」分支吞掉，输出成「Found 0 candidate documents」，
    // 看起来就像该号码在 J-PlatPat 无数据，把排查方向引到号码/国别上。
    // （2026-11-23 CN115842053 实测：官网公告 11/20 20:00〜11/24 09:00 JST
    //   停止特許・実用新案の検索・照会機能および OPD サービス）
    const inMaintenance = /mainte\.html/i.test(resultPage.url())
      || resultText.includes('サービスを停止')
      || resultText.includes('メンテナンス情報')
      || resultText.includes('This service is currently suspended');
    if (inMaintenance) {
      log('SUSPENDED: J-PlatPat 照会／OPD サービスはメンテナンス停止中です（/mainte.html）。');
      report.success = false;
      report.blocked = true;
      report.maintenance = true;
      report.errors.push(
        'J-PlatPat の照会／OPD サービスは現在メンテナンス停止中です'
        + '（照会結果頁が /mainte.html にリダイレクトされました）。'
        + '停止期間は https://www.j-platpat.inpit.go.jp/html/c0300/mainte.html で確認し、'
        + '期間終了後に再実行してください。番号の誤りではありません。');
      writeReport(outputDir, report);
      await browser.close();
      return report;
    }

    // 官方系统异常页：必须显式判失败，避免走成「成功（0 件）」覆盖此前已成功的报告
    const isSystemError = resultText.includes('システムエラーが発生')
      || resultText.includes('システムエラー')
      || resultText.includes('一時的にご利用いただけません')
      || /\bSystem\s+Error\b/i.test(resultText);
    if (isSystemError) {
      log('ERROR: J-PlatPat returned a system error page (システムエラー).');
      report.success = false;
      report.blocked = true;
      report.errors.push('J-PlatPat OPD returned a system error page (システムエラーが発生しました)');
      writeReport(outputDir, report);
      await browser.close();
      return report;
    }

    // 检查是否有数据
    if (resultText.includes('該当するデータ') || resultText.includes('見つかりません') || resultText.includes('表示できません') || resultText.includes('0件')) {
      log('No data found for this number.');
      report.success = false;
      report.errors.push('No data found in J-PlatPat OPD');
      writeReport(outputDir, report);
      await browser.close();
      return report;
    }


    // 展开文档列表
    log('Expanding document list...');
    const expandBtns = await resultPage.locator('a#h0200_btnDocLstExpand').all();
    log(`Found ${expandBtns.length} expand buttons.`);
    if (expandBtns.length > 0) {
      for (let i = 0; i < expandBtns.length; i++) {
        try {
          await retry(async () => {
            try {
              await expandBtns[i].scrollIntoViewIfNeeded();
              await expandBtns[i].click({ timeout: 10000 });
            } catch (inner) {
              // 元素落在视口外时，Playwright 的可操作性检查会一路重试到超时
              // （实测每个失败按钮白等 30s × 2 = 60s）。
              // 展开按钮是 <a href="javascript:void(0)">，直接派发 DOM click 即可绕过可操作性检查。
              await expandBtns[i].evaluate(el => el.click());
            }
          }, 2, 1500, `Expand button ${i}`);
        } catch (e) {
          log(`  Warning: failed to expand button ${i}: ${e.message}`);
        }
        await sleep(500);
      }
      // 收敛等待：先给最后一批请求留出返回时间，再等正文长度连续稳定为止。
      // 替代原先「每个按钮固定等 1.5 秒」的硬等待（8 个按钮即 12 秒，且仍可能漏展开）。
      await sleep(1500);
      let __lastLen = -1;
      let __stable = 0;
      const __deadline = Date.now() + 20000;
      while (Date.now() < __deadline) {
        const __len = (await resultPage.locator('body').innerText().catch(() => '')).length;
        if (__len === __lastLen) {
          if (++__stable >= 5) break;
        } else {
          __stable = 0;
          __lastLen = __len;
        }
        await sleep(300);
      }
    }
    const expandedText = await resultPage.locator('body').innerText();


    // 按同族解析文档
    const families = parseDocumentsByFamily(expandedText, country);
    if (families.length === 0) {
      log('ERROR: Parsed 0 family groups from OPD result page; keeping previous successful report/list if any.');
      report.success = false;
      report.errors.push('Parsed 0 family groups from J-PlatPat OPD result page');
      writeReport(outputDir, report);
      await browser.close();
      return report;
    }
    fs.writeFileSync(path.join(outputDir, 'document_list_expanded.txt'), expandedText);
    log(`Parsed ${families.length} family groups from expanded text.`);
    for (const f of families) {
      log(`  ${f.family}: ${f.docs.length} documents`);
    }


    // 复杂模式：提取同族元数据（申请号/公开号/授权号）
    if (mode === 'complex') {
      const familyMeta = extractFamilyMetadata(expandedText);
      report.familyMetadata = familyMeta;
      log('Complex mode: extracted family metadata:', JSON.stringify(familyMeta));
    }


    // 筛选目标同族
    const selectedFamilySet = new Set(families.filter(f => targetFamilies.has(f.family)).map(f => f.family));


    // 收集所有候选文件（按同族 + 关键词过滤），记录原始链接索引；最终审查结果只记录不下载
    const candidateDocs = [];
    let globalDocIndex = 0;
    for (const family of families) {
      const isSelected = selectedFamilySet.has(family.family);
      // US 答复书只有修改说明，完整权项在同日（同一申请）提交的「Claims」里，一并下载
      const usReplyKeys = family.family === 'US'
        ? new Set(family.docs.filter(d => US_CLAIMS_REPLY_RE.test(d.name || '')).map(d => (d.appNo || '') + '|' + d.date))
        : null;
      for (const doc of family.docs) {
        const finalDisp = isFinalDispositionDocument(doc.name, family.family);
        const usPairedClaims = !!usReplyKeys && /^claims\s*$/i.test((doc.name || '').trim()) &&
                               usReplyKeys.has((doc.appNo || '') + '|' + doc.date);
        // wanted 与「本次是否选中该国」解耦：先照会后下载的两步流程里，
        // 第一步需要知道每个国家「如果下载能拿到几件」。
        const appExcluded = !!doc.appNo && excludeApps.has(doc.appNo);
        const wanted = !finalDisp && !appExcluded && officeOk &&
                       (isWantedDocument(doc.name, family.family) || usPairedClaims || matchesInclude(doc.name));
        const category = usPairedClaims ? 'amendment' : docCategory(doc.name, family.family);
        const officeOk = !onlyOffice || category === 'office';
        const rec = {
          family: family.family,
          name: doc.name,
          date: doc.date,
          group: doc.group || '',
          category: category,
          wanted: wanted,
          candidate: !!(isSelected && wanted),
          downloaded: false,
          skipped: !wanted,
          appNo: doc.appNo || '',
          reason: appExcluded ? 'excluded-app' : ''
        };
        if (finalDisp) {
          // 最终审查结果：写入报告（同一国有多件时取日期最新的），默认不下载
          const prevFinal = report.finalOutcomes[family.family];
          if (!(prevFinal && (prevFinal.date || '') > (doc.date || ''))) report.finalOutcomes[family.family] = {
            status: finalDisp.status,
            label: finalDisp.label,
            date: doc.date,
            documentName: doc.name
          };
          rec.reason = 'final-disposition';
          rec.outcome = finalDisp.status;
          rec.candidate = false;
          // --include-final：審判請求案件需要拒絶査定正文，允许把最终処分文书一并下载
          // 注：isWantedDocument 对最终処分文书一律 return false，故此处不再经过该闸门。
          if (includeFinal && isSelected) {
            rec.reason = 'final-disposition (included)';
            rec.wanted = true;
            rec.candidate = true;
            rec.skipped = false;
            candidateDocs.push({ ...doc, family: family.family, linkIndex: globalDocIndex, _rec: rec });
          }
          report.documents.push(rec);
        } else if (isSelected && wanted) {
          candidateDocs.push({ ...doc, family: family.family, linkIndex: globalDocIndex, _rec: rec });
          report.documents.push(rec);
        } else {
          report.documents.push(rec);
        }
        globalDocIndex++;
      }
    }
    log(`Found ${candidateDocs.length} candidate documents after filtering.`);


    // 限制下载数量（max-docs 限制的是实际下载数量，不是迭代次数）
    const docsToDownload = candidateDocs.slice(0, maxDocs || 50);
    log(`Will download ${docsToDownload.length} documents (max-docs: ${maxDocs || 50}).`);


    // 🔴 CHECKPOINT: dry-run or confirm download
    log(`🔴 CHECKPOINT: Found ${docsToDownload.length} document(s) to download.`);
    if (dryRun) {
      log('Dry-run mode: skipping downloads. Document list saved to document_list_expanded.txt');
      report.success = true;
      // 注意：这里**不要**再把 docsToDownload 追加进 report.documents。
      // 上面的收集循环已经把每一份文书（含候选）以完整字段写入，
      // 早期在这里补一次候选清单的做法会造成同一份文书出现两条记录。
      report.candidateCount = docsToDownload.length;
      writeReport(outputDir, report);
      await browser.close();
      return report;
    }


    // 获取所有原文链接
    const links = await resultPage.locator('a').filter({ hasText: /^原文$/ }).all();
    log(`Found ${links.length} 原文 links on page.`);


    if (links.length === 0) {
      log('No downloadable documents found.');
      report.success = true;
      writeReport(outputDir, report);
      await browser.close();
      return report;
    }


    // 按记录的 linkIndex 下载，确保每个候选文件对应正确的原文链接
    // 下载结果写回收集阶段的那条记录（同族、文书名、日期都在上面），不再另起一条：
    // 另起的那条没有 family/name，分析脚本认不出，而原记录又一直停在 downloaded:false。
    const recordResult = (doc, res) => {
      const ok = !!(res && res.success);
      const rec = doc._rec || { family: doc.family, name: doc.name, date: doc.date };
      Object.assign(rec, {
        success: ok,
        downloaded: ok,                      // 本地已有该文书的文件（含先前已下载、本次跳过的）
        already_present: ok && !!res.skipped,
        filename: ok ? res.filename : (rec.filename || ''),
        type: ok ? res.type : rec.type,
        size: ok ? res.size : rec.size,
        appNo: doc.appNo || rec.appNo || '',
        docName: doc.name || '',
      });
      if (ok) delete rec.error; else rec.error = (res && res.error) || 'download failed';
      if (!doc._rec) report.documents.push(rec);
    };
    let downloaded = 0;
    for (const doc of docsToDownload) {
      if (doc.linkIndex >= links.length) {
        log(`  Warning: link index ${doc.linkIndex} out of range (${links.length}). Skipping ${doc.name}.`);
        recordResult(doc, { success: false, error: 'Link index out of range' });
        continue;
      }
      const link = links[doc.linkIndex];
      const res = await downloadDocument(context, link, doc, outputDir);
      // v2.4.3：把申请号与文书名一并写进下载记录，便于按申请号归档（母案/分案分目录）
      if (res && typeof res === 'object') {
        res.appNo = doc.appNo || '';
        res.docName = doc.name || '';
      }
      recordResult(doc, res && typeof res === 'object' ? res : { success: false, error: 'download failed' });
      downloaded++;
      // 反爬：文档之间间隔 1.5 秒
      if (downloaded < docsToDownload.length) await sleep(1500);
    }


    report.success = true;
    writeReport(outputDir, report);


    // 清理截图和HTML文件（只保留PDF和报告）
    try {
      const allFiles = fs.readdirSync(outputDir);
      for (const f of allFiles) {
        if (f.endsWith('.png') || f.endsWith('.html')) {
          fs.unlinkSync(path.join(outputDir, f));
        }
      }
      log('Cleaned up temporary screenshots and HTML files.');
    } catch (e) {
      log(`Warning: cleanup failed: ${e.message}`);
    }


  } catch (e) {
    log('Script error:', e.message);
    report.errors.push(e.message);
    report.success = false;
    try {
      await savePage(page, '99_error', outputDir);
    } catch (err) {}
    writeReport(outputDir, report);
  }


  await browser.close();
  return report;
}


function countryMap(code) {
  const map = {
    'JP': '日本(JP)',
    'US': 'アメリカ(US)',
    'EP': 'EPO(EP)',
    'WO': 'WIPO(WO)',
    'CN': '中国(CN)',
    'KR': '韓国(KR)',
    'AU': 'オーストラリア(AU)',
    'CA': 'カナダ(CA)',
    'IN': 'インド(IN)',
    'NZ': 'ニュージーランド(NZ)',
    'TW': '台湾(TW)',
    'IL': 'イスラエル(IL)'
  };
  return map[code.toUpperCase()] || code;
}


// CLI entry
async function main() {
  const args = process.argv.slice(2);
  const options = {
    country: '',
    number: '',
    outputDir: './jplatpat_output',
    families: '',
    kind: '',
    maxDocs: 50,
    timeout: 60000,
    maxRetries: 3,
    dryRun: false,
    headless: true,
    includeFinal: false,
    onlyOffice: false,
    excludeApps: '',
    profileDir: '',
    include: ''
  };


  for (let i = 0; i < args.length; i++) {
    switch (args[i]) {
      case '--country': options.country = args[++i]; break;
      case '--number': options.number = args[++i]; break;
      case '--output': options.outputDir = args[++i]; break;
      case '--families': options.families = args[++i]; break;
      case '--kind': options.kind = args[++i]; break;
      case '--max-docs': options.maxDocs = parseInt(args[++i], 10); break;
      case '--timeout': options.timeout = parseInt(args[++i], 10); break;
      case '--max-retries': options.maxRetries = parseInt(args[++i], 10); break;
      case '--dry-run': options.dryRun = true; break;
      case '--include-final': options.includeFinal = true; break;
      case '--only-office': options.onlyOffice = true; break;
      case '--exclude-apps': options.excludeApps = args[++i] || ''; break;
      case '--mode': options.mode = args[++i]; break;
      case '--headless': options.headless = args[++i] !== 'false'; break;
      case '--profile-dir': options.profileDir = args[++i]; break;
      case '--include': options.include = args[++i]; break;
    }
  }

  // --include：以正则强制下载被 skipPatterns 排除的书类（面接記録／応対記録／
  // PTO-892「List of references cited by examiner」／CN 的 First notice of
  // examination opinion 等）。只覆盖 skip 规则，不覆盖「最終処分」判定。
  if (options.include) {
    includeRegexes = options.include.split(',').map(s => s.trim()).filter(Boolean)
      .map(s => { try { return new RegExp(s, 'i'); } catch (e) { return null; } })
      .filter(Boolean);
  }


  if (!options.country || !options.number) {
    console.log('Usage: node download_opd_docs.js --country <JP|US|EP|...> --number <number> --output <dir> [--families JP,US,EP] [--max-docs N] [--timeout MS] [--max-retries N] [--dry-run] [--headless true|false] [--profile-dir <dir>] [--include-final] [--include <regex,regex>] [--exclude-apps JP2022196778A,JP2022196779A]');
    process.exit(1);
  }


  const supported = ['JP', 'US', 'EP', 'WO', 'CN', 'KR', 'AU', 'CA', 'IN', 'NZ', 'TW', 'IL'];
  if (!supported.includes(options.country.toUpperCase())) {
    console.error(`Unsupported country: ${options.country}. J-PlatPat OPD supports: ${supported.join(', ')}`);
    console.error('Note: Germany (DE) is NOT supported by J-PlatPat OPD.');
    process.exit(1);
  }


  await run(options);
  // v2.1.1：结果文件已全部落盘后强制退出，避免浏览器 close 挂起导致进程不退出（需外部 kill）
  process.exit(0);
}


main().catch(e => {
  console.error('Fatal error:', e);
  process.exit(1);
});


