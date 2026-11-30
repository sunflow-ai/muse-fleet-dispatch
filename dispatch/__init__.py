# -*- coding: utf-8 -*-
"""Dispatch 模块统一包（支持物理分层 dispatch.server 与向后兼容根目录调用）"""
import os
import sys

_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _parent not in sys.path:
    sys.path.insert(0, _parent)

from . import server
from .server import *

# 确保包级别具备完整的向后兼容性
__all__ = ["server"] + getattr(server, "__all__", [])
