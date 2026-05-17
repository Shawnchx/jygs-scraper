# JYGS 爬虫 v5 - 项目说明

## 项目结构

```
jygs-scraper/
├── releases/              # 版本发布文件夹
│   ├── jygs_scraper_v5.py # v5 主脚本
│   ├── run_v5.bat         # Windows 批处理启动脚本
│   ├── run_v5.ps1         # PowerShell 启动脚本
│   └── README.md          # 详细说明文档
├── output/                # 输出文件夹(自动创建)
│   └── 2026/              # 按年份分类
│       ├── 0315.csv       # CSV 格式数据
│       └── 0315.dat       # 通达信 dat 格式数据
└── run_v5.bat / run_v5.ps1  # 启动脚本(快捷方式)
```

## v5 更新说明

### 1. 项目结构优化
- ✅ 将 releases 文件夹移至 jygs-scraper 项目目录下
- ✅ 版本号显示统一为 "v5"

### 2. 输出路径修改
- ✅ 输出目录改为脚本所在文件夹下的 `output/` 子文件夹(相对路径)
- ✅ 数据按年份自动分类,例如 `output/2026/0315.csv`
- ✅ 输出目录不存在时会自动创建

### 3. 启动方式

**方式 1: 从项目根目录启动**
```bash
# 双击运行
run_v5.bat
```

**方式 2: 从 releases 目录启动**
```bash
# 双击运行
releases/run_v5.bat
```

## 运行要求

- Python 安装位置: `d:\python`
- Playwright 依赖: 已通过 PYTHONPATH 配置
- 无需额外配置,直接运行即可

## 输出文件说明

### CSV 文件
- 位置: `output/YYYY/MMDD.csv`
- 字段: date, name, code, price, counts, gain, time, keyword, analysis, block, reason, detail

### DAT 文件
- 位置: `output/YYYY/MMDD.dat`
- 编码: GBK
- 区段: [MARK], [TIPCOLOR], [TIPWORD], [TIP], [TIME]

## 注意事项

- 首次运行会自动创建 `output/` 文件夹
- Cookie 文件保存在脚本同级目录: `jygs_cookies.json`
- 调试截图会保存在 `output/` 目录下
