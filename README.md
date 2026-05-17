# 韭研公社异动解析爬虫

从 [韭研公社](https://www.jiucaigongshe.com/action) 行动派页面自动爬取涨停异动解析数据，生成通达信（TDX）标记格式的 `.dat` 文件和 CSV 数据文件。

## 功能

- 自动打开浏览器进入韭研公社行动派页面
- 检测登录状态，支持账号密码登录（含交互式输入）
- Cookie 持久化，避免重复登录
- 自动选择日期（支持交互式输入）
- 展开所有板块的异动解析内容
- 爬取标的名称、代码、价格、连板数、涨跌幅、涨停时间、异动解析正文
- 输出 CSV（UTF-8 with BOM）和通达信 `.dat`（GBK）文件
- 自动日期目录分类（`output/YYYY/MMDD.csv` + `output/YYYY/MMDD.dat`）

## 输出格式

### CSV 字段（12列）

`date, name, code, price, counts, gain, time, keyword, analysis, block, reason, detail`

### DAT 文件区段

- `[MARK]` — 代码标记
- `[TIPCOLOR]` — 标记颜色（62580 = 红色）
- `[TIPWORD]` — 关键词提示
- `[TIP]` — 完整异动解析文本
- `[TIME]` — 日期标记

## 使用方法

### 1. 安装依赖

```bash
pip install playwright
playwright install chromium
```

### 2. 配置账号

```bash
cp config.example.py config.py
```

编辑 `config.py`，填入你的韭研公社手机号和密码。

### 3. 运行

**Windows 批处理：**

双击 `run_v7_5_clean.bat`

**命令行：**

```bash
python jygs_scraper_v7_5_clean.py
```

### 4. 交互操作

启动后程序会：
1. 自动打开浏览器访问韭研公社
2. 检测登录状态，未登录则自动填写账号密码
3. 提示输入目标日期（5 秒超时，回车使用当天）
4. 自动爬取数据并生成文件

## 项目结构

```
jygs-scraper/
├── jygs_scraper_v7_5_clean.py  # 主爬虫脚本
├── config.example.py            # 账号配置模板
├── config.py                    # 账号配置（已 gitignore）
├── run_v7_5_clean.bat           # Windows 启动脚本
├── output/                      # 输出目录（自动创建）
│   └── YYYY/
│       ├── MMDD.csv
│       └── MMDD.dat
└── jygs_cookies.json            # Cookie 持久化（已 gitignore）
```

## 注意事项

- `config.py` 和 `jygs_cookies.json` 包含个人账号信息，已通过 `.gitignore` 排除
- 首次运行需要安装 Playwright 和 Chromium 浏览器
- 调试截图保存在 `output/` 目录下
- 如需手动登录，可在程序启动后的 3 秒输入窗口填写账号密码

## 依赖

- Python 3.8+
- Playwright（Chromium）
