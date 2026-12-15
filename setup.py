from setuptools import Extension, setup

setup(ext_modules=[Extension("kepler._facets", ["kepler/brightness.c"])])
