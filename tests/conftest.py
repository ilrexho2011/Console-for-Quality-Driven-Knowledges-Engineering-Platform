import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pytest

FIXTURE_MPL = os.path.join(os.path.dirname(__file__), "fixtures", "cpi", "mpl_sample.json")


@pytest.fixture(autouse=True)
def _isolate_platform_env(monkeypatch):
    """Hermetic environment for every test.

    When the developer runs pytest from the repo their real ``.env`` (or an
    exported shell environment) leaks the platform connection/config variables
    into ``os.environ``. Tests that assert a "not configured" / default-seed
    state then fail on the ambient value (e.g. ``AEM_SEMP_BASE_URL`` makes AEM
    look configured, ``AEM_LOCAL_MPL=./seed/aem`` overrides the default seed).

    This fixture clears those variables BEFORE each test. A test that needs one
    sets it in its own body (which runs after this autouse fixture), so hermetic
    tests are unaffected — only accidental ``.env`` leakage is neutralised.
    """
    prefixes = ("SAP_", "AEM_", "APIM_", "PIPO_", "EXTERNAL_MONITORING")
    suffixes = ("_LOCAL_MPL", "_LOCAL_ROOT")
    for k in list(os.environ):
        if k.startswith(prefixes) or k.endswith(suffixes):
            monkeypatch.delenv(k, raising=False)

@pytest.fixture
def mpl_fixture_path():
    return FIXTURE_MPL

@pytest.fixture
def tmp_store(tmp_path):
    return str(tmp_path / "mpl_store")

@pytest.fixture
def tmp_out(tmp_path):
    return tmp_path / "out"


def load_validator():
    """Return the AI4BIZ package validator module if available, else None.

    The validator ships with the skill environment, not with the platform
    package. Tests that use it skip gracefully when it is absent so the suite
    passes in any environment.
    """
    import importlib, sys, os
    candidates = [
        "/mnt/skills/user/sap-pi-cpi-pdev-dai-engine/scripts",
        os.path.join(os.path.dirname(__file__), "..", "scripts"),
    ]
    for path in candidates:
        if os.path.isdir(path) and path not in sys.path:
            sys.path.insert(0, path)
    try:
        return importlib.import_module("validate_ai4biz_knowledge_package")
    except Exception:
        return None
