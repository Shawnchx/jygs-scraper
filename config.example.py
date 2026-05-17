# -*- coding: utf-8 -*-
"""
账号配置文件 - 模板
将本文件重命名为 config.py，填入你的韭研公社账号信息
"""
from pathlib import Path

# 登录手机号
LOGIN_PHONE = "13900000000"

# 登录密码
LOGIN_PASS  = "your_password"

# Cookie 持久化文件路径
COOKIE_FILE = Path(__file__).parent / "jygs_cookies.json"
