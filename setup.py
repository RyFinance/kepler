from setuptools import Extension, setup

setup(
    ext_modules=[
        Extension("kepler._facets", ["kepler/brightness.c"]),
        Extension(
            "kepler._scene", ["kepler/scene.cpp"], extra_compile_args=["-std=c++17"]
        ),
    ]
)
