"""Puts this directory on `sys.path` for the suite's subject groups.

pytest prepends the directory of a conftest.py, so a module in `lighting/` or `climate/` imports
`home_sim`, `fake_home` and `jinja_harness` by bare name. The file holds no fixture.
"""
