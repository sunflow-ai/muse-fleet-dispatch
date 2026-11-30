# -*- coding: utf-8 -*-
"""Make this directory a package so its conftest.py is imported as
<package>.conftest instead of occupying the top-level name `conftest`.

Without this, pytest's rootdir insertion lets whichever conftest is collected
first win the name, and tests/ modules that do `from conftest import ...`
(three of them) then import the wrong file and fail at collection.
"""
