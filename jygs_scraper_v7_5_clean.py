# -*- coding: utf-8 -*-
"""
韭菜共社 - 行动派 数据爬虫 v6
目标网址: https://www.jiucaigongshe.com/action

v7.5: 精简日志输出，仅显示代码/名称/连板数/关键词，并统计正文获取情况

流程:
  1. 打开页面
  2. 检测登录弹窗 -> 点"账号登录" -> 填手机号+密码 -> 登录
  3. 选日期
  4. 点"全部异动解析"展开所有板块
  5. 逐板块点击展开 -> 爬取标的

CSV 字段（12列，detail放最后）:
  date, name, code, price, counts, gain, time,
  keyword, analysis, block, reason, detail

字段说明:
  keyword  -> 爬取 detail 原文第1行（关键词简字）
  analysis -> 爬取 detail 第2行起，每条序号前插 #$，组成一段文本
              格式: "#$1、...#$2、..."
  detail   -> 合并大文本（dat [TIP] 的内容），格式:
              【异动日期】date#$【涨停时间】time#$【行业板块】block
              #$【题材事件】reason#$【异动解析】analysis
              （每个标题右括号后接对应字段，每段前加 #$）

dat 文件（GBK 编码，中文直接写入）:
  [MARK]    -> code8位=7
  [TIPCOLOR]-> code8位=62580
  [TIPWORD] -> code8位=  keyword（仅关键词，前两个空格）
  [TIP]     -> code8位=detail（合并大文本，同 CSV detail 字段）
  [TIME]    -> code8位=time（涨停时间）
"""
import time

import asyncio
import csv
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

from config import LOGIN_PHONE, LOGIN_PASS, COOKIE_FILE

OUTPUT_DIR  = str(Path(__file__).parent / "output")
URL         = "https://www.jiucaigongshe.com/action"


# ─────────────────────────────────────────────
# 工具函数
# ─────────────────────────────────────────────

def timed_input(prompt: str, timeout: float, default: str = "") -> str:
    """
    Windows 控制台安全的超时输入。
    使用 msvcrt 轮询键盘，避免后台 input 线程残留，
    从而修复“按 Enter 退出时又跳回旧输入提示”的问题。
    非 Windows 环境下回退为普通 input。
    """
    try:
        import msvcrt  # Windows only
    except ImportError:
        try:
            return input(prompt)
        except (EOFError, KeyboardInterrupt):
            return default

    sys.stdout.write(prompt)
    sys.stdout.flush()

    buf = []
    start = time.time()
    while True:
        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\r", "\n"):
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "".join(buf).strip()
            if ch == "\x03":
                raise KeyboardInterrupt
            if ch == "\x08":
                if buf:
                    buf.pop()
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
                continue
            if ch in ("\x00", "\xe0"):
                try:
                    if msvcrt.kbhit():
                        msvcrt.getwch()
                except Exception:
                    pass
                continue
            buf.append(ch)
            sys.stdout.write(ch)
            sys.stdout.flush()
        if time.time() - start >= timeout:
            sys.stdout.write("\n")
            sys.stdout.flush()
            return default
        time.sleep(0.05)

def extract_code_info(raw_text: str):
    """提取6位代码和市场前缀，返回 (code6, prefix)"""
    raw = raw_text.strip()
    m = re.match(r'^([a-zA-Z]{2})\s*(\d{6})$', raw)
    if m:
        return m.group(2), m.group(1).lower()
    digits = re.sub(r'[^0-9]', '', raw)
    if len(digits) >= 6:
        code6 = digits[-6:]
        return code6, infer_market(code6)
    return "", "sz"


def infer_market(code6: str) -> str:
    c = code6.zfill(6)
    if c[0] == '6':
        return 'sh'
    elif c[0] in ('8', '9'):
        return 'bj'
    return 'sz'


def build_dat_key(code6: str) -> str:
    """6位代码 -> dat 8位键"""
    c = code6.strip().zfill(6)
    if c[0] == '6':
        return '01' + c
    elif c[0] in ('8', '9'):
        return '02' + c
    return '00' + c


def parse_date_to_std(date_str: str) -> str:
    date_str = date_str.strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%Y年%m月%d日"):
        try:
            return datetime.strptime(date_str, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return datetime.now().strftime("%Y-%m-%d")


def normalize_time(t: str) -> str:
    """补零: '9:25:00' -> '09:25:00'；空则 '--'"""
    t = (t or "").strip()
    if not t:
        return "--"
    m = re.match(r'^(\d):(\d{2}:\d{2})$', t)
    if m:
        return f"0{m.group(1)}:{m.group(2)}"
    return t


def to_gbk_safe(text: str) -> str:
    """
    返回原始中文文本（不转义）。
    dat 文件用 GBK 编码写入，中文字符直接保留。
    极少数 GBK 不支持的字符用 '?' 替代（errors='replace'）。
    """
    return text


def insert_list_markers(text: str) -> str:
    """
    对含序号列表的文本，在每个序号数字前插入 #$。
    识别规则：以"数字+、"或"数字+."或"数字+）"开头的行/段落。

    例:
      "题材：1、内容A\n2、内容B"
      -> "题材：#$1、内容A#$2、内容B"

      "1、内容A\n2、内容B"
      -> "#$1、内容A#$2、内容B"
    """
    if not text:
        return text
    # 先统一换行
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    result = []
    list_pattern = re.compile(r'^(\d+)[、\.。）\)]\s*')
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if list_pattern.match(line):
            result.append("#$" + line)
        else:
            # 非序号行：直接追加（如果已有内容则用 #$ 分隔）
            if result:
                result.append("#$" + line)
            else:
                result.append(line)
    return "".join(result)


def clean_newlines(text: str) -> str:
    """
    清理文本中不该出现的换行符。
    规则：
      1. 将所有 \\r\\n / \\r 统一为 \\n
      2. 将 \\n 替换为 #$（通达信分段标记），不留裸换行
      3. 消除连续重复的 #$
      4. 首尾去空白
    这样 dat [TIP] 字段里就不会有裸换行，#$ 之间也不会混入 \\n。
    """
    if not text:
        return text
    # 统一换行符
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # 在已有 #$ 的地方，先把 \n#$ 变成 #$ 避免双重分隔
    text = re.sub(r"\n#\$", "#$", text)
    # 剩余裸换行 -> #$
    text = text.replace("\n", "#$")
    # 去掉连续的 #$#$ -> #$
    text = re.sub(r"(#\$)+", "#$", text)
    return text.strip()


def parse_detail(raw_lines: list) -> tuple:
    """
    拆分爬取到的 pre.expound 文本，输出:
      keyword  -> 第1行（关键词简字）
      analysis -> 第2行起，每条序号段前插 #$，整体一段文本
                  格式: "#$1、内容#$2、内容..."

    页面实际情况:
      pre.expound 可能是【单个元素，内容含换行】，也可能是【多个元素】。
      本函数统一处理：先将所有 raw_lines 合并，再按换行分割成行列表。

    示例（单元素含换行）:
      raw_lines = ["拟购买苏龙热电+电视剧+VR\\n1、2026年3月8日公告...\\n2、公司主营业务..."]
      -> lines = ["拟购买苏龙热电+电视剧+VR", "1、2026年3月8日公告...", "2、公司主营业务..."]
      keyword  = "拟购买苏龙热电+电视剧+VR"
      analysis = "#$1、2026年3月8日公告...#$2、公司主营业务..."

    示例（多个元素）:
      raw_lines = ["拟购买苏龙热电+电视剧+VR", "1、...", "2、..."]
      -> 同上
    """
    if not raw_lines:
        return "", ""

    # 合并所有段落为一整块文本，再按换行拆分
    full_text = "\n".join(raw_lines)
    lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]

    if not lines:
        return "", ""

    keyword = lines[0]

    # 第2行起按序号段合并：遇到以数字+顿号/点/、开头的行，视为新段
    # 将所有后续行直接拼成 "#$行1#$行2..." 格式
    body_lines = lines[1:]
    analysis = "".join(f"#${ln}" for ln in body_lines)

    # 清理 keyword / analysis 里残留的换行
    keyword = clean_newlines(keyword)
    analysis = clean_newlines(analysis)
    return keyword, analysis


def split_detail(text: str) -> tuple:
    """兼容旧调用：将单个 detail 大字符串拆成 keyword / analysis。"""
    if not text:
        return "", ""
    return parse_detail([text])


def _iter_scalar_strings(obj, prefix=""):
    """递归遍历 dict/list 中的标量字符串，返回 (path, value)。"""
    items = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{prefix}.{k}" if prefix else str(k)
            items.extend(_iter_scalar_strings(v, p))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            p = f"{prefix}[{i}]"
            items.extend(_iter_scalar_strings(v, p))
    else:
        if isinstance(obj, (str, int, float)):
            s = str(obj).strip()
            if s:
                items.append((prefix, s))
    return items


def guess_stock_content(stock: dict) -> str:
    """从 stock 任意字段中自动猜测正文详情文本。"""
    if not isinstance(stock, dict):
        return ""

    preferred = [
        'content', 'detail', 'analysis', 'reason', 'desc', 'description',
        'stockReason', 'parseContent', 'explain', 'comment', 'memo', 'text'
    ]
    ignore = {
        'stockname', 'name', 'stockcode', 'code', 'ticker', 'symbol',
        'currentprice', 'price', 'close', 'open', 'high', 'low', 'volume',
        'changepencent', 'changepercent', 'gain', '涨跌幅', '涨幅',
        'firstlimituptime', 'time', 'date', 'fieldname', 'eventname'
    }

    flat = _iter_scalar_strings(stock)

    for path, val in flat:
        key = path.split('.')[-1].lower()
        if key in [p.lower() for p in preferred] and len(val) >= 8:
            return val

    scored = []
    for path, val in flat:
        key = path.split('.')[-1].lower()
        if key in ignore:
            continue
        score = 0
        if '\n' in val or '\r' in val:
            score += 3
        if '1、' in val or '1.' in val or '1）' in val or '题材' in val or '异动' in val:
            score += 4
        if len(val) >= 20:
            score += min(len(val) // 40, 4)
        if re.search(r'\d{1,2}:\d{2}:\d{2}', val):
            score -= 2
        if re.fullmatch(r'[+\-]?\d+(?:\.\d+)?%?', val):
            score -= 3
        if score > 0:
            scored.append((score, len(val), path, val))

    if scored:
        scored.sort(key=lambda x: (-x[0], -x[1]))
        return scored[0][3]
    return ""


def pick_scalar_by_keys(stock: dict, key_words, value_pattern=None) -> str:
    """在任意层级字段里按字段名关键字抓一个标量值。"""
    flat = _iter_scalar_strings(stock)
    best = ""
    best_score = -1
    for path, val in flat:
        key = path.split('.')[-1].lower()
        score = sum(1 for kw in key_words if kw in key)
        if score <= 0:
            continue
        if value_pattern and not re.search(value_pattern, val):
            continue
        if score > best_score:
            best = val
            best_score = score
    return best


async def enrich_records_from_dom(page, records: list) -> list:
    """当 __NUXT__ 只有名称/代码时，从已展开的 DOM 中补全正文、时间、涨幅、连板等。"""
    if not records:
        return records

    need = [r for r in records if not (r.keyword or r.analysis or r.price or r.gain or r.counts)]
    if not need:
        return records

    print(f"  [DOM补全] 有 {len(need)} 条记录缺少正文/行情，尝试从页面 DOM 补全...")
    try:
        clicked = await page.evaluate("""
        () => {
            let n = 0;
            for (const el of document.querySelectorAll('body *')) {
                const t = (el.innerText || el.textContent || '').trim();
                if (t === '展开板块') {
                    const r = el.getBoundingClientRect();
                    if (r.width > 0 && r.height > 0) {
                        try { el.click(); n++; } catch(e) {}
                    }
                }
            }
            return n;
        }
        """)
        if clicked:
            print(f"  [DOM补全] 已额外点击 {clicked} 个“展开板块”按钮")
            await page.wait_for_timeout(1200)
    except Exception:
        pass

    js_find = r"""
    (args) => {
        const name = args.name || '';
        const code6 = args.code6 || '';
        const visible = (el) => {
            if (!el) return false;
            const r = el.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        };
        const textOf = (el) => ((el.innerText || el.textContent || '').replace(/ /g, ' ').trim());
        const all = Array.from(document.querySelectorAll('body *')).filter(visible);
        let best = null, bestScore = -1, bestLen = 1e9;
        for (const el of all) {
            const txt = textOf(el);
            if (!txt || txt.length < 2 || txt.length > 6000) continue;
            const hasName = name && txt.includes(name);
            const hasCode = code6 && txt.includes(code6);
            if (!hasName && !hasCode) continue;
            let score = 0;
            if (hasName) score += 3;
            if (hasCode) score += 3;
            if (el.querySelector && el.querySelector('pre')) score += 4;
            if (/\d{1,2}:\d{2}:\d{2}/.test(txt)) score += 1;
            if (/\d+天\d+板|\d+板/.test(txt)) score += 1;
            if (/1、|题材|异动解析/.test(txt)) score += 2;
            if (score > bestScore || (score === bestScore && txt.length < bestLen)) {
                best = el; bestScore = score; bestLen = txt.length;
            }
        }
        if (!best) return null;
        let root = best;
        for (let i = 0; i < 8 && root.parentElement; i++) {
            const p = root.parentElement;
            const txt = textOf(p);
            if (!txt || txt.length > 8000) break;
            const hasName = name && txt.includes(name);
            const hasCode = code6 && txt.includes(code6);
            const hasPre = p.querySelector && p.querySelector('pre');
            if (hasPre || (hasName && hasCode && txt.length < 4000)) {
                root = p;
            } else {
                break;
            }
        }
        const rootText = textOf(root);
        const preTexts = root.querySelectorAll ? Array.from(root.querySelectorAll('pre')).map(el => textOf(el)).filter(Boolean) : [];
        const timeMatch = rootText.match(/(?:^|\s)(\d{1,2}:\d{2}:\d{2})(?:\s|$)/);
        const gainMatch = rootText.match(/[+\-]?\d+(?:\.\d+)?%/);
        const countMatch = rootText.match(/\d+天\d+板|\d+板/);
        return {
            text: rootText.slice(0, 2500),
            preTexts,
            time: timeMatch ? timeMatch[1] : '',
            gain: gainMatch ? gainMatch[0] : '',
            counts: countMatch ? countMatch[0] : ''
        };
    }
    """

    filled = 0
    for rec in need:
        try:
            found = await page.evaluate(js_find, {"name": rec.name, "code6": rec.code6})
        except Exception:
            found = None
        if not found:
            continue
        pre_texts = found.get('preTexts') or []
        if pre_texts and not (rec.keyword or rec.analysis):
            rec.keyword, rec.analysis = parse_detail(pre_texts)
        elif found.get('text') and not (rec.keyword or rec.analysis):
            txt = found.get('text', '')
            if '1、' in txt or '异动解析' in txt or '题材' in txt:
                rec.keyword, rec.analysis = parse_detail([txt])
        if not rec.time_raw and found.get('time'):
            rec.time_raw = found.get('time', '')
        if not rec.gain and found.get('gain'):
            rec.gain = found.get('gain', '')
        if not rec.counts and found.get('counts'):
            rec.counts = found.get('counts', '')
        if rec.keyword or rec.analysis or rec.gain or rec.counts or rec.time_raw:
            filled += 1
    print(f"  [DOM补全] 已补全 {filled} 条")
    return records


def build_detail(date: str, time_str: str, block: str,
                 reason: str, analysis: str) -> str:
    """
    生成 detail 合并大文本（同时用于 CSV detail 列和 dat [TIP]）。

    格式:
      【异动日期】2026-03-13#$【涨停时间】09:25:00#$【行业板块】公告
      #$【题材事件】题材：#$1、...#$2、...#$【异动解析】#$1、...#$2、...

    规则:
      - reason 若含序号列表（1、2、...），自动在序号前插 #$
      - analysis 已是 "#$1、...#$2、..." 格式，直接拼在 【异动解析】 后
      - 最终对整体做一次 clean_newlines，消除任何残留的裸换行
    """
    # reason 处理：若含序号列表则插入 #$ 标记
    reason_text = insert_list_markers(reason) if reason else ""

    parts = [
        f"【异动日期】{date}",
        f"#$【涨停时间】{time_str}",
        f"#$【行业板块】{block}",
        f"#$【题材事件】{reason_text}",
        f"#$【异动解析】",
    ]
    text = "".join(parts)
    if analysis:
        text += analysis   # analysis 已是 "#$1、...#$2、..." 格式
    # 兜底清理所有裸换行
    return clean_newlines(text)


# ─────────────────────────────────────────────
# 数据结构
# ─────────────────────────────────────────────

class StockRecord:
    def __init__(self):
        self.date = ""       # YYYY-MM-DD
        self.name = ""       # 股票简称
        self.code6 = ""      # 6位数字代码
        self.market = ""     # sz / sh / bj
        self.price = ""      # 最新价
        self.counts = ""     # 连板，如 "5天5板"
        self.gain = ""       # 涨跌幅
        self.time_raw = ""   # 涨停时间原始值
        self.keyword = ""    # detail 第1行（关键词）
        self.analysis = ""   # detail 第2行起，#$ 分隔序号段
        self.block = ""      # 板块名称
        self.reason = ""     # 题材事件

    @property
    def code_with_market(self) -> str:
        return f"{self.market}{self.code6}"

    @property
    def dat_key(self) -> str:
        return build_dat_key(self.code6)

    @property
    def time_display(self) -> str:
        return normalize_time(self.time_raw)

    @property
    def detail(self) -> str:
        """合并大文本：dat [TIP] 和 CSV detail 列共用"""
        return build_detail(
            self.date, self.time_display,
            self.block, self.reason,
            self.analysis
        )

    def to_csv_row(self) -> dict:
        """
        CSV 12列，detail 放最后:
        date, name, code, price, counts, gain, time,
        keyword, analysis, block, reason, detail
        """
        return {
            "date":     self.date,
            "name":     self.name,
            "code":     self.code_with_market,
            "price":    str(self.price),
            "counts":   str(self.counts),
            "gain":     str(self.gain),
            "time":     self.time_display,
            "keyword":  self.keyword,
            "analysis": self.analysis,
            "block":    self.block,
            "reason":   self.reason,
            "detail":   self.detail,
        }


# ─────────────────────────────────────────────
# 浏览器：登录
# ─────────────────────────────────────────────

# ─────────────────────────────────────────────
# 浏览器：登录
# ─────────────────────────────────────────────

async def _click_login_entry(page) -> bool:
    """
    点击页面右上角的"登录注册"入口，触发登录弹窗弹出。
    使用 JS 扫描顶部区域，找到后立即点击。
    返回 True=点击成功，False=未找到。
    """
    result = await page.evaluate("""
    () => {
        // 扫描顶部 200px 内包含登录文字的叶节点元素
        const loginTexts = ['登录注册', '登录/注册', '登录 / 注册', '登录'];
        const candidates = document.querySelectorAll('a, button, span, div');
        for (const el of candidates) {
            if (el.children.length > 0) continue;  // 只看叶节点
            const t = (el.textContent || '').trim();
            const matched = loginTexts.some(kw => t === kw || t.includes(kw));
            if (!matched) continue;
            const rect = el.getBoundingClientRect();
            if (rect.width > 0 && rect.height > 0 && rect.top < 200) {
                el.click();
                return t;
            }
        }
        return null;
    }
    """)
    if result:
        print(f"  [登录] 已点击登录入口: \"{result}\"")
        return True
    print("  [登录] 未在顶部找到登录入口，尝试备用选择器...")
    # 备用：Playwright 选择器
    for sel in ["button:has-text('登录')", "a:has-text('登录')", ".login-btn"]:
        try:
            el = await page.query_selector(sel)
            if el:
                vis = await page.evaluate(
                    "(el) => el.offsetWidth > 0 && el.offsetHeight > 0", el)
                if vis:
                    await el.click()
                    print(f"  [登录] 点击备用入口 [{sel}]")
                    return True
        except Exception:
            pass
    return False


async def switch_to_password_tab(page) -> bool:
    """
    轮询等待登录弹窗弹出（最多 2 秒），弹出后立即切换到账号密码登录 tab。
    返回 True=成功, False=弹窗未出现。
    """
    # ── 等弹窗出现，最多 2 秒 ─────────────────────────────────────────
    for i in range(20):  # 20次 × 100ms = 2秒
        dialog_visible = await page.evaluate("""
        () => {
            const d = document.querySelector('div.el-dialog');
            if (!d) return false;
            const r = d.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        }
        """)
        if dialog_visible:
            print(f"  [登录] 弹窗已弹出（约 {i*100}ms）")
            break
        await page.wait_for_timeout(100)
    else:
        print("  [登录] 警告：弹窗未在 2 秒内弹出")
        return False

    # ── 立即切换到账号密码登录 tab ───────────────────────────────────
    clicked = await page.evaluate("""
    () => {
        const byId = document.getElementById('tab-accounts');
        if (byId) { byId.click(); return 'tab-accounts'; }
        const tabs = document.querySelectorAll('.el-tabs__item');
        for (const t of tabs) {
            const txt = (t.textContent || '').trim();
            if (txt.includes('账号') || txt.includes('密码')) {
                t.click();
                return txt;
            }
        }
        return null;
    }
    """)
    if clicked:
        print(f"  [登录] 已切换到密码登录 tab（{clicked}）")
        return True
    print("  [登录] 警告：未找到密码登录 tab")
    return False


async def _wait_pane_ready(page) -> bool:
    """
    等待 pane-accounts 激活（display != none 且有 input），最多 1.5 秒。
    返回 True=就绪，False=超时。
    """
    for i in range(15):  # 15次 × 100ms = 1.5秒
        ready = await page.evaluate("""
        () => {
            const pane = document.getElementById('pane-accounts');
            if (!pane) return false;
            if (window.getComputedStyle(pane).display === 'none') return false;
            return pane.querySelectorAll('input').length > 0;
        }
        """)
        if ready:
            print(f"  [登录] pane-accounts 就绪（约 {i*100}ms）")
            return True
        await page.wait_for_timeout(100)
    print("  [登录] 警告：pane-accounts 未在 1.5 秒内就绪，强制继续")
    return False


async def do_login(page, phone_input=None, pass_input=None):
    """
    填写账号密码并提交登录。
    调用前弹窗已可见且已切换到密码登录 tab。

    参数:
        phone_input: 用户手动输入的手机号（None 则用默认值）
        pass_input:  用户手动输入的密码（None 则用默认值）
    """
    t0 = time.time()
    phone_to_use = phone_input or LOGIN_PHONE
    pass_to_use  = pass_input  or LOGIN_PASS

    # ── Step 1: 等待 pane-accounts 激活 ─────────────────────────────
    await _wait_pane_ready(page)

    # ── Step 2: JS 一次性填入手机号和密码 ───────────────────────────
    fill_result = await page.evaluate("""
    (args) => {
        const phone = args[0], pwd = args[1];
        const pane = document.getElementById('pane-accounts');
        if (!pane) return {phone: false, pwd: false};

        function fill(inp, val) {
            const setter = Object.getOwnPropertyDescriptor(
                window.HTMLInputElement.prototype, 'value').set;
            setter.call(inp, val);
            inp.dispatchEvent(new Event('input',  {bubbles: true}));
            inp.dispatchEvent(new Event('change', {bubbles: true}));
        }

        let phoneFilled = false, pwdFilled = false;
        for (const inp of pane.querySelectorAll('input')) {
            const type = inp.type || '', name = inp.name || '', ph = inp.placeholder || '';
            if (!phoneFilled && (type==='tel' || name==='phone' || ph.includes('手机'))) {
                fill(inp, phone); phoneFilled = true;
            } else if (!pwdFilled && (type==='password' || name==='password' || ph.includes('密码'))) {
                fill(inp, pwd); pwdFilled = true;
            }
        }
        return {phone: phoneFilled, pwd: pwdFilled};
    }
    """, [phone_to_use, pass_to_use])

    src = '用户输入' if (phone_input or pass_input) else '默认值'
    print(f"  [登录] 手机号: {'已填写' if fill_result.get('phone') else '未找到'} | "
          f"密码: {'已填写' if fill_result.get('pwd') else '未找到'} ({src})")

    # ── Step 3: 点击登录按钮 ─────────────────────────────────────────
    btn_result = await page.evaluate("""
    () => {
        const pane = document.getElementById('pane-accounts');
        if (!pane) return 'no-pane';
        for (const btn of pane.querySelectorAll('button')) {
            const cls = btn.className || '';
            if (cls.includes('el-button--primary') && !cls.includes('el-button2')) {
                btn.click(); return 'primary-btn';
            }
        }
        const btns = pane.querySelectorAll('button');
        if (btns.length > 0) { btns[btns.length-1].click(); return 'last-btn'; }
        return 'no-btn';
    }
    """)
    print(f"  [登录] 点击登录按钮: {btn_result}")
    if btn_result in ('no-btn', 'no-pane'):
        await page.keyboard.press("Enter")

    # ── Step 4: 等待登录完成（弹窗消失 或 页面导航）──────────────────
    # 登录成功后网站可能直接刷新页面（navigation），此时 evaluate 会抛
    # "Execution context was destroyed" 异常，需捕获并等页面重新加载。
    login_done = False
    for i in range(50):
        try:
            gone = await page.evaluate("""
            () => {
                const d = document.querySelector('div.el-dialog');
                if (!d) return true;
                const r = d.getBoundingClientRect();
                return r.width === 0 || r.height === 0;
            }
            """)
            if gone:
                print(f"  [登录] 弹窗消失，登录成功（等待 {i*100}ms）")
                login_done = True
                break
        except Exception as e:
            err_msg = str(e)
            if "destroyed" in err_msg or "navigation" in err_msg or "context" in err_msg.lower():
                print(f"  [登录] 检测到页面导航/刷新，视为登录成功")
                login_done = True
                # 等待页面重新加载稳定（最多 5 秒）
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=5000)
                    await page.wait_for_timeout(800)
                    print("  [登录] 页面已重新加载完成")
                except Exception:
                    await page.wait_for_timeout(2000)
                break
            # 其他异常继续等待
        await page.wait_for_timeout(100)

    if not login_done:
        print("  [登录] 5 秒内未确认完成，等待页面稳定后继续...")
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            await page.wait_for_timeout(2000)

    print(f"  [计时] 登录总耗时: {(time.time()-t0)*1000:.0f}ms")


async def _is_logged_in(page) -> bool:
    """
    判断当前页面是否已登录。

    逻辑：
      - 页面有"登录注册"入口按钮 → 未登录（最可靠的判断）
      - 登录弹窗可见 → 未登录
      - 两者都找不到 → 按已登录处理
      - evaluate 抛出导航/上下文销毁异常 → 等页面稳定后重试一次

    注意：不做正向检测，未登录时数据区域也可能存在，会误判。
    """
    js_check = """
    () => {
        const loginTexts = ['登录注册', '登录/注册', '登录 / 注册', '登录'];
        for (const text of loginTexts) {
            const all = document.querySelectorAll('a, button, span, div');
            for (const el of all) {
                if (el.children.length > 0) continue;
                const t = (el.textContent || '').trim();
                if (t === text || t.includes(text)) {
                    const rect = el.getBoundingClientRect();
                    if (rect.width > 0 && rect.height > 0 && rect.top < 200) {
                        return {loggedIn: false, reason: `found "${t}" at top bar`};
                    }
                }
            }
        }
        const dialog = document.querySelector('div.el-dialog');
        if (dialog) {
            const r = dialog.getBoundingClientRect();
            if (r.width > 0 && r.height > 0) {
                return {loggedIn: false, reason: 'dialog visible'};
            }
        }
        return {loggedIn: true, reason: 'no login entry found'};
    }
    """

    for attempt in range(2):
        try:
            result = await page.evaluate(js_check)
            if result:
                status = '已登录' if result.get('loggedIn') else '未登录'
                print(f"  [登录检测] {result.get('reason', '')} → {status}")
                return result.get('loggedIn', False)
            return False
        except Exception as e:
            err = str(e)
            if "destroyed" in err or "navigation" in err or "context" in err.lower():
                if attempt == 0:
                    print("  [登录检测] 页面正在导航，等待稳定后重试...")
                    try:
                        await page.wait_for_load_state("domcontentloaded", timeout=5000)
                        await page.wait_for_timeout(500)
                    except Exception:
                        await page.wait_for_timeout(2000)
                    continue
            print(f"  [登录检测] evaluate 异常，默认按已登录处理: {e}")
            return True  # 异常时保守处理，不重复触发登录

    return True  # 两次都失败，保守处理


async def check_and_login(page):
    """
    完整登录流程：

      1. 检测右上角是否有"登录注册"文字 → 有则未登录，继续
      2. 点击登录入口，触发弹窗弹出
      3. 弹窗出现后立即切换到"账号密码登录" tab
      4. pane 激活后，提示用户 3 秒内输入账号密码（默认值兜底）
      5. 立即执行填写+登录
      6. 等待弹窗消失确认登录成功

    返回: (phone_input, pass_input) 用户输入的账号密码（可能为None）
    """
    # ── Step 1: 检测是否需要登录 ────────────────────────────────────
    if await _is_logged_in(page):
        print("  [登录检测] 已处于登录状态，无需登录")
        return None, None
    print("  [登录检测] 检测到未登录，准备登录...")

    # ── Step 2: 点击登录入口 ────────────────────────────────────────
    print("  [登录检测] 尝试点击登录入口...")
    clicked = await _click_login_entry(page)
    if not clicked:
        print("  [登录检测] 警告：未找到登录入口，尝试继续...")

    # ── Step 3: 等弹窗出现并立即切换到密码登录 tab ──────────────────
    await switch_to_password_tab(page)

    # ── Step 4: 等 pane 激活后提示用户输入账号密码 ──────────────────
    # 先等 pane 就绪，再显示输入提示，体验更好
    await _wait_pane_ready(page)

    print()
    print("=" * 60)
    print("  请输入登录账号密码（留空则使用默认值，3 秒后自动继续）")
    print(f"  默认手机号: {LOGIN_PHONE}")
    print(f"  默认密码: {'*' * len(LOGIN_PASS)}")
    print("=" * 60)
    phone_raw = timed_input("  手机号 > ", timeout=3, default="")
    pass_raw = timed_input("  密码 > ", timeout=3, default="")

    phone_input = phone_raw.strip() or None
    pass_input = pass_raw.strip() or None

    if not phone_input and not pass_input:
        print("  [提示] 3 秒无输入，使用默认账号密码")
    else:
        if phone_input:
            print(f"  [输入] 手机号: {phone_input}")
        if pass_input:
            print(f"  [输入] 密码: {'*' * len(pass_input)}")

    # ── Step 5: 填写并提交登录 ───────────────────────────────────────
    # 注意：do_login 内部会再等一次 pane（第4步已等过，一般 0ms 直接过）
    await do_login(page, phone_input, pass_input)

    # ── Step 6: 验证登录状态，保存 Cookie ───────────────────────────
    if await _is_logged_in(page):
        try:
            cookies = await page.context.cookies()
            COOKIE_FILE.write_text(
                json.dumps(cookies, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
            print(f"  [登录] Cookie 已保存: {COOKIE_FILE}")
        except Exception as e:
            print(f"  [登录] Cookie 保存失败（不影响使用）: {e}")
    else:
        print("  [登录] 登录状态未确认，请检查截图 debug_login_*.png")
        await page.screenshot(
            path=os.path.join(OUTPUT_DIR, "debug_login_fail.png"),
            full_page=False
        )

    return phone_input, pass_input


# ─────────────────────────────────────────────
# 用户交互：控制台输入目标日期
# ─────────────────────────────────────────────

def ask_user_date() -> str:
    """
    在控制台提示用户输入要爬取的日期。
    支持格式: YYYY-MM-DD / YYYYMMDD / MM-DD / MMDD
    直接回车则使用今天日期。
    返回标准格式 YYYY-MM-DD。
    """
    today = datetime.now().strftime("%Y-%m-%d")
    print()
    print("=" * 60)
    print("  请输入要爬取的日期（留空则使用今天日期，5 秒后自动继续）")
    print(f"  格式示例: 2026-03-15 / 20260315 / 03-15 / 0315")
    print(f"  当前系统日期: {today}")
    print("=" * 60)

    raw = timed_input("  输入日期 > ", timeout=5, default="")
    if not raw:
        print("  [提示] 5 秒无输入，使用今天日期")

    if not raw:
        print(f"  [日期] 使用今天: {today}")
        return today

    # 尝试解析各种格式
    raw_clean = re.sub(r'[^0-9]', '', raw)  # 只保留数字

    # 8位: YYYYMMDD
    if len(raw_clean) == 8:
        try:
            d = datetime.strptime(raw_clean, "%Y%m%d")
            result = d.strftime("%Y-%m-%d")
            print(f"  [日期] 解析为: {result}")
            return result
        except ValueError:
            pass

    # 4位: MMDD -> 用当年
    if len(raw_clean) == 4:
        year = datetime.now().year
        try:
            d = datetime.strptime(f"{year}{raw_clean}", "%Y%m%d")
            result = d.strftime("%Y-%m-%d")
            print(f"  [日期] 解析为: {result}")
            return result
        except ValueError:
            pass

    # 尝试带分隔符格式
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m-%d", "%m/%d"):
        try:
            if fmt in ("%m-%d", "%m/%d"):
                d = datetime.strptime(f"{datetime.now().year}-{raw}", "%Y-%m/%d" if '/' in raw else "%Y-%m-%d")
            else:
                d = datetime.strptime(raw, fmt)
            result = d.strftime("%Y-%m-%d")
            print(f"  [日期] 解析为: {result}")
            return result
        except ValueError:
            pass

    print(f"  [日期] 无法识别格式，使用今天: {today}")
    return today


async def select_page_date(page, target_date: str):
    """
    在页面上将日期选择器切换到 target_date（YYYY-MM-DD）。

    策略：
      1. 优先通过 JS 直接设置 Vue/Element 组件的值（最稳定）
      2. 若 JS 方式失败，再通过键盘输入 .el-date-editor 容器内的 input
      3. 两种都失败则暂停 15 秒等待手动操作

    关键点：选择器必须限定在 .el-date-editor 容器内，
    严禁用 input.el-input__inner 这种全局选择器（会误触搜索框）。
    """
    print(f"  [日期选择] 目标日期: {target_date}")

    try:
        dt = datetime.strptime(target_date, "%Y-%m-%d")
    except ValueError:
        print("  [日期选择] 日期格式错误，跳过")
        return

    date_str_ymd   = dt.strftime("%Y-%m-%d")   # 2026-03-16
    date_str_slash = dt.strftime("%Y/%m/%d")    # 2026/03/16

    # ── 策略 A: 通过 JS 直接写入 Vue/Element 实例 ─────────────────────
    # Element UI DatePicker 的根 DOM 上挂有 __vue__ 实例，
    # 直接设置 value 并调用 $emit('change') 最为可靠。
    js_set_date = """
    (dateStr) => {
        // 尝试找 el-date-editor 容器上的 Vue 实例
        const containers = document.querySelectorAll('.el-date-editor');
        for (const c of containers) {
            const rect = c.getBoundingClientRect();
            // 只处理可见容器
            if (rect.width === 0 || rect.height === 0) continue;
            const vm = c.__vue__;
            if (!vm) continue;
            try {
                const d = new Date(dateStr);
                vm.userInput = dateStr;
                vm.value = d;
                vm.$emit('input', d);
                vm.$emit('change', d);
                // 触发内部 input 元素的 change，以便页面重新拉取数据
                const input = c.querySelector('input');
                if (input) {
                    const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value').set;
                    setter.call(input, dateStr);
                    input.dispatchEvent(new Event('input', {bubbles: true}));
                    input.dispatchEvent(new Event('change', {bubbles: true}));
                }
                return true;
            } catch(e) {}
        }
        return false;
    }
    """
    try:
        ok = await page.evaluate(js_set_date, date_str_ymd)
        if ok:
            await page.wait_for_timeout(1000)  # 2s → 1s
            # 读回验证
            val = await page.evaluate("""
            () => {
                const inputs = document.querySelectorAll('.el-date-editor input');
                for (const inp of inputs) {
                    const v = inp.value;
                    if (v && v.trim()) return v;
                }
                return '';
            }
            """)
            print(f"  [日期选择] JS 方式设置完成，当前值: {val or '(未读到)'}") 
            await page.screenshot(
                path=os.path.join(OUTPUT_DIR, "debug_date_selected.png"),
                full_page=False
            )
            return
    except Exception as e:
        print(f"  [日期选择] JS 方式失败: {e}")

    # ── 策略 B: 键盘输入（严格限定在 .el-date-editor 内部的 input）────
    print("  [日期选择] 尝试键盘输入方式...")
    for date_val in [date_str_ymd, date_str_slash]:
        try:
            # 只取 .el-date-editor 容器内的 input，避免误触搜索框
            el = await page.query_selector(".el-date-editor input")
            # 用 JS 检查可见性
            el_visible = await page.evaluate(
                "(el) => el.offsetParent !== null && el.offsetWidth > 0 && el.offsetHeight > 0",
                el
            ) if el else False
            if not el_visible:
                continue

            # 点击打开弹层
            await el.click()
            await page.wait_for_timeout(200)  # 600ms → 200ms

            # 移除 readonly，全选，填值
            await page.evaluate("(el) => { el.removeAttribute('readonly'); }", el)
            await el.click(click_count=3)
            await page.wait_for_timeout(150)
            await el.fill(date_val)
            await page.evaluate(
                """(el, val) => {
                    const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value').set;
                    setter.call(el, val);
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                }""",
                [el, date_val]
            )
            await page.keyboard.press("Enter")
            await page.wait_for_timeout(800)  # 1.5s → 0.8s

            current_val = await el.input_value()
            if current_val and current_val.strip():
                print(f"  [日期选择] 键盘方式填入: {current_val}")
                await page.wait_for_timeout(800)  # 1.5s → 0.8s
                await page.screenshot(
                    path=os.path.join(OUTPUT_DIR, "debug_date_selected.png"),
                    full_page=False
                )
                return
        except Exception as e:
            print(f"  [日期选择] 键盘方式失败 ({date_val}): {e}")

    # ── 策略 C: 手动兜底 ──────────────────────────────────────────────
    print(f"  [日期选择] 警告：无法自动设置日期，请手动在浏览器中选择 {target_date}")
    print(f"  [日期选择] 程序暂停 15 秒，请手动选择日期后等待继续...")
    await page.wait_for_timeout(15000)


async def get_page_date(page) -> str:
    """
    读取页面日期选择器中的日期。
    尝试多个常见选择器，确保读到的是页面展示的信息日期，
    而非系统当前日期。
    fallback 才用当天日期。
    """
    # 方案A: Element UI 日期选择器
    for sel in [
        ".el-date-editor input",
        "input.el-input__inner",
        "input[readonly][placeholder*='日期']",
        "input[readonly][placeholder*='date']",
        "div.el-date-editor input",
    ]:
        try:
            el = await page.query_selector(sel)
            if el:
                val = await el.get_attribute("value")
                if not val:
                    val = await el.input_value()
                if val and val.strip():
                    date_str = parse_date_to_std(val.strip())
                    if date_str:
                        print(f"  [日期] 从 [{sel}] 读到: {date_str}")
                        return date_str
        except Exception:
            pass

    # 方案B: 点开日期选择器再读输入框
    try:
        await page.click("div.el-date-editor", timeout=5000)
        await page.wait_for_timeout(1500)
        val = await page.input_value(".el-date-editor input")
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(500)
        if val and val.strip():
            date_str = parse_date_to_std(val.strip())
            if date_str:
                print(f"  [日期] 点击后读到: {date_str}")
                return date_str
    except Exception as e:
        print(f"  [!] 读取日期失败: {e}")

    # 方案C: 从页面文本中找日期格式
    try:
        content = await page.content()
        m = re.search(r'(\d{4})[/-](\d{1,2})[/-](\d{1,2})', content)
        if m:
            y, mo, d = m.group(1), m.group(2).zfill(2), m.group(3).zfill(2)
            date_str = f"{y}-{mo}-{d}"
            print(f"  [日期] 从页面文本提取: {date_str}")
            return date_str
    except Exception:
        pass

    # 最终 fallback 才用系统日期
    fallback = datetime.now().strftime("%Y-%m-%d")
    print(f"  [日期] 无法读取页面日期，使用系统日期: {fallback}")
    return fallback


# ─────────────────────────────────────────────
# 浏览器：点击"全部异动解析"
# ─────────────────────────────────────────────

async def click_expand_all(page):
    """
    点击页面上的"全部异动解析"按钮，展开所有板块的详情。
    该按钮展开后，每个板块下才会显示完整的异动解析内容。
    """
    print("  [展开] 查找'全部异动解析'按钮...")
    clicked = False
    for sel in [
        "text=全部异动解析",
        "span:has-text('全部异动解析')",
        "div:has-text('全部异动解析')",
        "button:has-text('全部异动解析')",
        "a:has-text('全部异动解析')",
        "text=展开全部",
        "text=全部展开",
    ]:
        try:
            el = await page.query_selector(sel)
            # 用 JS 检查可见性
            el_visible = await page.evaluate(
                "(el) => el.offsetParent !== null && el.offsetWidth > 0 && el.offsetHeight > 0",
                el
            ) if el else False
            if el_visible:
                # 移除 scroll_into_view_if_needed，Playwright click 会自动滚动
                await el.click()
                print(f"  [展开] 已点击 [{sel}]")
                clicked = True
                break
        except Exception:
            pass

    if clicked:
        print("  [展开] 等待内容加载...")
        await page.wait_for_timeout(500)  # 2s → 0.5s
    else:
        print("  [展开] 未找到'全部异动解析'按钮，跳过（将逐板块点击展开）")

    await page.screenshot(
        path=os.path.join(OUTPUT_DIR, "debug_expand_all.png"),
        full_page=False
    )


# ─────────────────────────────────────────────
# 浏览器：从 Nuxt.js 数据提取
# ─────────────────────────────────────────────

async def scrape_from_nuxt(page, page_date: str, nuxt_data: dict) -> tuple[list, int]:
    """从 window.__NUXT__ 数据中提取异动信息。返回 (records, block_count)。"""
    records = []

    action_field_list = nuxt_data.get('actionFieldList', [])
    if not action_field_list:
        print("  [!] actionFieldList 为空")
        return records, 0

    print(f"  [OK] 找到 {len(action_field_list)} 个板块")

    try:
        sample = []
        for field in action_field_list[:3]:
            stock_list = field.get('list', []) or []
            if stock_list:
                sample.append({
                    "fieldName": field.get('fieldName') or field.get('name') or field.get('title') or '',
                    "stockKeys": list(stock_list[0].keys())[:100],
                    "stockSample": stock_list[0],
                })
        if sample:
            os.makedirs(OUTPUT_DIR, exist_ok=True)
            with open(os.path.join(OUTPUT_DIR, 'debug_nuxt_stock_sample.json'), 'w', encoding='utf-8') as f:
                json.dump(sample, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"  [NUXT样本] 保存失败: {e}")

    for i, field in enumerate(action_field_list):
        block_name = field.get('fieldName') or field.get('name') or field.get('title') or ''
        reason_text = field.get('eventName') or field.get('reason') or field.get('topic') or block_name

        print(f"\n  板块 {i+1}: [{block_name}]  题材: {reason_text[:30] if reason_text else '(空)'}...")

        stock_list = field.get('list', []) or []
        print(f"    -> 找到 {len(stock_list)} 个标的")

        for stock in stock_list:
            rec = StockRecord()
            rec.date = page_date
            rec.block = block_name
            rec.reason = reason_text

            rec.name = stock.get('stockName') or stock.get('name') or stock.get('stock_name') or pick_scalar_by_keys(stock, ['stockname', 'name']) or ''
            raw_code = stock.get('stockCode') or stock.get('code') or stock.get('stock_code') or pick_scalar_by_keys(stock, ['stockcode', 'code']) or ''
            rec.code6, rec.market = extract_code_info(raw_code)
            if not rec.code6:
                continue

            rec.price = str(stock.get('currentPrice') or stock.get('price') or '') or pick_scalar_by_keys(stock, ['price', 'close', '最新价', '现价'])
            rec.counts = stock.get('limitUpCount') or stock.get('boardCount') or stock.get('count') or '' or pick_scalar_by_keys(stock, ['limit', 'board', '连板', 'count'])
            rec.gain = str(stock.get('changePercent') or stock.get('gain') or '') or pick_scalar_by_keys(stock, ['percent', 'gain', 'change', '涨跌幅', '涨幅'], r'%|^-?\d+(?:\.\d+)?$')
            rec.time_raw = stock.get('firstLimitUpTime') or stock.get('limitTime') or stock.get('time') or '' or pick_scalar_by_keys(stock, ['time', 'limit'], r'\d{1,2}:\d{2}:\d{2}')

            content = guess_stock_content(stock)
            if content:
                rec.keyword, rec.analysis = split_detail(content)

            records.append(rec)
            kw_preview = (rec.keyword or '-')[:24]
            print(f"      {rec.code_with_market:<8} {rec.name:<10} 连板={rec.counts or '-':<8} 关键词={kw_preview}")

    return records, len(action_field_list)


# ─────────────────────────────────────────────
# 浏览器：爬取所有板块
# ─────────────────────────────────────────────

async def scrape_all(page, page_date: str) -> tuple[list, int]:
    """
    爬取所有板块，返回 (records, block_count)。
    先走 __NUXT__，如果正文/行情缺失，再用 DOM 补全。
    """
    t_scrape_start = time.time()
    records = []
    block_count = 0

    try:
        nuxt_data = await page.evaluate("""() => {
            if (window.__NUXT__ && window.__NUXT__.data && window.__NUXT__.data.length > 0) {
                return window.__NUXT__.data[0];
            }
            return null;
        }""")

        if nuxt_data and nuxt_data.get('actionFieldList'):
            print("  [OK] 从 window.__NUXT__ 提取数据")
            records, block_count = await scrape_from_nuxt(page, page_date, nuxt_data)
            miss = sum(1 for r in records if not (r.keyword or r.analysis or r.price or r.gain or r.counts))
            if miss:
                print(f"  [NUXT] 有 {miss}/{len(records)} 条缺少正文/行情字段，进入 DOM 补全")
                records = await enrich_records_from_dom(page, records)
            t_scrape_end = time.time()
            print(f"\n  [计时] 爬取所有板块总耗时: {(t_scrape_end-t_scrape_start)*1000:.0f}ms")
            return records, block_count
    except Exception as e:
        print(f"  [!] 从 __NUXT__ 提取失败: {e}")

    print("  [!] 尝试 DOM 解析...")
    await page.wait_for_timeout(1000)
    selectors = ["li.module", ".module-item", ".module", "[class*='module']"]
    module_els = []
    for selector in selectors:
        module_els = await page.query_selector_all(selector)
        if module_els:
            print(f"  [OK] 使用选择器 '{selector}' 找到 {len(module_els)} 个模块")
            break

    if not module_els:
        print("  [!] 未找到任何模块容器，请检查页面结构")
        return records, 0

    work_modules = module_els[1:] if len(module_els) > 1 else module_els
    block_count = len(work_modules)
    print(f"  [OK] 处理 {block_count} 个板块")

    for i, mod_el in enumerate(work_modules):
        block_name = ""
        try:
            el = await mod_el.query_selector("div.fs18-bold, .fs18-bold, [class*='fs18']")
            if el:
                block_name = (await el.inner_text()).strip()
        except Exception:
            pass

        reason_text = ""
        try:
            el = await mod_el.query_selector("div.mtb8.fs16, .mtb8, [class*='mtb8']")
            if el:
                reason_text = (await el.inner_text()).strip()
        except Exception:
            pass
        if not reason_text:
            reason_text = block_name

        print(f"\n  板块 {i+1}: [{block_name}]  题材: {reason_text[:30] if reason_text else '(空)'}...")

        try:
            trigger = await mod_el.query_selector("div.mtb8, [class*='mtb8']")
            if trigger:
                try:
                    await page.evaluate("(el) => el.click()", trigger)
                    print("    -> 点击展开，等待加载...")
                    await page.wait_for_timeout(500)
                except Exception as e:
                    print(f"    -> 点击失败: {e}")
        except Exception as e:
            print(f"    -> 点击失败: {e}")

        point_els = await mod_el.query_selector_all("div.alcenter, [class*='alcenter']")
        print(f"    -> 找到 {len(point_els)} 个标的")

        for pt in point_els:
            rec = StockRecord()
            rec.date = page_date
            rec.block = block_name
            rec.reason = reason_text

            try:
                el = await pt.query_selector("div.fs15-bold, .fs15-bold")
                rec.name = (await el.inner_text()).strip() if el else ""
            except Exception:
                pass

            try:
                el = await pt.query_selector("div.fs12-bold-ash, .fs12-bold-ash")
                raw_code = (await el.inner_text()).strip() if el else ""
                rec.code6, rec.market = extract_code_info(raw_code)
                if not rec.code6:
                    continue
            except Exception:
                continue

            try:
                el = await pt.query_selector("div.number, .number")
                rec.price = (await el.inner_text()).strip() if el else ""
            except Exception:
                pass
            try:
                el = await pt.query_selector("div.sort, .sort")
                rec.counts = (await el.inner_text()).strip() if el else ""
            except Exception:
                pass
            try:
                el = await pt.query_selector("div.cred, .cred")
                rec.gain = (await el.inner_text()).strip() if el else ""
                if not rec.gain:
                    el = await pt.query_selector("div.cgreen, .cgreen")
                    rec.gain = (await el.inner_text()).strip() if el else ""
            except Exception:
                pass
            try:
                el = await pt.query_selector("div.fs15, .fs15")
                rec.time_raw = (await el.inner_text()).strip() if el else ""
            except Exception:
                pass
            try:
                detail_els = await pt.query_selector_all("pre, pre.expound")
                raw_lines = []
                for d in detail_els:
                    txt = (await d.inner_text()).strip()
                    if txt:
                        raw_lines.append(txt)
                rec.keyword, rec.analysis = parse_detail(raw_lines)
            except Exception:
                pass
            if rec.code6:
                records.append(rec)
                kw_preview = (rec.keyword or '-')[:24]
                print(f"      {rec.code_with_market:<8} {rec.name:<10} 连板={rec.counts or '-':<8} 关键词={kw_preview}")

    t_scrape_end = time.time()
    print(f"\n  [计时] 爬取所有板块总耗时: {(t_scrape_end-t_scrape_start)*1000:.0f}ms")
    return records, block_count


# ─────────────────────────────────────────────
# 输出: CSV 文件
# ─────────────────────────────────────────────

def write_csv(records: list, page_date: str, output_dir: str) -> str:
    """确保 output_dir 存在"""
    os.makedirs(output_dir, exist_ok=True)
    """
    输出清洗后 CSV，12列，detail 放最后:
    date, name, code, price, counts, gain, time,
    keyword, analysis, block, reason, detail
    """
    try:
        dt = datetime.strptime(page_date, "%Y-%m-%d")
        fname = dt.strftime("%m%d") + ".csv"
        year_dir = os.path.join(output_dir, str(dt.year))
    except Exception:
        fname = datetime.now().strftime("%m%d") + ".csv"
        year_dir = os.path.join(output_dir, str(datetime.now().year))

    os.makedirs(year_dir, exist_ok=True)
    out_path = os.path.join(year_dir, fname)

    fieldnames = [
        "date", "name", "code", "price", "counts", "gain", "time",
        "keyword", "analysis", "block", "reason", "detail"
    ]

    with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in records:
            writer.writerow(r.to_csv_row())

    print(f"  [OK] CSV 已写入: {out_path}  ({len(records)} 条)")
    return out_path


# ─────────────────────────────────────────────
# 输出: dat 文件
# ─────────────────────────────────────────────

def write_dat(records: list, page_date: str, output_dir: str) -> str:
    """确保 output_dir 存在"""
    os.makedirs(output_dir, exist_ok=True)
    """
    输出标准 .dat 文件（GBK 编码，中文直接写入）
    5个 section: [MARK] [TIPCOLOR] [TIPWORD] [TIP] [TIME]

    [TIPWORD] -> "  " + keyword（仅关键词，前两个空格，同样板格式）
    [TIP]     -> detail 合并大文本（同 CSV detail 字段）
    """
    try:
        dt = datetime.strptime(page_date, "%Y-%m-%d")
        fname = dt.strftime("%m%d") + ".dat"
        year_dir = os.path.join(output_dir, str(dt.year))
    except Exception:
        fname = datetime.now().strftime("%m%d") + ".dat"
        year_dir = os.path.join(output_dir, str(datetime.now().year))

    os.makedirs(year_dir, exist_ok=True)
    out_path = os.path.join(year_dir, fname)

    lines = []

    # ── [MARK] ──────────────────────────────
    lines.append("[MARK]")
    for r in records:
        lines.append(f"{r.dat_key}=7")

    # ── [TIPCOLOR] ──────────────────────────
    lines.append("[TIPCOLOR]")
    for r in records:
        lines.append(f"{r.dat_key}=62580")

    # ── [TIPWORD] ───────────────────────────
    # 仅关键词，前两个空格（对应样板格式）
    lines.append("[TIPWORD]")
    for r in records:
        kw = r.keyword if r.keyword else r.block
        lines.append(f"{r.dat_key}=  {kw}")

    # ── [TIP] ───────────────────────────────
    # 合并大文本，与 CSV detail 字段相同
    lines.append("[TIP]")
    for r in records:
        lines.append(f"{r.dat_key}={r.detail}")

    # ── [TIME] ──────────────────────────────
    lines.append("[TIME]")
    for r in records:
        lines.append(f"{r.dat_key}={r.date.replace('-', '')}")

    with open(out_path, "w", encoding="gbk", errors="replace", newline="\n") as f:
        f.write("\n".join(lines) + "\n")

    print(f"  [OK] dat 已写入: {out_path}  ({len(records)} 条)")
    return out_path


# ─────────────────────────────────────────────
# 主流程
# ─────────────────────────────────────────────

async def main():
    t_main_start = time.time()

    print("=" * 60)
    print("韭菜共社 行动派 爬虫 v7.5")
    print("=" * 60)

    records = []
    page_date = datetime.now().strftime("%Y-%m-%d")  # 默认值，防止异常时未赋值
    block_count = 0

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=False,
            slow_mo=50,          # 从 100ms 降到 50ms，整体更快
            args=["--start-maximized"]
        )
        context = await browser.new_context(
            viewport={"width": 1440, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        )
        page = await context.new_page()

        # ── [1] 打开页面 ────────────────────────────────────────────
        t1 = time.time()
        print(f"\n[1] 打开: {URL}")
        try:
            await page.goto(URL, wait_until="domcontentloaded", timeout=30000)
        except PlaywrightTimeout:
            print("  [!] 加载超时，继续...")
        # 等页面基本渲染，不等 networkidle（快很多）
        await page.wait_for_timeout(1500)
        print(f"  [计时] 页面加载: {(time.time()-t1)*1000:.0f}ms")

        await page.screenshot(
            path=os.path.join(OUTPUT_DIR, "debug_1_loaded.png"),
            full_page=False
        )

        # ── [2] 检测并登录 ──────────────────────────────────────────
        t2 = time.time()
        print("\n[2] 检测登录状态...")
        await check_and_login(page)
        await page.wait_for_timeout(800)
        print(f"  [计时] 登录流程: {(time.time()-t2)*1000:.0f}ms")

        # ── [3] 选择爬取日期 ────────────────────────────────────────
        t3 = time.time()
        print("\n[3] 选择爬取日期...")
        target_date = ask_user_date()               # 控制台交互，5秒超时
        await select_page_date(page, target_date)   # 页面日期选择器
        page_date = target_date
        print(f"  爬取日期确定为: {page_date}  [计时: {(time.time()-t3)*1000:.0f}ms]")

        await page.screenshot(
            path=os.path.join(OUTPUT_DIR, "debug_2_ready.png"),
            full_page=False
        )

        # ── [4] 点击"全部异动解析"展开 ──────────────────────────────
        t4 = time.time()
        print("\n[4] 点击'全部异动解析'...")
        await click_expand_all(page)
        print(f"  [计时] 展开: {(time.time()-t4)*1000:.0f}ms")

        # ── [5] 爬取所有板块 ────────────────────────────────────────
        t5 = time.time()
        print("\n[5] 开始爬取...")
        records, block_count = await scrape_all(page, page_date)

        if not records:
            html = await page.content()
            html_path = os.path.join(OUTPUT_DIR, "debug_page.html")
            with open(html_path, "w", encoding="utf-8") as f:
                f.write(html)
            print(f"\n  [!] 未抓到数据，页面源已保存: {html_path}")
            print("  请检查 debug_*.png 截图排查问题")
        else:
            await page.screenshot(
                path=os.path.join(OUTPUT_DIR, "debug_3_done.png"),
                full_page=False
            )
        print(f"  [计时] 爬取: {(time.time()-t5)*1000:.0f}ms")

        await browser.close()

    # ── [6] 写入文件 ────────────────────────────────────────────────
    if records:
        print(f"\n[6] 写入文件... (共 {len(records)} 条记录)")
        write_csv(records, page_date, OUTPUT_DIR)
        write_dat(records, page_date, OUTPUT_DIR)
    else:
        print("\n[6] 无数据，跳过写入")

    # ── v6: stats summary + key to exit ───────────────────────────
    _print_summary(records, block_count, page_date, t_main_start)
    _wait_for_key()


def _print_summary(records, block_count, page_date, t_start):
    """v7.5 concise stats summary"""
    _t = time.time() - t_start
    _m = int(_t // 60)
    _s = int(_t % 60)

    _body_ok = 0
    for r in records:
        if getattr(r, 'keyword', '') or getattr(r, 'analysis', ''):
            _body_ok += 1

    print(f"\n{'=' * 60}")
    print("  统计摘要")
    print(f"{'=' * 60}")
    print(f"  耗时     : {_m}分{_s}秒 ({_t:.1f}秒)")
    print(f"  日期     : {page_date}")
    print(f"  板块     : {block_count} 个")
    print(f"  标的     : {len(records)} 条")
    print(f"  正文获取 : {_body_ok} / {len(records)} 条")
    print(f"{'=' * 60}")
    print("  按 Enter 键退出...")
    print(f"{'=' * 60}")


def _wait_for_key():
    """等待按键后退出"""
    try:
        input("\n  按 Enter 键退出...")
    except (EOFError, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    asyncio.run(main())
