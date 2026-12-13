"""测试套件公共配置：确保 app 包可导入，并防止历史隔离单测在 sys.modules 中残留假模块。"""
import pathlib
import sys
import pytest

BACKEND_ROOT = str(pathlib.Path(__file__).resolve().parents[1])
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)


def _is_fake_stub_module(mod) -> bool:
    """历史单测会构造无 __file__ / __path__ 的 types.ModuleType 注入 sys.modules。"""
    if mod is None:
        return False
    return getattr(mod, "__file__", None) is None and getattr(mod, "__path__", None) is None


def _purge_fake_stubs() -> None:
    for name in list(sys.modules):
        if name == "app" or name.startswith("app.") or name == "PIL" or name.startswith("PIL."):
            if _is_fake_stub_module(sys.modules.get(name)):
                sys.modules.pop(name, None)


def pytest_collection_modifyitems(session, config, items):
    """部分历史单测在模块导入阶段向 sys.modules 注入假 stub；收集结束后立即清理。"""
    _purge_fake_stubs()


@pytest.fixture(autouse=True, scope="module")
def _isolate_sys_modules_per_module():
    """每个测试模块结束后恢复被替换或污染的 app/PIL 模块，防止跨模块串联污染。"""
    snapshot = {
        k: v
        for k, v in sys.modules.items()
        if (k == "app" or k.startswith("app.") or k == "PIL" or k.startswith("PIL."))
        and not _is_fake_stub_module(v)
    }
    yield
    _purge_fake_stubs()
    for k, v in snapshot.items():
        if k not in sys.modules or _is_fake_stub_module(sys.modules.get(k)):
            sys.modules[k] = v
