# -*- coding: utf-8 -*-
"""静态站点验收入口（薄封装，规则在 card_validate.py）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from card_validate import main

if __name__ == '__main__':
    main()
