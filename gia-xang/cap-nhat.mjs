// Thêm kỳ giá mới vào gia-xang.json khi Petrolimex điều chỉnh giá.
// Thời điểm hiệu lực lấy từ tiêu đề thông cáo báo chí, giá lấy từ bảng giá
// trên trang chủ (trang này nạp giá bằng JavaScript nên phải mở bằng Chrome).
// Chạy: node gia-xang/cap-nhat.mjs   (CHROME=<đường dẫn> nếu không phải google-chrome)
import { readFile, writeFile } from 'node:fs/promises';
import { execFileSync } from 'node:child_process';

const FILE = new URL('./gia-xang.json', import.meta.url);
const SITE = 'https://www.petrolimex.com.vn';
const UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140 Safari/537.36';
const NAMES = { ron95v: /^Xăng.*RON\s*95-V$/, ron95iii: /^Xăng.*RON\s*95-III$/, ron92: /^Xăng.*RON\s*92-II$/ };
// Chờ sau giờ hiệu lực để trang chủ kịp đổi bảng giá.
const SETTLE_MS = 30 * 60 * 1000;

/** Thời điểm hiệu lực của lần điều chỉnh mới nhất trong danh sách thông cáo. */
async function latestAdjustment() {
  const res = await fetch(`${SITE}/ndi/thong-cao-bao-chi.html`, { headers: { 'user-agent': UA } });
  if (!res.ok) throw new Error(`Danh sách thông cáo: HTTP ${res.status}`);
  const html = await res.text();
  const re = /dieu-chinh-gia-xang-dau-tu-(\d{2})-gio-(\d{2})-phut-ngay-(\d{2})-(\d{2})-(\d{4})\.html/g;
  let latest = null;
  for (const [, hh, mm, d, m, y] of html.matchAll(re)) {
    const iso = `${y}-${m}-${d}T${hh}:${mm}:00+07:00`;
    if (!latest || Date.parse(iso) > Date.parse(latest)) latest = iso;
  }
  return latest;
}

/** Bảng giá đang niêm yết: { loại: [vùng 1, vùng 2] }. */
function currentPrices() {
  const chrome = process.env.CHROME || 'google-chrome';
  const html = execFileSync(chrome, [
    '--headless=new', '--no-sandbox', '--disable-gpu', `--user-agent=${UA}`,
    '--virtual-time-budget=20000', '--dump-dom', `${SITE}/`,
  ], { stdio: ['ignore', 'pipe', 'ignore'], encoding: 'utf8', maxBuffer: 1 << 26, timeout: 120000 });
  const lines = html
    .replace(/<(script|style)[\s\S]*?<\/\1>/g, '')
    .replace(/<[^>]+>/g, '\n')
    .split('\n')
    .map((l) => l.trim())
    .filter(Boolean);
  const num = (s) => (/^\d{1,2}\.\d{3}$/.test(s ?? '') ? Number(s.replace('.', '')) : null);
  const prices = {};
  const names = {};
  for (const [key, re] of Object.entries(NAMES)) {
    const i = lines.findIndex((l) => re.test(l));
    const v1 = num(lines[i + 1]);
    const v2 = num(lines[i + 2]);
    if (i < 0 || !v1 || !v2) throw new Error(`Không đọc được giá ${key} trên trang chủ`);
    if (v1 < 10000 || v1 > 60000 || v2 < v1) throw new Error(`Giá ${key} bất thường: ${v1} / ${v2}`);
    prices[key] = [v1, v2];
    names[key] = lines[i];
  }
  return { prices, names };
}

const table = JSON.parse(await readFile(FILE, 'utf8'));
const last = table.periods[0];

// KIEM_TRA=1: chỉ đọc bảng giá đang niêm yết và so với kỳ gần nhất, không ghi gì.
if (process.env.KIEM_TRA) {
  const { prices } = currentPrices();
  console.log(`Đang niêm yết: ${JSON.stringify(prices)}`);
  console.log(`Kỳ ${last.from}:  ${JSON.stringify(last.prices)}`);
  process.exit(0);
}
const latest = await latestAdjustment();
const now = Date.now();

if (!latest || Date.parse(latest) <= Date.parse(last.from)) {
  console.log(`Chưa có lần điều chỉnh mới (kỳ gần nhất ${last.from}).`);
} else if (now < Date.parse(latest) + SETTLE_MS) {
  console.log(`Lần điều chỉnh ${latest} chưa đến giờ hiệu lực, để lần chạy sau.`);
} else {
  const { prices, names } = currentPrices();
  table.periods.unshift({ from: latest, prices });
  for (const [key, name] of Object.entries(names)) table.grades[key] = name;
  const body = table.periods.map((p) => `    ${JSON.stringify(p).replace(/,"/g, ', "').replace(/":/g, '": ')}`).join(',\n');
  const head = JSON.stringify({ source: table.source, grades: table.grades }, null, 2).replace(/\n}$/, '');
  await writeFile(FILE, `${head},\n  "periods": [\n${body}\n  ]\n}\n`);
  console.log(`Thêm kỳ ${latest}: ${JSON.stringify(prices)}`);
}
